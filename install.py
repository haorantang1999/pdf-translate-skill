#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pdf-translate-skill 一键安装
============================

做三件事：

1. 用 uv 建独立虚拟环境并安装 babeldoc（版面保真 PDF 翻译引擎）；
2. 把 skill 部署到目标 agent 的 skills 目录，并生成 run.sh / run.cmd；
3. 交互式配置 OpenAI 兼容端点（base_url / 模型 / API key），写入 .env。

依赖：Python 3.10+（脚本本身），无第三方包；uv 缺失会提示安装方式。

用法：
    python install.py                     # 完整安装（默认 Claude Code）
    python install.py --agent workbuddy
    python install.py --agent dir --target D:/my/skills/pdf-translate-skill
    python install.py --skip-venv         # 只部署 + 配置
    python install.py --skip-config       # 不走配置向导
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_SKILL = Path(__file__).resolve().parent
APP_NAME = "pdf-translate-skill"
BABELDOC_SPEC = "babeldoc==0.8.2"

AGENTS = {
    "claude": "Claude Code（~/.claude/skills）",
    "opencode": "OpenCode（~/.config/opencode/skills）",
    "workbuddy": "WorkBuddy（~/.workbuddy/skills）",
}


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def pprint(*a: str) -> None:
    print(*a, flush=True)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    pprint("  $ " + " ".join(cmd))
    return subprocess.run(cmd, **kw)


def find_uv() -> Path | None:
    exe = shutil.which("uv")
    if exe:
        return Path(exe)
    for cand in (
        Path.home() / ".local" / "bin" / "uv",
        Path.home() / ".cargo" / "bin" / "uv",
    ):
        if cand.exists():
            return cand
    return None


def ensure_uv() -> Path:
    uv = find_uv()
    if uv:
        return uv
    pprint("未检测到 uv —— 官方一行安装（约 1 分钟）：")
    if sys.platform == "win32":
        pprint('  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"')
    else:
        pprint("  curl -LsSf https://astral.sh/uv/install.sh | sh")
    pprint("装完重新运行本脚本即可。")
    sys.exit(2)


def is_windows() -> bool:
    return sys.platform == "win32"


def venv_python(skill_dir: Path) -> Path:
    if is_windows():
        return skill_dir / ".venv" / "Scripts" / "python.exe"
    return skill_dir / ".venv" / "bin" / "python"


# ---------------------------------------------------------------------------
# 步骤 1：环境
# ---------------------------------------------------------------------------
def install_venv(skill_dir: Path, uv: Path) -> None:
    pprint("\n[1/3] 创建虚拟环境并安装 babeldoc ...")
    python = venv_python(skill_dir)
    if python.exists():
        pprint(f"  已存在 {python}，跳过创建。")
    else:
        # babeldoc 0.8.2 要求 Python >=3.11,<3.15
        r = run([str(uv), "venv", "--python", "3.12", str(skill_dir / ".venv")])
        if r.returncode != 0:
            sys.exit(f"uv venv 失败：{r.returncode}")
    # --only-binary：全部用预编译 wheel，避免 Windows 上缺 MSVC/Rust 时源码编译失败。
    # 网络慢可设 UV_DEFAULT_INDEX 换国内镜像。
    r = run(
        [
            str(uv), "pip", "install", "--python", str(python),
            "--only-binary", ":all:", "-U", BABELDOC_SPEC,
        ],
        env={**os.environ, "UV_HTTP_TIMEOUT": "300"},
    )
    if r.returncode != 0:
        sys.exit(f"安装 {BABELDOC_SPEC} 失败：{r.returncode}")


# ---------------------------------------------------------------------------
# 步骤 2：部署
# ---------------------------------------------------------------------------
RUN_SH = r"""#!/usr/bin/env bash
# pdf-translate-skill 入口：WMI 防护 + .env 加载 + 参数装配，全部交给 assets/launch.py。
# 用法:  ./run.sh paper.pdf -o out/
#        ./run.sh --qa 原.pdf 译文.pdf [--dual]
set -euo pipefail
SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PY=""
for c in "$SKILL_DIR/.venv/Scripts/python.exe" "$SKILL_DIR/.venv/bin/python"; do
  if [ -x "$c" ]; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "错误: 找不到 venv 解释器，请先运行 python install.py" >&2
  exit 1
fi

exec "$PY" "$SKILL_DIR/assets/launch.py" "$@"
"""

RUN_CMD = r"""@echo off
rem pdf-translate-skill entry point for Windows (cmd / PowerShell).
rem Usage: run.cmd paper.pdf -o out\
rem        run.cmd --qa src.pdf out.pdf [--dual]
setlocal

set "PDFT_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PDFT_PY%" (
  echo 错误: 找不到 venv 解释器，请先运行 python install.py 1>&2
  exit /b 1
)

"%PDFT_PY%" "%~dp0assets\launch.py" %*
endlocal
"""


