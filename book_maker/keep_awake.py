# -*- coding: utf-8 -*-
"""翻译期间防系统睡眠（电源管理）。

翻译子进程只有 CPU / 网络活动，不产生"用户活动"，操作系统电源计划到点就会
让系统睡眠，长书翻译常常被中途打断。本模块在翻译执行期间向系统声明
"我正在工作，别睡眠"——但**允许屏幕正常熄灭**（显示器熄屏省电，不防烧屏，
也不打扰用户），只抑制系统挂起：

  * Windows  SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
             —— 不设 ES_DISPLAY_REQUIRED，屏幕可正常熄灭；不改电源计划设置，
                无需管理员权限；线程/进程退出时由操作系统自动恢复
                （崩溃、被 kill 也一样）。
  * Linux    systemd logind sleep inhibitor
             （org.freedesktop.login1.Manager.Inhibit("sleep", ...)，标准库
             socket 直连 /run/systemd/inhibit 延迟不可用时按 systemd-inhibit
             CLI 回退；只挡 suspend/hibernate，不挡息屏）。没有 systemd
             （或权限不足）时静默降级为无操作，绝不影响翻译。
  * macOS    caffeinate -is -w <pid> 子进程（-i 防空闲睡眠，-s 仅接交流电时
             防系统睡眠，不包含 -d 防息屏；-w 绑定翻译进程 PID，即便父进程
             被强杀导致 atexit 未执行，caffeinate 也会随该进程退出自动销毁，
             绝不孤儿驻留）。
  * 其他平台  无操作。

用法：with KeepAwake():  作用域内系统不睡眠（屏幕允许正常熄灭）。
手动合盖 / 主动点击"睡眠"仍会生效（API/inhibitor 不拦截用户主动操作）。
"""

from __future__ import annotations

import atexit
import contextlib
import os
import shutil
import subprocess
import sys

# Windows SetThreadExecutionState 标志位
_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001  # 阻止系统睡眠
# ES_DISPLAY_REQUIRED(0x2) 刻意不用：显示器允许正常熄灭

LOGIND_DBUS_PATH = "/org/freedesktop/login1"
LOGIND_SERVICE = "org.freedesktop.login1"
LOGIND_INTERFACE = "org.freedesktop.login1.Manager"
LOGIND_INHIBIT_WHAT = "sleep"          # 只挡 suspend/hibernate，不挡息屏
LOGIND_INHIBIT_MODE = "block"
LOGIND_SOCKETS = (
    "/run/systemd/private",
    "/var/run/systemd/private",
)
INHIBITOR_CLI_TIMEOUT_S = 5


