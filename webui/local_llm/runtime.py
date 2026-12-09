"""llama-server 子进程管理：启动、健康检查、实际卸载验证、短试译、受控停止。

安全边界：
  - 只监听 127.0.0.1（固定写死，不读环境变量）；
  - 健康检查与模型探测全部经 book_maker.network_policy 直连，绝不走系统代理；
  - 只管理 pid.json 里登记为 Mollibrary 自启动（owned=True）、且进程存活 + 启动时间 +
    可执行路径 + 命令行 + 端口全部吻合的 PID；
    端口被无关程序占用时换端口，用户手动启动的共享服务只连接复用、绝不停止，
    绝不 killall，也绝不按端口反查强杀占用者；
  - 升级强杀（taskkill /F / SIGKILL）前再次复验进程身份与创建时间，彻底防 PID 复用误杀；
  - 日志有界：llama-server 的 stdout 走管道，由专职线程逐行过滤后落盘 ——
    slot 组件的请求行（RE_DROP_REQUEST_LOG_LINE）先于保留规则整行丢弃，
    因此该组件的 I/W/E 行一律不保留；通用「只保留启动/设备/卸载/警告/错误行」
    的说明仅适用于未被 slot 规则过滤的行（GPU 验收证据行 using device /
    offloaded 仅在 verbosity=4 输出，故默认 4；prompt/sampler 等每请求细节绝不落盘）；
    落盘量另有硬顶，排水线程必须持续读空管道至 EOF，绝不反压卡死子进程；
    POSIX 子进程继承 Python 忽略的 SIGPIPE disposition，WebUI 退出后服务仍可被 pid.json 复用；
    读取侧有界头/尾读取，禁止整文件 read_text() 避免大日志 OOM；
  - GPU 模式必须从 llama-server 日志确认真实卸载（offloaded N/M 层，N>=1），
    否则判定失败 —— 不静默回退 CPU。
"""

import ctypes
import json
import locale
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import manifest
from .store import cache_dir, clear_pid, load_pid, save_pid

IS_WINDOWS = os.name == "nt"
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

LOG_HEAD_MAX_BYTES = 512 * 1024   # 启动诊断（设备/卸载行位于文件开头几 KB）
LOG_TAIL_MAX_BYTES = 64 * 1024    # 报错尾部摘录上限
LOG_WRITE_MAX_BYTES = 8 * 1024 * 1024  # 过滤落盘硬顶：长期 error 风暴也不能撑爆磁盘
VERIFY_EVIDENCE_RESCAN_S = 5.0    # 管道异步落盘：证据行未现时的有界重扫窗口
VERIFY_EVIDENCE_POLL_S = 0.5
CMD_QUERY_TIMEOUT_S = 5.0
TASKKILL_TIMEOUT_S = 10.0
MAX_START_ATTEMPTS = 3            # 端口竞态/启动失败的有限重试上限（绝不无限重启）

_WIN_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WIN_STILL_ACTIVE = 259
_WIN_ERROR_ACCESS_DENIED = 5
_WIN_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_WIN_KERNEL32 = None


class ServerError(Exception):
    pass


def _direct_opener(url):
    """返回遵循阶段1统一网络策略的直连 opener（本机回环 / Tailscale 绝不走代理）。"""
    try:
        from book_maker.network_policy import build_urllib_opener, should_bypass_proxy
    except ImportError:
        project_root = str(Path(__file__).resolve().parents[2])
        if project_root not in sys.path:
            sys.path.insert(0, project_root)
        try:
            from book_maker.network_policy import build_urllib_opener, should_bypass_proxy
        except Exception:
            return _LOCAL_OPENER
    try:
        if should_bypass_proxy(url):
            opener, _ = build_urllib_opener(target=url)
            return opener
        opener, _ = build_urllib_opener(target=url)
        return opener
    except Exception:
        return _LOCAL_OPENER


# ---------------------------------------------------------------- 日志


def log_path(root):
    return cache_dir(root) / "logs" / "llama-server.log"