def copy_skill_files(skill_dir: Path) -> None:
    pprint(f"\n[2/3] 部署 skill 到 {skill_dir} ...")
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "assets").mkdir(parents=True, exist_ok=True)

    for name in ("SKILL.md",):
        src = REPO_SKILL / name
        if src.exists():
            shutil.copy2(src, skill_dir / name)

    for name in (
        "launch.py",          # 薄启动器
        "wmi_shim.py",        # Windows WMI 挂死防护
        "qa_check.py",        # 译文验收
        "glossary.csv",       # 通用术语表
        "glossary_llm.csv",   # LLM / 多模态 / 扩散语言模型方向
        "glossary_3d.csv",    # 3D 视觉 / 新视角合成方向
    ):
        src = REPO_SKILL / "assets" / name
        if src.exists():
            shutil.copy2(src, skill_dir / "assets" / name)

    sh = skill_dir / "run.sh"
    sh.write_text(RUN_SH, encoding="utf-8", newline="\n")
    sh.chmod(sh.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    (skill_dir / "run.cmd").write_text(RUN_CMD, encoding="utf-8", newline="\r\n")
    pprint("  已写入 run.sh / run.cmd。")


# ---------------------------------------------------------------------------
# 步骤 3：配置
# ---------------------------------------------------------------------------
def ask(prompt: str, default: str = "", secret: bool = False) -> str:
    suffix = f" [{default}]" if default else ""
    try:
        if secret and sys.stdin.isatty():
            import getpass

            val = getpass.getpass(prompt + suffix + "（输入时不回显）: ")
        else:
            val = input(prompt + suffix + ": ")
    except (EOFError, KeyboardInterrupt):
        print()
        sys.exit(1)
    val = val.strip()
    return val or default


def test_key(base_url: str, model: str, key: str) -> bool:
    url = f"{base_url.rstrip('/')}/chat/completions"
    body = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1}
    ).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            ok = 200 <= resp.status < 300
    except urllib.error.HTTPError as e:
        pprint(f"  ✗ 测试失败：HTTP {e.code} {e.reason}")
        if e.code in (401, 403):
            pprint("    大概率是 API key 无效或没有该模型权限。")
        return False
    except Exception as e:  # noqa: BLE001
        pprint(f"  ✗ 测试失败（网络或端点问题）：{e}")
        return False
    if ok:
        pprint(f"  ✓ 连通性测试通过（模型 {model}）")
    return ok


GLOSSARIES = [
    ("glossary.csv", "通用（默认）"),
    ("glossary_llm.csv", "大语言模型 / 多模态 / 扩散语言模型"),
    ("glossary_3d.csv", "3D 视觉 / 新视角合成 / 3DGS"),
    ("", "不挂术语表"),
]


def configure(skill_dir: Path) -> None:
    pprint("\n[3/3] 配置 OpenAI 兼容端点：")
    pprint("  常见端点：DeepSeek https://api.deepseek.com/v1")
    pprint("            MiniMax https://api.minimaxi.com/v1")
    pprint("            Moonshot https://api.moonshot.cn/v1")
    pprint("            Ollama  http://localhost:11434/v1")

    base_url = ask("  base_url", default="https://api.deepseek.com/v1")
    model = ask("  模型名", default="deepseek-chat")
    key = ask("  API key", secret=True)
    if not key:
        pprint("  ⚠ 未输入 key，写空值（之后可编辑 .env 补上）")

    pprint("\n  选择术语表：")
    for i, (name, desc) in enumerate(GLOSSARIES, 1):
        pprint(f"    [{i}] {desc}")
    raw = ask("  序号", default="1")
    idx = int(raw) - 1 if raw.isdigit() and 1 <= int(raw) <= len(GLOSSARIES) else 0
    glossary = GLOSSARIES[idx][0]

    lines = [
        "# 由 install.py 生成 —— 内含 API key，切勿提交到任何 git 仓库",
        f"PDFT_BASE_URL={base_url}",
        f"PDFT_MODEL={model}",
        f"PDFT_API_KEY={key}",
        "PDFT_LANG_IN=en",
        "PDFT_LANG_OUT=zh",
        f"PDFT_GLOSSARY={glossary}",
        "PDFT_AUTO_TERMS=0",
    ]
    env_file = skill_dir / ".env"
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    if not is_windows():
        env_file.chmod(0o600)
    pprint(f"  ✓ 已写入 {env_file}")

    if key and ask("  现在测一下连通性？", default="y").lower() in ("y", "yes", ""):
        test_key(base_url, model, key)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def resolve_skill_dir(args) -> Path:
    if args.agent == "dir":
        if not args.target:
            sys.exit("--agent dir 需要 --target 指定目标目录")
        return Path(args.target).expanduser().resolve()
    home = Path.home()
    if args.agent == "opencode":
        base = home / ".config" / "opencode" / "skills"
    elif args.agent == "workbuddy":
        base = home / ".workbuddy" / "skills"
    else:
        base = home / ".claude" / "skills"
    return base / APP_NAME


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

    ap = argparse.ArgumentParser(
        description="pdf-translate-skill 一键安装：uv 环境 + skill 部署 + 端点配置",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    ap.add_argument(
        "--agent",
        choices=["claude", "opencode", "workbuddy", "dir"],
        default="claude",
        help="目标 agent",
    )
    ap.add_argument("--target", default=None, help="--agent dir 时的目标目录")
    ap.add_argument("--skip-venv", action="store_true", help="跳过 babeldoc 安装")
    ap.add_argument("--skip-copy", action="store_true", help="跳过 skill 文件部署")
    ap.add_argument("--skip-config", action="store_true", help="跳过端点配置向导")
    args = ap.parse_args()

    pprint("╭────────────────────────────────────────╮")
    pprint("│  pdf-translate-skill 安装向导          │")
    pprint("╰────────────────────────────────────────╯")

    skill_dir = resolve_skill_dir(args)
    pprint(f"  目标 skill 目录: {skill_dir}")

    if not args.skip_venv:
        install_venv(skill_dir, ensure_uv())
    if not args.skip_copy:
        copy_skill_files(skill_dir)
    if not args.skip_config:
        configure(skill_dir)

    pprint("\n安装完成。")
    pprint(f'  翻译: "{skill_dir}/run.sh" paper.pdf -o out/')
    pprint(f'  验收: "{skill_dir}/run.sh" --qa 原.pdf out/paper.zh.mono.pdf')
    pprint("  换术语表后务必加 --ignore-cache")
    return 0


if __name__ == "__main__":
    sys.exit(main())
