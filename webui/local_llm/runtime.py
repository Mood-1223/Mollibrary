"""llama-server 子进程管理：启动、健康检查、实际卸载验证、短试译、受控停止。

安全边界：
  - 只监听 127.0.0.1（固定写死，不读环境变量）；
  - 只管理 pid.json 里登记过、且进程命令行确实指向我们自己的 llama-server 的 PID；
    端口被无关程序占用时换端口，绝不杀占用者，也绝不按端口反查进程。
  - GPU 模式必须从 llama-server 日志确认真实卸载（offloaded N/M 层，N>=1），
    否则判定失败 —— 不静默回退 CPU。
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import manifest
from .store import cache_dir, clear_pid, load_pid, save_pid

IS_WINDOWS = os.name == "nt"
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ServerError(Exception):
    pass


# ---------------------------------------------------------------- 日志


def log_path(root):
    return cache_dir(root) / "logs" / "llama-server.log"


def _read_log(root):
    try:
        return log_path(root).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def log_tail(root, n=25):
    lines = _read_log(root).splitlines()
    return "\n".join(lines[-n:])


# ---------------------------------------------------------------- 端口


def pick_port(host, preferred=None):
    """preferred 空闲就用；否则向系统要一个空闲端口。只探测 127.0.0.1。"""
    def free(p):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind((host, p))
            return True
        except OSError:
            return False
        finally:
            s.close()

    if preferred and free(preferred):
        return preferred
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, 0))
        return s.getsockname()[1]
    finally:
        s.close()


# ---------------------------------------------------------------- 进程身份


def _pid_alive(pid):
    if pid <= 0:
        return False
    if IS_WINDOWS:
        out = subprocess.run(
            ["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        line = out.stdout.decode("utf-8", "replace").strip()
        return bool(line) and not line.upper().startswith('"INFO"')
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


def _pid_cmdline(pid):
    if IS_WINDOWS:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine" % pid],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return out.stdout.decode("utf-8", "replace").strip()
    for src in (Path("/proc/%d/cmdline" % pid),):
        try:
            return src.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
        except OSError:
            pass
    out = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return out.stdout.decode("utf-8", "replace").strip()


def _is_ours(rec):
    """pid.json 记录的身份与当前进程对得上才算我们的子进程。"""
    if not rec:
        return False, "无 pid 记录"
    pid = rec.get("pid") or 0
    if not _pid_alive(pid):
        return False, "进程已退出"
    server_path = str(rec.get("server_path") or "")
    if not server_path:
        return False, "记录缺少 server_path"
    cmd = _pid_cmdline(pid)
    if not cmd:
        return False, "无法读取进程命令行（宁可不管理，也不误杀）"
    if server_path.lower() not in cmd.lower():
        return False, "PID %d 现在是其他程序（%s），不触碰" % (pid, cmd[:80])
    return True, "PID %d" % pid


def running_healthy(root):
    """已有健康服务则返回 api_base；若是我们的进程但不健康则停掉并返回 None。"""
    rec = load_pid(root)
    ours, why = _is_ours(rec)
    if not ours:
        if rec and "其他程序" in why:
            clear_pid(root)  # PID 被复用，作废记录（不杀进程）
        return None
    api_base = rec.get("api_base") or ""
    if api_base and health_ok(api_base, timeout=3):
        return api_base
    stop_managed(root)
    return None


# ---------------------------------------------------------------- 启停


def build_args(server_path, model_path, host, port, ctx, parallel, threads,
               kind, ngl):
    args = [
        str(server_path), "-m", str(model_path),
        "--alias", manifest.MODEL_ALIAS,
        "--host", host, "--port", str(port),
        "--ctx-size", str(ctx), "--parallel", str(parallel),
        "--threads", str(threads),
    ]
    if kind != "cpu":
        args += ["--n-gpu-layers", str(ngl), "--verbosity", "4"]
    return args


def start(root, server_path, model_path, host, port, ctx, parallel,
          kind, ngl, device=None):
    lp = log_path(root)
    lp.parent.mkdir(parents=True, exist_ok=True)
    threads = max(2, min(4, os.cpu_count() or 2))
    with open(lp, "w", encoding="utf-8") as log:
        env = os.environ.copy()
        if device:
            env.pop("GGML_VK_VISIBLE_DEVICES", None)
        args = build_args(server_path, model_path, host, port, ctx, parallel,
                          threads, kind, ngl)
        if device:
            args += ["--device", device]
        flags = 0
        if IS_WINDOWS:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | \
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                cwd=str(Path(server_path).parent), env=env, creationflags=flags)
        else:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                cwd=str(Path(server_path).parent), env=env,
                start_new_session=True)
    save_pid(root, {
        "pid": proc.pid,
        "server_path": str(server_path),
        "api_base": "http://%s:%d/v1" % (host, port),
        "host": host, "port": port,
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    return proc


def health_ok(api_base, timeout=3):
    url = api_base.rstrip("/") + "/health"
    try:
        with _LOCAL_OPENER.open(url, timeout=timeout) as r:
            return r.status == 200
    except urllib.error.HTTPError as e:
        if e.code == 503:
            return False  # 模型加载中，继续等
        return False
    except Exception:
        return False


def wait_health(api_base, timeout_s, root=None):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if health_ok(api_base, timeout=3):
            return
        time.sleep(1.0)
    tail = log_tail(root, 15) if root is not None else ""
    raise ServerError("等待 llama-server 就绪超时（%ds）。日志末尾：\n%s"
                      % (timeout_s, tail))


def stop_managed(root):
    """只停 pid.json 登记且身份吻合的进程。返回 'stopped' / 'stale' / 'foreign' / 'none'。"""
    rec = load_pid(root)
    ours, why = _is_ours(rec)
    if not rec:
        return "none"
    if not ours:
        if "其他程序" in why:
            clear_pid(root)
            return "foreign"
        clear_pid(root)
        return "stale"
    pid = rec["pid"]
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(6):
            if not _pid_alive(pid):
                break
            time.sleep(0.5)
        else:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _ in range(20):
            if not _pid_alive(pid):
                break
            time.sleep(0.5)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    clear_pid(root)
    return "stopped"


# ---------------------------------------------------------------- 验证


RE_OFFLOAD = re.compile(r"offloaded\s+(\d+)/(\d+)\s+layers", re.IGNORECASE)


def verify_offload(root, mode, kind, expect_gpu_name=None):
    """依据日志做卸载裁决。返回 (gpu名称, "N/M")；失败抛 ServerError（不回退）。"""
    log = _read_log(root)
    if kind == "cpu":
        return None, None
    m = None
    for m in RE_OFFLOAD.finditer(log):
        pass  # 取最后一次（加载完成后的最终值）
    if kind == "metal":
        if not (m and int(m.group(1)) >= 1):
            raise ServerError(
                "Metal 卸载验证失败：日志未见有效 offloaded 层数。日志末尾：\n"
                + log_tail(root))
        return expect_gpu_name, "%s/%s" % (m.group(1), m.group(2))
    selected = re.findall(r"using device Vulkan\d+ \((.+)\) \([^)]*\) -", log)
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


def test_translate(api_base, timeout=None):
    """一次 OpenAI 兼容短翻译，非空即通过。返回译文。"""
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
    req = urllib.request.Request(
        api_base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "mollibrary-bootstrap/1.0"},
        method="POST")
    try:
        with _LOCAL_OPENER.open(req, timeout=timeout) as r:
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
    return text


def alias_matches(api_base):
    """GET /v1/models，确认端口上的服务确为我们的别名（用于端口被占时的判别）。"""
    url = api_base.rstrip("/") + "/models"
    try:
        with _LOCAL_OPENER.open(url, timeout=3) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        ids = [m.get("id") for m in data.get("data", [])]
        return manifest.MODEL_ALIAS in ids
    except Exception:
        return False