def _read_log_head(root, max_bytes=LOG_HEAD_MAX_BYTES):
    """只读日志头部有界字节，禁止对可能达 GB 级的日志整文件 read_text()。"""
    try:
        with open(log_path(root), "rb") as f:
            return f.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _read_log_tail_bytes(root, max_bytes=LOG_TAIL_MAX_BYTES):
    """从文件末尾 seek 读取最后 max_bytes 字节，O(1) 内存。"""
    try:
        p = log_path(root)
        with open(p, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start_pos = max(0, size - max_bytes)
            f.seek(start_pos)
            data = f.read()
        text = data.decode("utf-8", errors="replace")
        if start_pos > 0:
            # 丢弃可能被截断的第一行半截内容
            nl = text.find("\n")
            if nl != -1:
                text = text[nl + 1:]
        return text
    except OSError:
        return ""


def _read_log(root, max_bytes=LOG_HEAD_MAX_BYTES):
    return _read_log_head(root, max_bytes=max_bytes)


def log_tail(root, n=25, max_bytes=LOG_TAIL_MAX_BYTES):
    lines = _read_log_tail_bytes(root, max_bytes=max_bytes).splitlines()
    return "\n".join(lines[-n:])


# b12812 的真实行格式为 "<ts> <I/W/E/D> 组件: 消息"：验收证据行（using device /
# offloaded / listening）与警告、错误行保留；每请求的 prompt/sampler/token 细节
# 在该构建中全是 INFO 级，只能按内容逐行丢弃，无法按级别过滤。
# 最后一个分支为大小写敏感的结构化日志级别列（Debug/Warn/Error）。
RE_KEEP_LOG_LINE = re.compile(
    r"vulkan|using device|offloaded|listening"
    r"|\bwarn|warning|\berror|failed|failure|fatal|crash|exception|abort"
    r"|system_info|system info|print_info|load_"
    r"|(?-i:(?:\A| )[DWE] )",
    re.IGNORECASE)
RE_DROP_REQUEST_LOG_LINE = re.compile(r"^\S+\s+[IWE]\s+slot\s+", re.IGNORECASE)


def _drain_server_log(proc, log_file):
    """常驻读空 llama-server 的 stdout 管道并逐行过滤落盘。

    必须读到 EOF 为止：读端一旦停摆，管道缓冲写满即反压卡死 llama-server；
    落盘量达到 LOG_WRITE_MAX_BYTES 硬顶或 log_file 为 None（打开失败）时，
    继续读空、只丢内容。默认 verbosity=4 才有 using device / offloaded 验收
    证据行，逐行过滤让默认启动既能产出证据，又不复现全量 trace 日志
    （曾撑到 1.52GB）。"""
    kept = 0
    try:
        stream = getattr(proc, "stdout", None)
        if stream is not None:
            while True:
                raw = stream.readline()
                if raw in (b"", ""):
                    break
                if kept >= LOG_WRITE_MAX_BYTES or log_file is None:
                    continue
                if isinstance(raw, str):
                    raw = raw.encode("utf-8", errors="replace")
                text = raw.decode("utf-8", errors="replace")
                # slot 组件会把 prompt/sampler/token 内容写进 INFO 行；先按组件
                # 丢弃整类请求明细，避免用户文本恰好含有 “Vulkan/error/failed”
                # 等关键词而被通用告警过滤器误保留。
                if RE_DROP_REQUEST_LOG_LINE.search(text):
                    continue
                if not RE_KEEP_LOG_LINE.search(text):
                    continue
                try:
                    remaining = LOG_WRITE_MAX_BYTES - kept
                    # 二进制写入并按字节截断，保证单条异常/超长日志也不能突破硬顶。
                    chunk = raw[:remaining]
                    if not chunk:
                        continue
                    log_file.write(chunk)
                    log_file.flush()
                    kept += len(chunk)
                except OSError:
                    kept = LOG_WRITE_MAX_BYTES  # 落盘不可用：不再写，仍继续读空
    except Exception:
        pass  # 排水线程绝不允许中途退出造成反压；EOF（进程退出）是唯一正常出口
    finally:
        for io_obj in (getattr(proc, "stdout", None), log_file):
            try:
                if io_obj is not None:
                    io_obj.close()
            except Exception:
                pass


def _start_log_drain(proc, lp):
    """打开有界日志文件并启动过滤排水线程；文件打不开时也必须继续读空管道。"""
    try:
        log_file = open(lp, "wb")
    except OSError:
        log_file = None
    threading.Thread(
        target=_drain_server_log, args=(proc, log_file),
        name="llama-log-drain-%s" % getattr(proc, "pid", "?"), daemon=True,
    ).start()


# ---------------------------------------------------------------- 端口


def port_is_free(host, port):
    """探测指定 host:port 当前是否空闲（仅探测，不杀占用者）。"""
    family = socket.AF_INET6 if ":" in str(host) else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    try:
        s.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def pick_port(host, preferred=None):
    """preferred 空闲就用；否则向系统要一个空闲端口。只探测 127.0.0.1。"""
    if preferred and port_is_free(host, preferred):
        return int(preferred)
    family = socket.AF_INET6 if ":" in str(host) else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    try:
        s.bind((host, 0))
        return s.getsockname()[1]
    finally:
        s.close()


# ---------------------------------------------------------------- 进程身份


def _get_win32_kernel32():
    global _WIN_KERNEL32
    if _WIN_KERNEL32 is not None:
        return _WIN_KERNEL32
    import ctypes.wintypes as w

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
    k32.OpenProcess.restype = w.HANDLE
    k32.CloseHandle.argtypes = (w.HANDLE,)
    k32.CloseHandle.restype = w.BOOL
    k32.GetExitCodeProcess.argtypes = (w.HANDLE, ctypes.POINTER(w.DWORD))
    k32.GetExitCodeProcess.restype = w.BOOL
    k32.GetProcessTimes.argtypes = (
        w.HANDLE,
        ctypes.POINTER(w.FILETIME),
        ctypes.POINTER(w.FILETIME),
        ctypes.POINTER(w.FILETIME),
        ctypes.POINTER(w.FILETIME),
    )
    k32.GetProcessTimes.restype = w.BOOL
    k32.QueryFullProcessImageNameW.argtypes = (
        w.HANDLE,
        w.DWORD,
        w.LPWSTR,
        ctypes.POINTER(w.DWORD),
    )
    k32.QueryFullProcessImageNameW.restype = w.BOOL
    _WIN_KERNEL32 = k32
    return k32


def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if IS_WINDOWS:
        import ctypes.wintypes as w

        k32 = _get_win32_kernel32()
        handle = k32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            # ERROR_ACCESS_DENIED 表示进程存在但属高权限/其他用户；
            # 后续身份校验会安全拒绝触碰
            return err == _WIN_ERROR_ACCESS_DENIED
        try:
            exit_code = w.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == _WIN_STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # 进程存在但属其他用户；身份检查会拒绝触碰


def _pid_start_id(pid):
    """获取进程在内核中的唯一启动时间标识（用于防 PID 复用）。

    Windows: GetProcessTimes 的 64 位 FILETIME 整数 ("win:<ticks>")；
    Linux:   /proc/<pid>/stat 第 22 字段 starttime ("linux:<ticks>")；
    macOS:   ps -p <pid> -o lstart= ("posix:<lstart>")。
    获取失败返回空串。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    if IS_WINDOWS:
        import ctypes.wintypes as w

        try:
            k32 = _get_win32_kernel32()
            handle = k32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return ""
            try:
                ct, et, kt, ut = w.FILETIME(), w.FILETIME(), w.FILETIME(), w.FILETIME()
                if not k32.GetProcessTimes(
                    handle,
                    ctypes.byref(ct),
                    ctypes.byref(et),
                    ctypes.byref(kt),
                    ctypes.byref(ut),
                ):
                    return ""
                ft64 = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
                return "win:%d" % ft64 if ft64 else ""
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return ""
    stat_path = Path("/proc/%d/stat" % pid)
    try:
        raw = stat_path.read_text(encoding="utf-8", errors="replace")
        rparen = raw.rfind(")")
        if rparen != -1:
            fields = raw[rparen + 2:].split()
            # rparen 之后 fields[0] 是第 3 字段 state，第 22 字段 starttime 在 index 19
            if len(fields) > 19 and fields[19].isdigit():
                return "linux:%s" % fields[19]
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "lstart="],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=CMD_QUERY_TIMEOUT_S,
        )
        val = out.stdout.decode("utf-8", "replace").strip()
        return ("posix:%s" % val) if val else ""
    except Exception:
        return ""


def _pid_image_path(pid):
    """获取进程可执行映像路径（Windows 走 QueryFullProcessImageNameW，Linux 走 /proc/exe）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    if IS_WINDOWS:
        import ctypes.wintypes as w

        try:
            k32 = _get_win32_kernel32()
            handle = k32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return ""
            try:
                buf_len = 2048
                buf = ctypes.create_unicode_buffer(buf_len)
                size = w.DWORD(buf_len)
                if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return buf.value
                return ""
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return ""
    try:
        return os.readlink("/proc/%d/exe" % pid)
    except OSError:
        return ""


def _decode_windows_output(raw):
    """严格解码 Windows 外部命令输出：优先 UTF-8（配合 PowerShell 显式 UTF-8 输出），
    退回本机首选代码页 / mbcs；均无法可靠解码时返回空串，由上层归为 unverified
    并保留 pid.json，绝不产出 U+FFFD 乱码后误判为其他程序并清除记录。"""
    if not raw:
        return ""
    candidates = ["utf-8"]
    pref = locale.getpreferredencoding(False)
    if pref and pref.lower() not in ("utf-8", "utf8"):
        candidates.append(pref)
    if IS_WINDOWS:
        candidates.append("mbcs")
    for enc in candidates:
        try:
            return raw.decode(enc).lstrip("\ufeff").strip()
        except (UnicodeDecodeError, LookupError):
            continue
    return ""


def _pid_cmdline(pid, timeout=CMD_QUERY_TIMEOUT_S):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    if IS_WINDOWS:
        try:
            # 显式指定 UTF-8 输出编码并用 [Console]::Out.Write 直接输出：
            # 1) 避免中文 Windows OEM 代码页（cp936）导致非 ASCII 路径乱码；
            # 2) 避免 PowerShell 管道默认按控制台宽度 80 列硬折行。
            ps_cmd = (
                "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
                "$c = (Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine; "
                "if ($c) { [Console]::Out.Write($c) }" % pid
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
            if out.returncode != 0:
                return ""
            return _decode_windows_output(out.stdout)
        except Exception:
            return ""
    for src in (Path("/proc/%d/cmdline" % pid),):
        try:
            return src.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        except OSError:
            pass
    try:
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
        if out.returncode != 0:
            return ""
        return out.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return ""


def _norm_path_for_match(p):
    return os.path.normcase(os.path.normpath(str(p or ""))).replace("\\", "/")


def _cmdline_has_port(cmd, port):
    return bool(re.search(r"(?:--port|-p)(?:\s+|=)[\"']?%d(?:[\"']|\s|$)" % int(port), cmd))


def _is_ours(rec):
    """pid.json 记录的身份（所有权 + PID 存活 + 启动时间 + 可执行路径 + 命令行 + 端口）
    全部对得上才算 Mollibrary 自己启动的受管子进程。"""
    if not rec:
        return False, "无 pid 记录"
    if rec.get("owned") is False:
        return False, "外部共享服务（非 Mollibrary 启动），不触碰"
    pid = rec.get("pid") or 0
    if not _pid_alive(pid):
        return False, "进程已退出"

    # 1. 启动时间防 PID 复用校验（若记录包含 process_start_id，必须精确吻合）
    expected_start_id = str(rec.get("process_start_id") or "").strip()
    if expected_start_id:
        cur_start_id = _pid_start_id(pid)
        if not cur_start_id:
            return False, "无法读取进程创建时间（宁可不管理，也不误杀）"
        if cur_start_id != expected_start_id:
            return False, "PID %d 启动时间不匹配（已被其他程序复用），不触碰" % pid

    server_path = str(rec.get("server_path") or "")
    if not server_path:
        return False, "记录缺少 server_path"

    # 2. 快速映像路径校验（Windows 无需等待 PowerShell 即可识别明显不同的进程）
    expected_image = str(rec.get("image_path") or "").strip()
    if expected_image:
        cur_image = _pid_image_path(pid)
        if cur_image:
            norm_cur = _norm_path_for_match(cur_image)
            allowed_imgs = {
                _norm_path_for_match(expected_image),
                _norm_path_for_match(server_path),
            }
            if norm_cur not in allowed_imgs:
                return False, "PID %d 现在是其他程序（%s），不触碰" % (pid, cur_image[:80])

    # 3. 命令行与端口/参数校验
    cmd = _pid_cmdline(pid)
    if not cmd:
        return False, "无法读取进程命令行（宁可不管理，也不误杀）"
    norm_cmd = cmd.replace("\\", "/").lower()
    norm_srv = server_path.replace("\\", "/").lower()
    if norm_srv not in norm_cmd and server_path.lower() not in cmd.lower():
        if "\ufffd" in cmd and not server_path.isascii():
            return False, "无法可靠解码进程命令行（宁可不管理，也不误杀）"
        return False, "PID %d 现在是其他程序（%s），不触碰" % (pid, cmd[:80])

    port = rec.get("port")
    recorded_args = rec.get("cmdline")
    expect_port = port is not None and (
        not isinstance(recorded_args, list) or "--port" in recorded_args
    )
    if expect_port and not _cmdline_has_port(cmd, port):
        return False, "PID %d 命令行端口不匹配（期望 --port %s），不触碰" % (pid, port)

    if isinstance(recorded_args, list) and "--alias" in recorded_args:
        idx = recorded_args.index("--alias")
        if idx + 1 < len(recorded_args):
            alias = str(recorded_args[idx + 1])
            if alias and alias not in cmd:
                return False, "PID %d 命令行模型别名不匹配，不触碰" % pid

    return True, "PID %d" % pid


def is_managed_process(root):
    """返回 (是否由 Mollibrary 托管且存活, 说明文案)。"""
    rec = load_pid(root)
    return _is_ours(rec)


def running_healthy(root):
    """已有健康服务则返回 api_base；若是我们的进程但不健康则停掉并返回 None。
    若记录的是外部共享服务（owned=False），只做探测，绝不停止。"""
    rec = load_pid(root)
    if rec and rec.get("owned") is False:
        api_base = rec.get("api_base") or ""
        return api_base if (api_base and health_ok(api_base, timeout=3)) else None
    ours, why = _is_ours(rec)
    if not ours:
        if rec and any(k in why for k in ("其他程序", "复用", "进程已退出", "不匹配")):
            clear_pid(root)  # PID 已退出或被复用，作废记录（不杀进程）
        return None
    api_base = rec.get("api_base") or ""
    if api_base and health_ok(api_base, timeout=3):
        return api_base
    stop_managed(root)
    return None


# ---------------------------------------------------------------- 启停


def build_args(server_path, model_path, host, port, ctx, parallel, threads,
               kind, ngl, extra_args=None, mmproj_path=None):
    args = [
        str(server_path), "-m", str(model_path),
        "--alias", manifest.MODEL_ALIAS,
        "--host", host, "--port", str(port),
        "--ctx-size", str(ctx), "--parallel", str(parallel),
        "--threads", str(threads),
    ]
    if kind != "cpu":
        # 默认 verbosity=4：真机（RX 580 / RADV POLARIS10，官方 b12812 Vulkan 二进制）
        # 验证 using device / offloaded 证据行只在 verbosity=4 输出，INFO(3) 会让
        # GPU 验收误判失败；全量 trace 日志（曾撑到 1.52GB）改由 _drain_server_log
        # 逐行过滤 + 硬顶落盘兜底，prompt/sampler 等每请求细节不再落盘。
        # BBM_LLM_LOG_VERBOSITY 仍可覆盖；自定义值若日志无证据行，
        # verify_offload 会如实失败，绝不无证据放行。
        verbosity = (os.environ.get("BBM_LLM_LOG_VERBOSITY") or "4").strip() or "4"
        args += ["--n-gpu-layers", str(ngl), "--verbosity", verbosity]
    if mmproj_path:
        args += ["--mmproj", str(mmproj_path)]
    if extra_args:
        args += list(extra_args)
    return args


def start(root, server_path, model_path, host, port, ctx, parallel,
          kind, ngl, device=None, extra_args=None, mmproj_path=None):
    lp = log_path(root)
    lp.parent.mkdir(parents=True, exist_ok=True)
    threads = max(2, min(4, os.cpu_count() or 2))
    env = os.environ.copy()
    if device:
        env.pop("GGML_VK_VISIBLE_DEVICES", None)
    if extra_args is None:
        extra_args = getattr(manifest, "MODEL_EXTRA_ARGS", ())
    args = build_args(server_path, model_path, host, port, ctx, parallel,
                      threads, kind, ngl, extra_args=extra_args, mmproj_path=mmproj_path)
    if device:
        args += ["--device", device]
    popen_kw = dict(
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,  # 经过滤排水线程落盘，见 _drain_server_log
        stderr=subprocess.STDOUT,
        cwd=str(Path(server_path).parent), env=env,
    )
    if IS_WINDOWS:
        base_flags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
        breakaway_flags = base_flags | getattr(
            subprocess, "CREATE_BREAKAWAY_FROM_JOB", _WIN_CREATE_BREAKAWAY_FROM_JOB
        )
        try:
            proc = subprocess.Popen(args, creationflags=breakaway_flags, **popen_kw)
        except OSError as exc:
            # 若当前父级 Job Object 未授予 BREAKAWAY 权限，平滑回退到常规隔离标志
            if isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == _WIN_ERROR_ACCESS_DENIED:
                proc = subprocess.Popen(args, creationflags=base_flags, **popen_kw)
            else:
                raise
    else:
        popen_kw["start_new_session"] = True
        # Python 默认将 SIGPIPE 设为 SIG_IGN。保留该 disposition 可让 WebUI 退出
        # 后关闭 stdout 管道时，llama-server 不因 BrokenPipe 被杀死。避免 preexec_fn：
        # 在已多线程的 WebUI 进程 fork 子进程后运行 Python 回调存在死锁风险。
        popen_kw["restore_signals"] = False
        proc = subprocess.Popen(args, **popen_kw)
    _start_log_drain(proc, lp)
    save_pid(root, {
        "schema": "mollibrary-llama-pid-v2",
        "owned": True,
        "pid": proc.pid,
        "server_path": str(server_path),
        "image_path": _pid_image_path(proc.pid) or str(server_path),
        "cmdline": list(args),
        "cmdline_str": subprocess.list2cmdline(args) if IS_WINDOWS else " ".join(args),
        "api_base": "http://%s:%d/v1" % (host, port),
        "host": host, "port": int(port),
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        "started_at": time.time(),
        "process_start_id": _pid_start_id(proc.pid),
    })
    return proc


def _health_urls(api_base):
    base = str(api_base or "").rstrip("/")
    urls = [base + "/health"]
    if base.endswith("/v1"):
        urls.append(base[:-3] + "/health")
    return urls


def probe_health(api_base, timeout=3):
    """对 llama-server 执行真实 HTTP 健康探测（经统一网络策略直连，绝不走代理）。

    返回结构化字典：
      {"ok": bool, "status": "ok"|"loading"|"unreachable"|"error",
       "http_status": int|None, "detail": str}
    端口仅 TCP 监听但返回 503（模型加载中）或 body status != ok 时，ok=False。
    """
    urls = _health_urls(api_base)
    last_result = {
        "ok": False,
        "status": "unreachable",
        "http_status": None,
        "detail": "无可用健康检查地址",
    }
    for idx, url in enumerate(urls):
        opener = _direct_opener(url)
        try:
            with opener.open(url, timeout=timeout) as r:
                status_code = getattr(r, "status", 200)
                raw = r.read(4096).decode("utf-8", errors="replace").strip()
                if status_code != 200:
                    last_result = {
                        "ok": False,
                        "status": "loading" if status_code == 503 else "error",
                        "http_status": status_code,
                        "detail": "HTTP %d" % status_code,
                    }
                    continue
                if raw:
                    try:
                        body = json.loads(raw)
                    except Exception:
                        body = None
                    if isinstance(body, dict) and "status" in body:
                        st = str(body.get("status") or "").strip().lower()
                        if st and st != "ok":
                            return {
                                "ok": False,
                                "status": "loading" if "load" in st else "error",
                                "http_status": 200,
                                "detail": "服务状态未就绪：%s" % st,
                            }
                return {
                    "ok": True,
                    "status": "ok",
                    "http_status": 200,
                    "detail": "ok",
                }
        except urllib.error.HTTPError as e:
            if e.code == 404 and idx + 1 < len(urls):
                last_result = {
                    "ok": False,
                    "status": "error",
                    "http_status": 404,
                    "detail": "HTTP 404",
                }
                continue
            if e.code == 503:
                return {
                    "ok": False,
                    "status": "loading",
                    "http_status": 503,
                    "detail": "模型加载中 (HTTP 503)",
                }
            return {
                "ok": False,
                "status": "error",
                "http_status": e.code,
                "detail": "HTTP %d" % e.code,
            }
        except Exception as e:
            return {
                "ok": False,
                "status": "unreachable",
                "http_status": None,
                "detail": str(e),
            }
    return last_result


def health_ok(api_base, timeout=3):
    return bool(probe_health(api_base, timeout=timeout)["ok"])


def fetch_models(api_base, timeout=3):
    """GET {api_base}/models（直连不走代理），返回 (ok, model_ids, error_detail)。"""
    url = str(api_base or "").rstrip("/") + "/models"
    opener = _direct_opener(url)
    try:
        with opener.open(url, timeout=timeout) as r:
            if getattr(r, "status", 200) != 200:
                return False, [], "HTTP %d" % getattr(r, "status", 0)
            data = json.loads(r.read(256 * 1024).decode("utf-8", "replace"))
        rows = data.get("data", []) if isinstance(data, dict) else []
        ids = [
            str(m.get("id"))
            for m in rows
            if isinstance(m, dict) and m.get("id")
        ]
        return True, ids, ""
    except urllib.error.HTTPError as e:
        return False, [], "HTTP %d" % e.code
    except Exception as e:
        return False, [], str(e)


def models_ready(api_base, expected_model=None, timeout=3):
    """校验 /v1/models 是否返回可用模型（可选校验指定模型名/别名）。"""
    ok, ids, err = fetch_models(api_base, timeout=timeout)
    if not ok:
        return False, [], err or "无法查询 /v1/models"
    if expected_model:
        if expected_model in ids:
            return True, ids, ""
        return False, ids, "未在 /v1/models 中找到模型 %s（当前列表：%s）" % (
            expected_model, ", ".join(ids) if ids else "空"
        )
    if not ids:
        return False, [], "/v1/models 返回空模型列表"
    return True, ids, ""


def wait_health(api_base, timeout_s, root=None, proc=None, *,
                poll_interval=0.5, max_interval=2.0, probe_timeout=3.0):
    """等待 llama-server 通过真实 HTTP 健康检查。

    - 传入 proc 时，每次轮询前检测 proc.poll()，进程早退立即失败，绝不盲等 180s；
    - 端口监听但返回 503（加载中）时继续等待，绝不误判就绪；
    - 采用有界退避轮询与总时长上限。
    """
    deadline = time.monotonic() + max(0.1, float(timeout_s))
    interval = max(0.05, float(poll_interval))
    last_detail = "未知"
    while True:
        if proc is not None and proc.poll() is not None:
            tail = log_tail(root, 20) if root is not None else ""
            raise ServerError(
                "llama-server 启动后提前退出（exit=%s）。日志末尾：\n%s"
                % (proc.returncode, tail)
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        res = probe_health(api_base, timeout=min(probe_timeout, max(0.2, remaining)))
        if res["ok"]:
            return
        last_detail = res.get("detail") or res.get("status") or "未就绪"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(interval, remaining))
        interval = min(interval * 1.5, max_interval)
    tail = log_tail(root, 15) if root is not None else ""
    raise ServerError("等待 llama-server 就绪超时（%ds，最后状态：%s）。日志末尾：\n%s"
                      % (timeout_s, last_detail, tail))


def verify_server_ready(api_base, *, expected_model=None, max_attempts=5,
                        base_delay=0.5, max_delay=8.0, total_timeout=30.0,
                        probe_timeout=3.0, proc=None, root=None):
    """有界重试 + 指数退避 + 总时长上限的服务就绪校验：
    1) 检查进程未早退（如提供 proc）；
    2) HTTP /health 必须返回 200 ok；
    3) HTTP /v1/models 必须返回可用模型（指定 expected_model 时需匹配）。
    """
    attempts = max(1, int(max_attempts))
    deadline = time.monotonic() + max(0.5, float(total_timeout))
    last_err = "服务未响应"

    for attempt in range(attempts):
        if proc is not None and proc.poll() is not None:
            tail = log_tail(root, 20) if root is not None else ""
            raise ServerError(
                "llama-server 进程已提前退出（exit=%s）。日志末尾：\n%s"
                % (proc.returncode, tail)
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break

        per_req_timeout = min(probe_timeout, max(0.2, remaining))
        h = probe_health(api_base, timeout=per_req_timeout)
        if not h["ok"]:
            last_err = "健康检查未通过（%s）：%s" % (h["status"], h["detail"])
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last_err = "验证 /v1/models 前总时长已耗尽"
                break
            m_ok, ids, m_err = models_ready(
                api_base,
                expected_model=expected_model,
                timeout=min(probe_timeout, max(0.2, remaining)),
            )
            if m_ok:
                return {
                    "ok": True,
                    "attempts": attempt + 1,
                    "models": ids,
                    "api_base": api_base,
                }
            last_err = "模型可用性检查失败：%s" % m_err

        if attempt < attempts - 1:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            delay = min(base_delay * (2 ** attempt), max_delay, remaining)
            if delay > 0:
                time.sleep(delay)

    raise ServerError(
        "本地模型服务健康检查失败（已尝试 %d 次，上限 %.1fs）：%s"
        % (attempts, total_timeout, last_err)
    )


def stop_managed(root):
    """只停 pid.json 登记且身份吻合的自有进程。
    返回 'stopped' / 'stale' / 'foreign' / 'external' / 'unverified' / 'none'。"""
    rec = load_pid(root)
    if not rec:
        return "none"
    if rec.get("owned") is False:
        return "external"
    ours, why = _is_ours(rec)
    if not ours:
        if any(k in why for k in ("其他程序", "复用", "不匹配")):
            clear_pid(root)
            return "foreign"
        if "进程已退出" in why or "缺少" in why:
            clear_pid(root)
            return "stale"
        # 无法读取命令行/创建时间但进程仍存活：绝不误杀，也不盲删记录
        return "unverified"
    pid = int(rec["pid"])
    if IS_WINDOWS:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=TASKKILL_TIMEOUT_S,
            )
        except Exception:
            pass
        for _ in range(12):
            if not _pid_alive(pid):
                break
            time.sleep(0.25)
        else:
            # 升级强杀前再次复验身份与启动时间，防窗口期内 PID 复用误杀。
            # 进程在优雅停止期间自己退出属于正常情况，不算 foreign。
            if _pid_alive(pid):
                still_ours, still_why = _is_ours(rec)
                if not still_ours:
                    if any(k in still_why for k in ("其他程序", "复用", "不匹配")):
                        clear_pid(root)
                        return "foreign"
                    if "进程已退出" in still_why:
                        clear_pid(root)
                        return "stopped"
                    return "unverified"
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=TASKKILL_TIMEOUT_S,
                    )
                except Exception:
                    pass
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _ in range(40):
            if not _pid_alive(pid):
                break
            time.sleep(0.25)
        else:
            if _pid_alive(pid):
                still_ours, still_why = _is_ours(rec)
                if not still_ours:
                    if any(k in still_why for k in ("其他程序", "复用", "不匹配")):
                        clear_pid(root)
                        return "foreign"
                    if "进程已退出" in still_why:
                        clear_pid(root)
                        return "stopped"
                    return "unverified"
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    clear_pid(root)
    return "stopped"


# ---------------------------------------------------------------- 验证


RE_OFFLOAD = re.compile(r"offloaded\s+(\d+)/(\d+)\s+layers", re.IGNORECASE)
RE_VULKAN_DEV = re.compile(r"using device Vulkan\d+ \((.+)\) \([^)]*\) -")


def _scan_offload_evidence(root):
    """有界扫描过滤后日志的头/尾，返回（最后一次 offloaded 匹配, Vulkan 设备名列表）。"""
    log = _read_log_head(root, max_bytes=LOG_HEAD_MAX_BYTES)
    m = None
    for m in RE_OFFLOAD.finditer(log):
        pass  # 取最后一次（加载完成后的最终值）
    selected = RE_VULKAN_DEV.findall(log)
    if m is None or not selected:
        # 兜底：若启动前言极长导致关键行超出前 512KB，补充扫描尾部 128KB
        tail_chunk = _read_log_tail_bytes(root, max_bytes=128 * 1024)
        if m is None:
            for m in RE_OFFLOAD.finditer(tail_chunk):
                pass
        if not selected:
            selected = RE_VULKAN_DEV.findall(tail_chunk)
    return m, selected


def verify_offload(root, mode, kind, expect_gpu_name=None):
    """依据过滤后的启动日志做卸载裁决（有界读取，避免大日志 OOM）。
    返回 (gpu名称, "N/M")；失败抛 ServerError（不回退）。

    stdout 经管道异步过滤落盘，证据行可能晚于健康检查刷入文件：完全无证据时
    在 VERIFY_EVIDENCE_RESCAN_S 窗口内有界重扫；窗口耗尽仍无证据（如自定义
    BBM_LLM_LOG_VERBOSITY=3 时日志本就没有这些行）才如实判失败，绝不误报成功。"""
    if kind == "cpu":
        return None, None
    deadline = time.monotonic() + max(0.0, float(VERIFY_EVIDENCE_RESCAN_S))
    m, selected = _scan_offload_evidence(root)
    # 裁决所需证据齐备才停扫（metal 只认 offloaded；Vulkan 需设备+卸载行都在）；
    # offloaded 0/N 也算证据 —— 判负立即生效，不做无意义等待。
    while True:
        verdict_ready = (m is not None) if kind == "metal" else (bool(selected) and m is not None)
        if verdict_ready:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(VERIFY_EVIDENCE_POLL_S, remaining))
        m, selected = _scan_offload_evidence(root)

    if kind == "metal":
        if not (m and int(m.group(1)) >= 1):
            raise ServerError(
                "Metal 卸载验证失败：日志未见有效 offloaded 层数。日志末尾：\n"
                + log_tail(root))
        return expect_gpu_name, "%s/%s" % (m.group(1), m.group(2))
    if not selected:
        raise ServerError("日志未确认模型使用 Vulkan 设备。日志末尾：\n" + log_tail(root))
    gpu_name = selected[-1]
    if expect_gpu_name and gpu_name != expect_gpu_name:
        raise ServerError("实际 Vulkan 设备 %s 与所选设备 %s 不符" % (gpu_name, expect_gpu_name))
    if not (m and int(m.group(1)) >= 1):
        raise ServerError(
            "GPU 模式卸载验证失败：日志显示 offloaded 0 层（llama.cpp 回落到了 CPU）。"
            "按设计不静默回退，请检查显卡驱动/Vulkan 运行库，或用 --local cpu 显式选择 CPU。"
            "日志末尾：\n" + log_tail(root))
    return gpu_name, "%s/%s" % (m.group(1), m.group(2))


