#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
repair_env.py —— 修补 pdf2zh / babeldoc 上游包里的 3 个缺陷
============================================================

为什么需要它
------------
这三个 bug 都在 **site-packages 里的第三方包**里，不在本仓库。所以：

  * 每次 `python install.py` 重装/升级 pdf2zh，补丁都会被覆盖回原版；
  * 三个缺陷里有两个是 **静默失败**（不报错、但术语约束完全失效），
    一个是 **硬崩溃**，不修就完全没法用。

所以本脚本做两件事：
  1. 把补丁做成 **幂等** 的（已打过则跳过），可以随时重复跑；
  2. 挂到 install.py 的安装流程里，升级完自动补回来。

被修补的三个缺陷（均对照 pdf2zh 1.9.11 / babeldoc 0.2.33 原版逐字符核对）
--------------------------------------------------------------------
P0-2  pdf2zh/pdf2zh.py  —— `--prompt` 被读两次
      main() 已把 prompt 文件读成 string.Template，yadt_main() 里又拿它去
      open() -> TypeError -> ValueError("prompt error.")，任务直接崩。
      修法：isinstance 判断，Template 直接复用。

P0-4  pdf2zh/translator.py —— **缓存键不含 prompt**（最隐蔽）
      OpenAIlikedTranslator.__init__ 里 super().__init__() 先跑，此时
      self.prompt 还是默认值；self.prompttext = prompt 是在之后才赋值。
      结果：缓存键用的是默认 prompt -> **换了术语表重跑，输出纹丝不动**，
      静默复用旧译文。
      修法：super().__init__(..., prompt=prompt, ...)。

P0-3  babeldoc/docvision/{doclayout,rpc_doclayout}.py —— numpy 2 兼容
      np.fromstring 在 numpy 2 已被移除，版面分析直接崩。
      修法：np.fromstring -> np.frombuffer（同样语义，且不触发 deprecation）。

用法
----
    python patches/repair_env.py                 # 自动找 .venv（脚本上级的 .venv）
    python patches/repair_env.py --venv D:/x/.venv
    python patches/repair_env.py --check         # 只体检，不写入
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# 补丁定义
#
#   old    : 上游原版文本（逐字符匹配；匹配不到 -> 报 FAILED，绝不假装成功）
#   new    : 打补丁后的文本
#   detect : 命中任意一条 -> 认为"已经打过"，跳过（支持历史上不同版本的
#            补丁写法，保证幂等）
#
# "old" 全部对照 PyPI 上 pdf2zh==1.9.11 / babeldoc==0.2.33 的原始 wheel 核对过。
# ---------------------------------------------------------------------------

PATCHES: list[dict] = [
    {
        "id": "P0-2 pdf2zh --prompt 被读两次",
        "rel": "pdf2zh/pdf2zh.py",
        "old": (
            '    if parsed_args.prompt:\n'
            '        try:\n'
            '            with open(parsed_args.prompt, "r", encoding="utf-8") as file:\n'
            '                content = file.read()\n'
            '            prompt = Template(content)\n'
            '        except Exception:\n'
            '            raise ValueError("prompt error.")\n'
        ),
        "new": (
            '    if parsed_args.prompt:\n'
            '        try:\n'
            '            # [cc-pdf2zh-skill] P0-2: main() 已经把 prompt 编译成\n'
            '            # string.Template，这里再 open() 会 TypeError -> "prompt error."。\n'
            '            if isinstance(parsed_args.prompt, str):\n'
            '                with open(parsed_args.prompt, "r", encoding="utf-8") as file:\n'
            '                    content = file.read()\n'
            '                prompt = Template(content)\n'
            '            else:\n'
            '                prompt = parsed_args.prompt\n'
            '        except Exception:\n'
            '            raise ValueError("prompt error.")\n'
        ),
        "detect": [
            "[cc-pdf2zh-skill] P0-2",
            # 历史写法（NOTE 注释），保证对已打过旧版补丁的环境也是幂等的
            "NOTE: main() already read the prompt file",
            "if isinstance(parsed_args.prompt, str)",
        ],
    },
    {
        "id": "P0-4 pdf2zh 缓存键不含 prompt",
        "rel": "pdf2zh/translator.py",
        "old": (
            '        super().__init__(\n'
            '            lang_in,\n'
            '            lang_out,\n'
            '            model,\n'
            '            base_url=base_url,\n'
            '            api_key=api_key,\n'
            '            ignore_cache=ignore_cache,\n'
            '        )\n'
            '        self.prompttext = prompt\n'
        ),
        "new": (
            '        super().__init__(\n'
            '            lang_in,\n'
            '            lang_out,\n'
            '            model,\n'
            '            base_url=base_url,\n'
            '            api_key=api_key,\n'
            '            # [cc-pdf2zh-skill] P0-4: 必须在这里把 prompt 传给父类，\n'
            '            # 否则缓存键用的是默认 prompt -> 换术语表重跑会静默复用旧译文。\n'
            '            prompt=prompt,\n'
            '            ignore_cache=ignore_cache,\n'
            '        )\n'
            '        self.prompttext = prompt\n'
        ),
        # 上游全文里 "prompt=prompt," 出现 0 次，可作唯一锚点
        "detect": ["prompt=prompt,"],
    },
    {
        "id": "P0-3 babeldoc numpy 2 兼容 (doclayout)",
        "rel": "babeldoc/docvision/doclayout.py",
        "old": "np.fromstring(pix.samples, np.uint8)",
        "new": "np.frombuffer(pix.samples, np.uint8)",
        "detect": ["np.frombuffer(pix.samples"],
    },
    {
        "id": "P0-3 babeldoc numpy 2 兼容 (rpc_doclayout)",
        "rel": "babeldoc/docvision/rpc_doclayout.py",
        "old": "np.fromstring(pix.samples, np.uint8)",
        "new": "np.frombuffer(pix.samples, np.uint8)",
        "detect": ["np.frombuffer(pix.samples"],
    },
]


