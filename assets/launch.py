"""launch.py —— 薄启动器：WMI 防护 + .env 加载 + 参数装配。

做三件事，然后原样交给 babeldoc：

  1. WMI 挂死防护 —— 必须在 import openai / babeldoc **之前**完成，
     否则 platform.platform() 会永久卡在 COM 调用上；
  2. 加载 skill 目录的 .env（端点 / 模型 / key / 术语表）；
  3. 把 .env 里的配置装配成 babeldoc 命令行参数。

另外识别 `--qa` 前缀，转交给同目录的 qa_check.py 做译文验收。

用法
----
    python launch.py paper.pdf -o out/            # 透传给 babeldoc
    python launch.py --qa 原.pdf 译文.pdf [--dual]  # 译文验收

环境变量（由 install.py 写入 .env）
--------------------------------
    PDFT_BASE_URL    OpenAI 兼容端点，如 https://api.minimaxi.com/v1
    PDFT_MODEL       模型名
    PDFT_API_KEY     API key
    PDFT_GLOSSARY    术语表 CSV 路径（可留空）
    PDFT_LANG_IN     源语言，默认 en
    PDFT_LANG_OUT    目标语言，默认 zh
    PDFT_AUTO_TERMS  1 = 启用自动术语抽取（默认 0，关闭以省一次 LLM 调用）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent

# --------------------------------------------------------------- WMI 防护
sys.path.insert(0, str(HERE))
try:
    import wmi_shim

    _state = wmi_shim.ensure()
    if _state in ("patched", "already-patched"):
        print("[launch] 检测到本机 WMI 查询会卡死，已启用 wmi_shim 绕行。", file=sys.stderr)
except Exception:  # pragma: no cover —— 防护失败不应阻断翻译
    pass


# --------------------------------------------------------------- .env
def _load_env() -> None:
    env_file = SKILL_DIR / ".env"
    if not env_file.exists():
        return
    try:
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            # 环境变量优先，.env 只作兜底
            os.environ.setdefault(k.strip(), v.strip())
    except OSError:
        pass


_load_env()


# --------------------------------------------------------------- QA 分支
def _run_qa(argv: list[str]) -> int:
    from qa_check import main as qa_main

    sys.argv = ["qa_check.py", *argv]
    return qa_main()


# --------------------------------------------------------------- babeldoc
def _build_args(passthrough: list[str]) -> list[str]:
    base_url = os.environ.get("PDFT_BASE_URL", "").strip()
    model = os.environ.get("PDFT_MODEL", "").strip()
    api_key = os.environ.get("PDFT_API_KEY", "").strip() or os.environ.get(
        "OPENAI_API_KEY", ""
    ).strip()

    missing = [
        name
        for name, val in (
            ("PDFT_BASE_URL", base_url),
            ("PDFT_MODEL", model),
            ("PDFT_API_KEY", api_key),
        )
        if not val
    ]
    if missing:
        sys.exit(
            f"缺少配置：{', '.join(missing)}\n"
            f"请编辑 {SKILL_DIR / '.env'}，或重跑 python install.py"
        )

    args = [
        "--openai",
        "--openai-base-url",
        base_url,
        "--openai-model",
        model,
        "--openai-api-key",
        api_key,
        "--lang-in",
        os.environ.get("PDFT_LANG_IN", "en").strip() or "en",
        "--lang-out",
        os.environ.get("PDFT_LANG_OUT", "zh").strip() or "zh",
    ]

    glossary = os.environ.get("PDFT_GLOSSARY", "").strip()
    if glossary:
        gp = Path(glossary)
        if not gp.is_absolute():
            gp = SKILL_DIR / gp
        if gp.exists():
            args += ["--glossary-files", str(gp)]
        else:
            print(f"[launch] 术语表不存在，已忽略：{gp}", file=sys.stderr)

    if os.environ.get("PDFT_AUTO_TERMS", "0").strip() not in ("1", "true", "yes"):
        args.append("--no-auto-extract-glossary")

    return args + passthrough


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] == "--qa":
        return _run_qa(argv[1:])

    # babeldoc 用 --files 接收文件，不是位置参数；这里把裸文件路径补上 --files
    passthrough: list[str] = []
    files: list[str] = []
    it = iter(argv)
    for a in it:
        if a.startswith("-"):
            passthrough.append(a)
            # 带值的选项：把值原样带走
            if a in ("-o", "--output", "-p", "--pages", "-q", "--qps", "-li", "-lo"):
                nxt = next(it, None)
                if nxt is not None:
                    passthrough.append(nxt)
        else:
            files.append(a)
    if files:
        passthrough = ["--files", *files] + passthrough

    sys.argv = ["babeldoc", *_build_args(passthrough)]

    from babeldoc.main import cli

    return cli()


if __name__ == "__main__":
    sys.exit(main())
