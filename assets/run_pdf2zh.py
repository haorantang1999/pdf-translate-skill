"""run_pdf2zh.py —— pdf2zh 启动器（自带 WMI 挂死防护）。

为什么需要它
------------
某些 Windows 机器上 WMI 查询会永久挂起（winmgmt 显示 Running，但
Get-CimInstance / wmic 全部无响应）。pdf2zh 的依赖链里：

  * `ollama/_client.py` 在 **import 期**就调 platform.machine()
    -> 进程卡在 import 阶段（日志 0 字节、CPU=0，像"没启动"）
  * `openai/_base_client.py` 的 get_platform() 在**每次 HTTP 请求**时调
    platform.platform() -> 翻译线程逐个卡死，babeldoc 线程池永远收不到
    worker 返回（"翻译完了但排版阶段无限等待"）

本启动器在 import pdf2zh **之前**做两件事：

  1. 探测 WMI 是否真的卡死，必要时打上 patches/wmi_shim.py 的补丁
     （健康机器上完全不动，探测只花 0.1~0.3 秒）；
  2. 加载 skill 的 .env（服务 / 模型 / API key / 术语表），
     **环境变量优先**——.env 只作兜底。

之后走 pdf2zh 官方 CLI 的同一套参数（入口点同为 pdf2zh.pdf2zh:main）。

用法
----
    python run_pdf2zh.py paper.pdf -o out/ [--babeldoc] [--ignore-cache] -t 4
    其余参数原样透传给 pdf2zh CLI。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent          # <skill>/assets
SKILL_DIR = HERE.parent                          # <skill>

# ---------------------------------------------------------------- WMI 防护
sys.path.insert(0, str(SKILL_DIR / "patches"))
try:
    import wmi_shim
except Exception:                                # pragma: no cover
    wmi_shim = None

if wmi_shim is not None:
    try:
        _state = wmi_shim.ensure()
    except Exception:                            # pragma: no cover
        _state = "probe-failed"
    if _state in ("patched", "already-patched"):
        print("[run_pdf2zh] 检测到本机 WMI 查询会卡死，已启用 wmi_shim 绕行。")
    elif _state == "healthy":
        print("[run_pdf2zh] WMI 探测正常，未做任何改动。")

# ---------------------------------------------------------------- .env
ENV_FILE = SKILL_DIR / ".env"
if ENV_FILE.exists():
    try:
        for raw in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            # 环境变量是唯一事实来源，.env 只作兜底
            os.environ.setdefault(k, v)
    except OSError:
        pass

# ---------------------------------------------------------------- 启动引擎
from pdf2zh.pdf2zh import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(args=sys.argv[1:]))
