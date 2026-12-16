"""wmi_shim.py —— 绕开 Windows 上 WMI 查询卡死导致的 platform.* 永久挂起。

【问题】
--------
某些 Windows 机器上 winmgmt 服务显示 Running，但 WMI 查询无响应
（Get-CimInstance / wmic 全部挂起超过 25 秒）。CPython 的 platform 模块在
Windows 上有三处会走 WMI：

    platform.machine()    -> _get_machine_win32() -> _wmi_query('CPU','Architecture')
    platform.processor()  -> uname().processor    -> _Processor.get_win32()
                                                 -> _wmi_query('CPU','Manufacturer','Caption')
    platform.platform()   -> uname()             -> 上面两者都走一遍

这些调用在 pdf2zh 的依赖链里是致命的：

  * `ollama/_client.py` 在 **import 期**就调 platform.machine()
    -> pdf2zh 进程卡在 import 阶段（日志 0 字节、CPU=0，看着像"没启动"）
  * `openai/_base_client.py` 的 `get_platform()` 在 **每次 HTTP 请求**时调
    platform.platform() -> 翻译线程逐个卡在 WMI 上，babeldoc 的线程池
    `shutdown()` 永远等不到 worker 返回（表现为"翻译完了但排版阶段无限等待"）

【解法】
--------
不伪造任何平台信息，而是让 `platform._wmi_query` 立刻抛 OSError。
CPython 自己的三处调用点全都把 WMI 调用包在 `except OSError` 里，
一旦抛 OSError，标准库会自动走它**本来就设计好的回退分支**：

    _get_machine_win32()  -> except OSError -> 环境变量 PROCESSOR_ARCHITECTURE
    _Processor.get_win32() -> except OSError -> 环境变量 PROCESSOR_IDENTIFIER
    _win32_ver()           -> except OSError -> 回退到 winreg 读注册表

于是 platform.platform() / machine() / processor() 全部立刻返回，而且
**取值仍然是真的**（Windows 版本号、SP 号、真实 CPU 品牌都还在）：

    platform()   -> Windows-11-10.0.26200-SP0
    machine()    -> AMD64
    processor()  -> Intel64 Family 6 Model 183 Stepping 1, GenuineIntel

【什么时候打补丁】
----------------
先在**子进程**里探测 `platform.platform()` 会不会卡死（带超时）：

  * 探测正常返回 -> WMI 健康，**完全不动**（对健康机器零影响）；
  * 探测超时     -> WMI 坏了，打补丁。

可用环境变量覆盖：
  PDF2ZH_WMI_SHIM=1   强制打补丁
  PDF2ZH_WMI_SHIM=0   强制不打
  PDF2ZH_WMI_PROBE_TIMEOUT=8   探测超时秒数（默认 8）

【用法】
----
    import wmi_shim
    wmi_shim.ensure()      # 探测 + 必要时打补丁，返回状态字符串
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys

DEFAULT_PROBE_TIMEOUT = 8.0

_STATUS = {"patched": False}


def _probe_timeout() -> float:
    try:
        return float(os.environ.get("PDF2ZH_WMI_PROBE_TIMEOUT", "") or DEFAULT_PROBE_TIMEOUT)
    except ValueError:
        return DEFAULT_PROBE_TIMEOUT


def _wmi_broken(timeout: float | None = None) -> bool:
    """在子进程里探测 platform.platform() 是否会卡死。

    返回 True 表示 WMI 无响应（需要打补丁）。

    为什么用子进程而不是线程：WMI 调用是阻塞在 COM 上的，
    Python 无法安全中断；子进程超时后可以直接 kill 掉。
    """
    if os.name != "nt":
        return False
    timeout = timeout or _probe_timeout()
    code = "import platform; platform.platform()"
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        # 子进程里卡在 COM 调用上，kill 掉即可（_wmi 是进程内 COM，没有孙进程）
        try:
            proc.kill()
        except OSError:
            pass
        return True
    except OSError:
        return False
    return False


def patch() -> bool:
    """让 platform._wmi_query 立刻抛 OSError，走标准库自带的回退分支。

    幂等：重复调用只生效一次。返回是否真的打了补丁。
    """
    if _STATUS["patched"]:
        return False
    if os.name != "nt":
        return False
    if not hasattr(platform, "_wmi_query"):
        # 非 Windows 或未来版本改名了 —— 不动它，避免破坏标准库
        return False

    def _no_wmi(*_args, **_kwargs):
        raise OSError("WMI disabled by pdf2zh-skill wmi_shim")

    platform._wmi_query = _no_wmi
    # 清掉可能已经缓存的 uname 结果，强制重新计算
    if hasattr(platform, "_uname_cache"):
        platform._uname_cache = None
    _STATUS["patched"] = True
    return True


def ensure(force: bool | None = None) -> str:
    """探测 + 必要时打补丁。

    返回状态字符串之一：
      disabled        环境变量强制关闭
      healthy         WMI 正常，未做任何改动
      patched         已打补丁
      already-patched 之前已经打过
      unsupported     当前平台不支持（无需处理）
    """
    if force is None:
        env = (os.environ.get("PDF2ZH_WMI_SHIM") or "").strip().lower()
        if env in ("1", "on", "true", "yes"):
            force = True
        elif env in ("0", "off", "false", "no"):
            force = False

    if force is False:
        return "disabled"
    if force is None:
        if os.name != "nt":
            return "unsupported"
        if not _wmi_broken():
            return "healthy"
    return "patched" if patch() else "already-patched"


if __name__ == "__main__":
    import time

    t0 = time.time()
    state = ensure()
    dt = time.time() - t0
    print("status   :", state)
    print("platform :", platform.platform())
    print("machine  :", platform.machine())
    print("processor:", platform.processor())
    print("elapsed  : %.2fs" % dt)