def find_site_packages(venv: Path) -> Path:
    """在 venv 里定位 site-packages。"""
    cands = [
        venv / "Lib" / "site-packages",
        venv / "lib" / "site-packages",
        venv / "lib" / f"python{sys.version_info[1]}" / "site-packages",
        venv / "lib" / "python3" / "site-packages",
    ]
    for c in cands:
        if (c / "pdf2zh").is_dir():
            return c
    for p in venv.rglob("site-packages"):  # 兜底
        if (p / "pdf2zh").is_dir():
            return p
    raise SystemExit(f"[repair_env] 找不到 site-packages（venv={venv}）")


def apply_patch(sp: Path, spec: dict, check_only: bool) -> str:
    """返回 'already' / 'patched' / 'failed: ...'。"""
    target = sp / spec["rel"]
    if not target.exists():
        return "failed: 文件不存在 %s" % spec["rel"]
    src = target.read_text(encoding="utf-8")
    for d in spec["detect"]:
        if d in src:
            return "already"
    if spec["old"] not in src:
        return "failed: 找不到待替换片段（上游已改版？）"
    if check_only:
        return "patched"
    target.write_text(
        src.replace(spec["old"], spec["new"], 1), encoding="utf-8", newline="\n"
    )
    return "patched"


def main() -> int:
    ap = argparse.ArgumentParser(description="修补 pdf2zh/babeldoc 上游缺陷")
    ap.add_argument("--venv", default=None, help="venv 目录（默认取脚本上级的 .venv）")
    ap.add_argument("--check", action="store_true", help="只体检，不写入")
    args = ap.parse_args()

    if args.venv:
        venv = Path(args.venv).expanduser().resolve()
    else:
        venv = Path(__file__).resolve().parent.parent / ".venv"
    if not venv.exists():
        print(f"[repair_env] venv 不存在: {venv}")
        return 2

    sp = find_site_packages(venv)
    print(f"[repair_env] venv    : {venv}")
    print(f"[repair_env] site-pkg: {sp}")
    print(f"[repair_env] 模式    : {'体检(不写入)' if args.check else '写入'}")
    print("-" * 72)

    failed = 0
    for spec in PATCHES:
        status = apply_patch(sp, spec, args.check)
        if status == "already":
            flag = "OK  已打过"
        elif status == "patched":
            flag = "OK  已修补"
        else:
            flag = "!!  " + status
            failed += 1
        print(f"  {flag:<22} {spec['id']}")

    print("-" * 72)
    if failed:
        print(f"[repair_env] {failed} 个补丁失败 —— 多半是上游版本变了，需要人工核对。")
        return 1
    print("[repair_env] 全部补丁已就位。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