class KeepAwake:
    """翻译期间阻止系统睡眠（允许息屏）；失败只打日志，绝不影响翻译本身。"""

    def __init__(self) -> None:
        # Windows: True（已通过 SetThreadExecutionState 声明）
        # macOS: caffeinate 子进程
        # Linux: ("dbus", fd) 或 ("cli", Popen)
        self._handle = None
        self._fd = None  # Linux dbus inhibitor fd（需保持引用防止 GC 关闭）

    def __enter__(self) -> "KeepAwake":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # ------------------------------------------------------------------
    # 平台实现
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._handle is not None or self._fd is not None:
            return
        if sys.platform.startswith("win"):
            self._start_windows()
        elif sys.platform == "darwin":
            self._start_macos()
        elif sys.platform.startswith("linux"):
            self._start_linux()
        # 其他平台：无操作

    def stop(self) -> None:
        handle, self._handle = self._handle, None
        fd, self._fd = self._fd, None
        if fd is not None:  # Linux dbus inhibitor：关 fd 即释放
            with contextlib.suppress(Exception):
                os.close(fd)
        if handle is None:
            return
        if handle is True:  # Windows：单独 ES_CONTINUOUS 即清除其余标志
            with contextlib.suppress(Exception):
                import ctypes
                import ctypes.wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                # 与 start() 相同：显式声明 DWORD argtypes/restype，
                # 0x80000000 超出 c_int 正数范围，未声明时按有符号解读会溢出
                kernel32.SetThreadExecutionState.argtypes = (ctypes.wintypes.DWORD,)
                kernel32.SetThreadExecutionState.restype = ctypes.wintypes.DWORD
                kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
        else:  # macOS / Linux CLI 子进程
            with contextlib.suppress(Exception):
                stdin = getattr(handle, "stdin", None)
                if stdin is not None:
                    with contextlib.suppress(Exception):
                        stdin.close()
                handle.terminate()
                handle.wait(timeout=3)

    # ------------------------------------------------------------------
    # Windows
    # ------------------------------------------------------------------

    def _start_windows(self) -> None:
        with contextlib.suppress(Exception):
            import ctypes
            import ctypes.wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            # 必须声明为 DWORD：0x80000000 超出 c_int 正数范围，默认转换会 OverflowError
            kernel32.SetThreadExecutionState.argtypes = (ctypes.wintypes.DWORD,)
            kernel32.SetThreadExecutionState.restype = ctypes.wintypes.DWORD
            prev = kernel32.SetThreadExecutionState(
                _ES_CONTINUOUS | _ES_SYSTEM_REQUIRED
            )
            if prev:
                self._handle = True
                print(
                    "[keep-awake] 翻译期间系统不睡眠（屏幕可正常熄灭；"
                    "结束或中途停止后自动恢复）"
                )
            else:
                print("[keep-awake] 防睡眠声明失败，翻译继续，系统可能按电源计划睡眠")

    # ------------------------------------------------------------------
    # macOS
    # ------------------------------------------------------------------

    def _start_macos(self) -> None:
        if not shutil.which("caffeinate"):
            return
        try:
            # -i 防空闲睡眠；-s 接交流电时防系统睡眠；不含 -d（允许息屏）；
            # -w <pid> 绑定当前翻译进程：即便本进程被 SIGKILL（atexit 不执行），
            # caffeinate 也会随该 PID 退出自动销毁，绝不孤儿驻留。
            self._handle = subprocess.Popen(
                ["caffeinate", "-is", "-w", str(os.getpid())],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            atexit.register(self.stop)
            print("[keep-awake] caffeinate 已启动，翻译期间系统不睡眠（允许息屏）")
        except OSError as exc:
            print(f"[keep-awake] caffeinate 启动失败：{exc}，翻译继续")

    # ------------------------------------------------------------------
    # Linux（systemd logind sleep inhibitor）
    # ------------------------------------------------------------------

    def _start_linux(self) -> None:
        # 1) 首选：D-Bus 直连 logind（纯标准库 socket + 简单 DBus 报文）
        fd = self._logind_inhibit_fd()
        if fd is not None:
            self._fd = fd
            atexit.register(self.stop)
            print("[keep-awake] logind sleep inhibitor 已持有，翻译期间系统不睡眠（允许息屏）")
            return
        # 2) 回退：systemd-inhibit CLI（内部即调用 org.freedesktop.login1.Manager.Inhibit）
        # 子命令读 stdin 直到 EOF：正常 stop() 关闭 stdin/terminate 立即释放；
        # 即便父进程被 SIGKILL（atexit 未执行），内核关闭管道写端后子进程立刻 EOF 退出，
        # 绝不遗留孤儿抑制器。--what=sleep 只挡挂起/休眠，不挡屏幕熄灭。
        exe = shutil.which("systemd-inhibit")
        if not exe:
            return  # 无 systemd（如容器/WSL）：静默无操作
        try:
            proc = subprocess.Popen(
                [
                    exe,
                    "--what=" + LOGIND_INHIBIT_WHAT,
                    "--who=Mollibrary",
                    "--why=Background book translation",
                    "--mode=" + LOGIND_INHIBIT_MODE,
                    sys.executable,
                    "-c",
                    "import sys; sys.stdin.read()",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._handle = proc
            atexit.register(self.stop)
            print("[keep-awake] systemd-inhibit 已启动，翻译期间系统不睡眠（允许息屏）")
        except OSError as exc:
            print(f"[keep-awake] systemd-inhibit 启动失败：{exc}，翻译继续")

    def _logind_inhibit_fd(self):
        """通过 D-Bus 调用 logind Manager.Inhibit("sleep")，返回 inhibitor fd。

        纯标准库实现（unix socket + 最小 DBus 报文 + SCM_RIGHTS 接收 fd）；
        任何失败返回 None，绝不抛异常、绝不影响翻译。
        """
        try:
            import array
            import socket
            import struct

            sock = None
            for path in LOGIND_SOCKETS:
                if not os.path.exists(path):
                    continue
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    sock.connect(path)
                    break
                except OSError:
                    sock.close()
                    sock = None
            if sock is None:
                return None

            def _dbus_string(s):
                data = s.encode("utf-8") + b"\0"
                return struct.pack("<I", len(s)) + data

            def _dbus_signature(sig):
                return struct.pack("<B", len(sig)) + sig.encode() + b"\0"

            # EXTERNAL auth 握手（以当前 uid）
            uid = os.getuid()
            sock.sendall(b"\0" + f"AUTH EXTERNAL {uid:x}\r\n".encode())
            resp = sock.recv(1024)
            if b"OK" not in resp:
                sock.close()
                return None
            sock.sendall(b"BEGIN\r\n")

            # Inhibit(what, who, why, mode) -> h；消息体：签名 + 4 个 string
            body = _dbus_signature("ssss")
            for s in (LOGIND_INHIBIT_WHAT, "mollibrary-book-maker",
                      "Long-running book translation in progress", LOGIND_INHIBIT_MODE):
                body += _dbus_string(s)
            # 字段数组：单个 STRUCT(byte field_code=1 PATH, variant sig "s", object path)
            entry = (
                struct.pack("<BB", 1, 1)
                + _dbus_signature("s")
                + _dbus_string(LOGIND_DBUS_PATH)
            )
            header_fixed = struct.pack("<BBBBII", ord("l"), 0, 1, 1, len(body), 1)
            fields_len = struct.pack("<I", len(entry))
            msg = header_fixed + fields_len + entry
            cur = 16 + len(entry)
            body_pad = b"\x00" * ((-cur) % 8)
            sock.sendall(msg + body_pad + body)

            # METHOD_RETURN reply：header(16) + fields + body；fd 经 SCM_RIGHTS 传递
            sock.settimeout(INHIBITOR_CLI_TIMEOUT_S)
            data = b""
            fds = array.array("i")
            while len(data) < 16:
                chunk = sock.recv(16 - len(data))
                if not chunk:
                    sock.close()
                    return None
                data += chunk
            endian, msg_type, _flags, _proto, body_len, _serial = struct.unpack(
                "<BBBBII", data[:16]
            )
            fmt = "<" if endian == ord("l") else ">"
            if msg_type != 2:  # 只接受 METHOD_RETURN
                if msg_type == 4:  # ERROR：logind 不可用/权限不足
                    sock.close()
                return None
            while True:
                chunk, anc, _flags_, _addr = sock.recvmsg(65536)
                if chunk:
                    data += chunk
                for level, ctype, cdata in anc:
                    if level == socket.SOL_SOCKET and ctype == socket.SCM_RIGHTS:
                        got = array.array("i")
                        usable = len(cdata) - (len(cdata) % got.itemsize)
                        if usable > 0:
                            got.frombytes(cdata[:usable])
                            fds.extend(got)
                if not chunk or len(data) >= 16 + body_len + 1024:
                    break
            sock.close()
            if not fds:
                return None
            fd = int(fds[0])
            return fd if fd > 0 else None
        except Exception:
            return None