# ---------------------------------------------------------------- 短试译


# 128×64 PNG containing “A red apple”, used during bootstrap without PDF dependencies.
_VISION_PROBE_PNG = (
    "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"
    "vnK+AAAAAElFTkSuQmCC"
)


def test_translate(api_base, timeout=None, *, vision=False):
    """一次 OpenAI 兼容短翻译（直连不走代理），非空即通过。返回译文。"""
    timeout = timeout or manifest.TEST_TIMEOUT_S
    payload = {
        "model": manifest.MODEL_ALIAS,
        "messages": [
            {"role": "system",
             "content": "You are a professional translation engine. "
                        "Output only the translation, no explanations."},
            {"role": "user",
             "content": "Translate the following into Simplified Chinese:\n"
                        "The weather is nice today. A local model test."},
        ],
        "max_tokens": 96,
        "temperature": 0,
        "stream": False,
    }
    if vision:
        payload["messages"] = [{"role": "user", "content": [
            {"type": "text", "text": "Translate the text in the image into Simplified Chinese."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _VISION_PROBE_PNG}},
        ]}]
    url = api_base.rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "mollibrary-bootstrap/1.0"},
        method="POST")
    opener = _direct_opener(url)
    try:
        with opener.open(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise ServerError("试译请求失败（HTTP %d）：%s" % (e.code, body))
    except Exception as e:
        raise ServerError("试译请求失败：%s" % e)
    try:
        text = data["choices"][0]["message"]["content"].strip()
    except Exception:
        raise ServerError("试译响应格式异常：%s" % json.dumps(data)[:300])
    if not text:
        raise ServerError("试译返回空内容")
    if vision and "苹果" not in text and "蘋果" not in text:
        raise ServerError("视觉试译未识别测试图中的 apple")
    return text


def alias_matches(api_base, timeout=3):
    """GET /v1/models，确认端口上的服务确为我们的别名（直连不走代理）。"""
    ok, _, _ = models_ready(api_base, expected_model=manifest.MODEL_ALIAS, timeout=timeout)
    return ok
