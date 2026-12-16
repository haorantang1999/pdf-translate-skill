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
import time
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


# ------------------------------------------------- 推理模型防护（babeldoc 的硬伤）
#
# babeldoc 把 max_tokens 写死成 2048。推理型模型（MiniMax-M3.1-Flash 等）的
# reasoning 实测能吃掉 1.6 万~2.9 万字符：2048 被 reasoning 占满后 content 为
# 空、finish_reason=length；babeldoc 对 None 调 .strip() 抛错 -> fallback 把
# 空串写进缓存 -> 该段落永久没有译文（重跑还会命中这条坏缓存）。
#
# 在运行时把上限抬到 PDFT_MAX_TOKENS（默认 8192）并在空响应时重试，
# 不改 site-packages。可用 PDFT_MAX_TOKENS / PDFT_EMPTY_RETRIES 覆盖。
def _guard_reasoning_budget() -> None:
    try:
        from openai.resources.chat.completions import Completions
    except Exception:  # pragma: no cover
        return
    orig = Completions.create
    if getattr(orig, "_pdft_patched", False):
        return

    try:
        budget = int(os.environ.get("PDFT_MAX_TOKENS", "") or 8192)
    except ValueError:
        budget = 8192
    try:
        retries = max(1, int(os.environ.get("PDFT_EMPTY_RETRIES", "") or 3))
    except ValueError:
        retries = 3

    def create(self, *args, **kwargs):  # noqa: ANN001
        if (kwargs.get("max_tokens") or 0) < budget:
            kwargs["max_tokens"] = budget
        response = None
        for attempt in range(retries):
            response = orig(self, *args, **kwargs)
            msg = None
            try:
                msg = response.choices[0].message
            except Exception:
                pass
            # 只有拿到非空 content 才算成功；空响应多半是 reasoning 吃满预算
            if msg is not None and (msg.content or "").strip():
                return response
            time.sleep(1.5 * (attempt + 1))
        return response

    create._pdft_patched = True
    Completions.create = create


def _clean_poisoned_cache() -> None:
    """清掉缓存里译文为空的坏行（否则会一直命中、整段不译）。"""
    import sqlite3

    db = Path.home() / ".cache" / "babeldoc" / "cache.v1.db"
    if not db.exists():
        return
    try:
        con = sqlite3.connect(str(db))
        cur = con.cursor()
        cur.execute(
            "delete from _translationcache where trim(coalesce(translation,''))=''"
        )
        removed = cur.rowcount
        con.commit()
        con.close()
        if removed:
            print(f"[launch] 清理了 {removed} 条空译文缓存。", file=sys.stderr)
    except Exception:  # pragma: no cover —— 缓存清理失败不应阻断翻译
        pass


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


def _partition(argv: list[str]) -> tuple[list[str], list[str]]:
    """拆成 (位置文件列表, 其余选项)。

    babeldoc 用 --files 收文件，不是位置参数；裸文件名（如 `run.sh a.pdf`）
    要转成 `--files a.pdf`。反过来，选项后面跟的值（`--working-dir _dbg`）
    不能当文件。为免猜错，直接从 babeldoc 自己的 parser 内省哪些选项带值。
    """
    from babeldoc.main import create_parser

    parser = create_parser()
    value_opts = {
        o for a in parser._actions if a.nargs != 0 for o in a.option_strings
    }

    files: list[str] = []
    passthrough: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            files.extend(argv[i + 1 :])
            break
        if a.startswith("-"):
            passthrough.append(a)
            i += 1
            # `--opt=val` 自带值；裸选项若属于 store 类，则吞掉下一个 token
            if "=" not in a and a in value_opts and i < len(argv):
                passthrough.append(argv[i])
                i += 1
        else:
            files.append(a)
            i += 1
    return files, passthrough


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] == "--qa":
        return _run_qa(argv[1:])

    files, passthrough = _partition(argv)
    if files:
        passthrough = ["--files", *files] + passthrough

    sys.argv = ["babeldoc", *_build_args(passthrough)]

    _guard_reasoning_budget()
    _clean_poisoned_cache()

    from babeldoc.main import cli

    return cli()


if __name__ == "__main__":
    sys.exit(main())
