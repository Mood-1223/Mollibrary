"""GPU 枚举与设备模式解析。

枚举结果是「展示与选择」用；真正的裁决在启动后的卸载验证（runtime.verify）——
日志里 llama.cpp 报告了什么才算什么，本模块的误判不会导致错误静默通过。
"""

import os
import re
import subprocess

from . import manifest


def detect_os():
    if os.name == "nt":
        return "windows"
    plat = os.uname().sysname.lower() if hasattr(os, "uname") else ""
    if plat == "darwin":
        return "darwin"
    return "linux"


def detect_arch():
    m = os.uname().machine.lower() if hasattr(os, "uname") else "x64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    return "x64"


def build_kind_for(mode, os_name):
    """设备模式 -> 需要的官方构建类型。cpu 模式才用 CPU 构建，绝不静默互替。"""
    if mode == "cpu":
        return "cpu"
    if os_name == "darwin":
        return "metal" if detect_arch() == "arm64" else "cpu"
    return "vulkan"


def normalize_mode(raw):
    """'auto' | 'cpu' | 'gpu:<n>' | 'skip' -> 归一化字符串；非法输入抛 ValueError。"""
    raw = (raw or "").strip().lower()
    if raw in ("", "auto"):
        return "auto"
    if raw in ("skip", "none", "off", "s"):
        return "skip"
    if raw == "cpu":
        return "cpu"
    m = re.fullmatch(r"gpu[:=]?(\d+)", raw)
    if m:
        return "gpu:%d" % int(m.group(1))
    raise ValueError("无法识别的设备模式：%r（可用 auto / cpu / gpu:<序号> / skip）" % raw)


def _run(cmd, timeout=15):
    try:
        p = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
    except Exception:
        return None
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8", "replace")


def _parse_vulkaninfo():
    """vulkaninfo --summary 能给出 Vulkan 的真实设备顺序（与 llama.cpp 一致），
    有就用它作为权威顺序；没有则退回各平台探测，顺序可能与 Vulkan 有偏差。"""
    exe = "vulkaninfo.cmd" if detect_os() == "windows" else "vulkaninfo"
    out = _run([exe, "--summary"])
    if not out:
        return None
    gpus, cur = [], {}
    for line in out.splitlines():
        m = re.match(r"\s*deviceName\s*=\s*(.+)", line)
        if m:
            cur = {"name": m.group(1).strip()}
            continue
        m = re.match(r"\s*deviceType\s*=\s*(.+)", line)
        if m and cur:
            cur["via"] = "vulkaninfo"
            gpus.append(cur)
            cur = {}
    return gpus or None


def _nvidia_smi():
    out = _run(["nvidia-smi", "-L"])
    if not out:
        return []
    gpus = []
    for line in out.splitlines():
        m = re.match(r"GPU\s+(\d+):\s+(.+?)\s+\(UUID", line)
        if m:
            gpus.append({"name": m.group(2).strip(), "via": "nvidia-smi"})
    return gpus


def _linux_pci():
    out = _run(["lspci", "-nn"])
    if not out:
        return []
    gpus = []
    seen = set()
    for line in out.splitlines():
        m = re.search(r"\[(03\d[02]|0300|0302)\]:\s+(.*)", line)
        if not m:
            continue
        desc = m.group(2)
        name = re.sub(r"\[[0-9a-f:]{4,}\]", "", desc).strip()
        name = re.sub(r"\(rev [^)]*\)", "", name).strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        gpus.append({"name": name, "via": "lspci"})
    return gpus


_WINDOWS_VIRTUAL_GPU_RE = re.compile(
    r"virtual\s*display|microsoft\s+basic|parsec|gameviewer|indirect\s+display"
    r"|spacedesk|citrix|vmware|remote\s+desktop",
    re.I,
)


def _windows_wmi():
    out = _run([
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }",
    ])
    if not out:
        return []
    gpus = []
    for line in out.splitlines():
        name = line.strip()
        if name:
            gpus.append({"name": name, "via": "wmi"})
    # 存在物理显卡时过滤虚拟显示器驱动，降低与 Vulkan 设备序号错位的概率
    physical = [g for g in gpus if not _WINDOWS_VIRTUAL_GPU_RE.search(g["name"])]
    return physical or gpus


def _darwin_sp():
    out = _run(["system_profiler", "SPDisplaysDataType"])
    gpus = []
    for line in out.splitlines():
        m = re.match(r"\s*Chipset Model:\s*(.+)", line)
        if m:
            gpus.append({"name": m.group(1).strip(), "via": "system_profiler"})
    return gpus


def enumerate_gpus(os_name=None):
    """返回 [{index, name, via}]；index 是本列表顺序，作为 gpu:<n> 的选择序号。
    尽量优先采用 vulkaninfo 的顺序（与 llama.cpp 实际枚举一致）。"""
    os_name = os_name or detect_os()
    gpus = _parse_vulkaninfo()
    if not gpus:
        if os_name == "linux":
            gpus = _nvidia_smi() or _linux_pci()
        elif os_name == "windows":
            gpus = _nvidia_smi() or _windows_wmi()
        else:
            gpus = _darwin_sp()
    out = []
    for g in gpus:
        name = g.get("name", "").strip()
        if not name:
            continue
        out.append({"index": len(out), "name": name, "via": g.get("via", "")})
    return out


def enumerate_runtime_gpus(server_path):
    """Use device IDs reported by the exact llama-server binary we launch."""
    env = os.environ.copy()
    env.pop("GGML_VK_VISIBLE_DEVICES", None)
    result = subprocess.run(
        [str(server_path), "--list-devices"], cwd=str(server_path.parent),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        errors="replace", timeout=20, env=env,
    )
    if result.returncode:
        raise RuntimeError("llama-server 无法枚举 Vulkan 设备")
    devices = []
    for index, name in re.findall(r"^\s*Vulkan(\d+):\s*(.+)$", result.stdout, re.M):
        if re.search(r"llvmpipe|lavapipe|swiftshader|software", name, re.I):
            continue
        memory = re.search(r"\s+\((\d+) MiB, (\d+) MiB free\)\s*$", name)
        device = {"index": int(index), "name": name.strip(), "via": "Vulkan"}
        if memory:
            device.update(name=name[:memory.start()].strip(),
                          vram_mib=int(memory[1]), free_vram_mib=int(memory[2]))
        devices.append(device)
    return devices


def mode_label(mode):
    if mode == "cpu":
        return "CPU（官方 CPU 构建）"
    if mode == "auto":
        return "自动选择 GPU"
    if mode.startswith("gpu:"):
        idx = int(mode.split(":")[1])
        gpus = enumerate_gpus()
        if 0 <= idx < len(gpus):
            return "GPU %d: %s" % (idx, gpus[idx]["name"])
        return "GPU %d" % idx
    return mode


def runtime_asset(os_name, arch, kind):
    key = (os_name, arch, kind)
    asset = manifest.LLAMA_ASSETS.get(key)
    if not asset:
        raise RuntimeError(
            "固定的版本清单中没有适配 %s/%s/%s 的官方构建" % (os_name, arch, kind))
    return asset
