#!/usr/bin/env python3
"""Mollibrary WebUI 一键启动引导（bootstrap）
================================================
负责在首次运行时自动完成：
  1. 探测合适的 Python 解释器（3.10 / 3.11 / 3.12）
  2. 创建项目内虚拟环境 .venv
  3. 安装主依赖（requirements.txt）+ WebUI 依赖（webui/requirements-webui.txt）
  4. 可选：配置并拉起本地翻译模型（webui/local_llm/，llama.cpp + Hy-MT2-1.8B）
  5. 预检端口，然后拉起 webui/server.py

仅依赖 Python 标准库，自身可在任意 Python（含 3.13）上运行。
供 webui/start_webui.sh 与 webui/start_webui.bat 调用。

用法：
  python bootstrap.py                 正常启动（自动配置环境）
  python bootstrap.py --check         只诊断，不做任何修改
  python bootstrap.py --reinstall     强制重装依赖
  python bootstrap.py --recreate-venv 重建 .venv
  python bootstrap.py --python <path> 指定解释器
  python bootstrap.py --setup         打开完整安装向导，支持多个本地模型
  python bootstrap.py --configure-local      交互式重新配置本地模型
  python bootstrap.py --local auto|cpu|gpu:N|skip   非交互指定本地模型模式
  python bootstrap.py --extras pdf|ocr|skip|ask   可选 PDF/OCR 依赖（默认首次启动询问）
  python bootstrap.py --local-model hymt2-1.8b|translategemma-4b|hunyuan-mt-7b|index-translate-2b|index-translate-9b   选择本地模型
  python bootstrap.py --stop-local           停止本启动器拉起的 llama-server

本地模型阶段：交互终端首次运行时询问是否配置；非交互环境不阻塞、直接跳过。
配置/启动失败只告警，WebUI 照常使用此前外部 API 设置，绝不静默回退。

环境变量：
  BBM_PYTHON       指定解释器（等价 --python）
  BBM_PIP_INDEX     pip 镜像源（如 https://pypi.tuna.tsinghua.edu.cn/simple）
  BBM_WEBUI_HOST    服务地址（默认 127.0.0.1），透传给 server.py
  BBM_WEBUI_PORT    服务端口（默认 8723），透传给 server.py
  BBM_LLM_CACHE     本地模型缓存目录（默认 webui/.llm-cache）
  BBM_LLM_PORT      本地服务端口偏好（默认 8724，被占自动换新端口）
  BBM_LLM_NGL       GPU 卸载层数（默认 16，保守值）
  BBM_HF_MIRROR     HuggingFace 镜像（如 https://hf-mirror.com）
  BBM_GH_PROXY      GitHub 下载代理前缀

注意：server.py 用 sys.executable 派生翻译子进程，因此主依赖与 WebUI 依赖
必须装在同一个 venv 中——本脚本正是把两者一起装进 .venv。
"""

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "webui"))  # local_llm 包所在目录
VENV = ROOT / ".venv"
STAMP = VENV / ".bbm-deps.sha256"
REQS = [ROOT / "requirements.txt", ROOT / "webui" / "requirements-webui.txt"]
SERVER = ROOT / "webui" / "server.py"
# requirements.txt 为 PDM 全 == 锁定，这些版本只有 3.10-3.12 的预编译 wheel；
# 锁文件重新生成后可在此调整允许区间。
ALLOWED = {(3, 10), (3, 11), (3, 12)}
SCHEMA = "bbm-bootstrap-v1"
IS_WINDOWS = os.name == "nt"

PROBE = (
    'import sys, json; '
    'print(json.dumps({"v": list(sys.version_info[:2]), "exe": sys.executable}))'
)


def setup_stdio():
    # Windows 控制台输出中文兜底（py3.7+ 支持 reconfigure）
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def info(msg):
    # flush=True：stdout 重定向到文件/管道时是块缓冲，若不 flush，
    # 后面 os.execv 替换进程会丢弃未刷出的进度提示
    print("[bootstrap] " + msg, flush=True)


def warn(msg):
    print("[bootstrap][WARN] " + msg, file=sys.stderr, flush=True)


def die(msg, code=1):
    print("[bootstrap][ERROR] " + msg, file=sys.stderr, flush=True)
    sys.exit(code)


def fmt_ver(v):
    return "%d.%d" % (v[0], v[1])


# ---------------------------------------------------------------- Python 探测


def build_candidates(explicit_arg):
    """返回 (候选命令列表, 是否显式指定)。显式指定时只用那一个。"""
    explicit = explicit_arg or os.environ.get("BBM_PYTHON")
    if explicit:
        return [[explicit]], True
    cands = []
    if IS_WINDOWS:
        launcher = shutil.which("py")
        # 规避 Windows Store 的 App 执行别名（WindowsApps 目录下的假 python）
        if launcher and "WindowsApps" not in launcher:
            for minor in (12, 11, 10):
                cands.append(["py", "-3.%d" % minor])
    for name in ("python3.12", "python3.11", "python3.10", "python3", "python"):
        cands.append([name])
    return cands, False


def probe(cmd):
    """实际执行候选解释器获取版本与真实路径；不可用返回 None。"""
    try:
        path = shutil.which(cmd[0])
    except Exception:
        return None
    if not path or "WindowsApps" in path:
        return None
    try:
        out = subprocess.run(
            cmd + ["-c", PROBE],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    try:
        data = json.loads(out.stdout.strip())
        return {"v": tuple(data["v"]), "exe": data["exe"], "cmd": cmd}
    except Exception:
        return None


def find_python(cands):
    """返回 (命中的解释器信息, 被拒列表[(cmd, 版本)])。"""
    rejected = []
    for cand in cands:
        hit = probe(cand)
        if hit is None:
            continue
        if hit["v"] in ALLOWED:
            return hit, rejected
        rejected.append((cand, hit["v"]))
    return None, rejected


def install_hints():
    if IS_WINDOWS:
        return [
            "Windows:",
            "  方式一: winget install Python.Python.3.12",
            "  方式二: 到 https://www.python.org/downloads/ 下载安装，",
            "          务必勾选 'Add python.exe to PATH'。",
        ]
    if sys.platform == "darwin":
        return ["macOS:", "  brew install python@3.12"]
    return [
        "Debian/Ubuntu:",
        "  sudo apt install python3.12 python3.12-venv",
        "  （较老版本可先添加 deadsnakes PPA）",
        "Fedora/RHEL:",
        "  sudo dnf install python3.12",
    ]


def report_no_python(rejected, explicit):
    too_new = sorted(set(v for _, v in rejected if v > (3, 12)))
    too_old = sorted(set(v for _, v in rejected if v < (3, 10)))
    lines = ["=" * 62, "未找到可用的 Python 解释器（需要 3.10 / 3.11 / 3.12）。"]
    if explicit:
        lines.append("你通过 BBM_PYTHON / --python 指定的解释器不可用，或版本不在该区间。")
    if too_new:
        lines += [
            "",
            "检测到 Python %s，但 requirements.txt 中的锁定依赖"
            % ", ".join(fmt_ver(v) for v in too_new),
            "（pydantic-core / tiktoken / tokenizers 等）尚无这些版本的预编译 wheel，",
            "因此暂不支持。请改装 3.10-3.12，或用 BBM_PYTHON 指向一个 3.10-3.12 解释器。",
            "",
            "conda 用户示例：",
            "  conda create -n bbm python=3.12",
            "  Linux/macOS: BBM_PYTHON=<env路径>/bin/python ./webui/start_webui.sh",
        ]
    if too_old:
        lines += [
            "",
            "检测到 Python %s，版本过老（需要 >= 3.10）。"
            % ", ".join(fmt_ver(v) for v in too_old),
        ]
    if not rejected:
        lines += ["", "系统中似乎没有安装任何 Python。请安装 3.10-3.12："]
    lines += [""] + install_hints() + ["=" * 62]
    die("\n".join(lines))


# ---------------------------------------------------------------- venv 管理


def venv_python():
    if IS_WINDOWS:
        return str(VENV / "Scripts" / "python.exe")
    return str(VENV / "bin" / "python")


def pip_ok(vpy):
    try:
        out = subprocess.run(
            [vpy, "-m", "pip", "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        return out.returncode == 0
    except Exception:
        return False


def venv_health_ok():
    """目录存在 != 可用：python 可执行 + pyvenv.cfg + 版本合规 + pip 可用 才算健康。"""
    if not VENV.exists():
        return False
    vpy = venv_python()
    if not os.path.exists(vpy) or not (VENV / "pyvenv.cfg").exists():
        return False
    hit = probe([vpy])
    if not hit or hit["v"] not in ALLOWED:
        return False
    return pip_ok(vpy)


def remove_venv():
    if not VENV.exists():
        return
    try:
        shutil.rmtree(VENV)
        return
    except Exception:
        pass
    # Windows 上 .venv 可能被杀软/编辑器锁定，删不掉就改名绕过
    broken = VENV.with_name("%s.broken.%d" % (VENV.name, int(time.time())))
    try:
        VENV.rename(broken)
        warn("无法直接删除 .venv（可能被占用），已改名为 %s，请稍后手动删除。" % broken.name)
    except Exception as e:
        die("无法清理旧的 .venv：%s\n请手动删除该目录后重试。" % e)


def create_venv(py_exe):
    info("正在用 %s 创建虚拟环境 .venv ..." % py_exe)
    rc = subprocess.call([py_exe, "-m", "venv", str(VENV)])
    if rc != 0:
        die(
            "创建虚拟环境失败（退出码 %d）。\n"
            "Debian/Ubuntu 用户请确认已安装 venv 支持包，例如：\n"
            "  sudo apt install python3.12-venv" % rc
        )
    vpy = venv_python()
    if not pip_ok(vpy):
        info("venv 内缺少 pip，尝试 ensurepip ...")
        subprocess.call([vpy, "-m", "ensurepip", "--upgrade"])
        if not pip_ok(vpy):
            die("虚拟环境中没有可用的 pip。\nDebian/Ubuntu 用户请安装 python3.x-venv 包后重试。")
    return vpy


def create_with_detected(args):
    cands, explicit = build_candidates(args.python)
    found, rejected = find_python(cands)
    if not found:
        report_no_python(rejected, explicit)
    info("选用 Python %s: %s" % (fmt_ver(found["v"]), found["exe"]))
    return create_venv(found["exe"])


# ---------------------------------------------------------------- 依赖安装


def get_venv_py_version(vpy):
    hit = probe([vpy])
    return fmt_ver(hit["v"]) if hit else "unknown"


def deps_signature(pyver):
    """依赖指纹 = schema + venv 解释器版本 + 两个 requirements 的有效行。

    注释/空行不参与哈希（归一化），避免改个注释就触发重装；
    解释器版本纳入指纹，venv 内 Python 变了也会触发重装。
    """
    h = hashlib.sha256()
    h.update(SCHEMA.encode("utf-8"))
    h.update(pyver.encode("utf-8"))
    for req in REQS:
        for line in req.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            h.update(line.encode("utf-8"))
    return h.hexdigest()


def run_streaming(cmd, env=None):
    """实时转发输出（让用户看到进度），同时保留末尾若干行用于失败诊断。"""
    tail = deque(maxlen=20)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            encoding="utf-8",
            errors="replace",
        )
    except Exception as e:
        return 127, ["无法执行命令：%s" % e]
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        tail.append(line.rstrip("\n"))
    proc.wait()
    return proc.returncode, list(tail)


def handle_install_failure(tail):
    joined = "\n".join(tail).lower()
    net_kw = (
        "connection", "timeout", "could not resolve", "temporary failure",
        "network", "unreachable", "read timed out", "failed to establish",
    )
    lines = ["", "依赖安装失败。pip 输出末尾："] + list(tail[-20:])
    if any(k in joined for k in net_kw):
        lines += [
            "",
            "这看起来是网络问题。国内用户可改用镜像源后重试：",
            "  Linux/macOS: BBM_PIP_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple ./webui/start_webui.sh",
            "  Windows:     先执行 set BBM_PIP_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple 再运行 start_webui.bat",
            "公司/校园网络可能还需设置 HTTP_PROXY / HTTPS_PROXY 代理。",
        ]
    else:
        lines += ["", "可尝试重跑启动脚本（会自动续装），或用 --reinstall 强制重装。"]
    die("\n".join(lines))


def install_deps(vpy, reinstall):
    for req in REQS:
        if not req.exists():
            die("依赖清单不存在：%s" % req)
    sig = deps_signature(get_venv_py_version(vpy))
    if not reinstall and STAMP.exists():
        try:
            if STAMP.read_text(encoding="utf-8").strip() == sig:
                info("依赖无变化，跳过安装。")
                return
        except Exception:
            pass
    info("正在安装依赖（首次约需 2-5 分钟，请耐心等待）...")
    # 先升级 pip：老 pip 有解析器/元数据缺陷，可能导致拉不到合适的 wheel
    run_streaming([vpy, "-m", "pip", "install", "--upgrade", "pip", "--disable-pip-version-check"])
    cmd = [vpy, "-m", "pip", "install", "--disable-pip-version-check", "--retries", "3", "--timeout", "60"]
    for req in REQS:
        cmd += ["-r", str(req)]
    env = os.environ.copy()
    mirror = os.environ.get("BBM_PIP_INDEX")
    if mirror and not env.get("PIP_INDEX_URL"):
        env["PIP_INDEX_URL"] = mirror
        info("使用镜像源：%s" % mirror)
    rc, tail = run_streaming(cmd, env=env)
    if rc != 0:
        handle_install_failure(tail)
    # 只有安装成功才写 stamp，中断/失败不会留下"已装好"的假象
    STAMP.write_text(sig, encoding="utf-8")
    info("依赖安装完成。")


# ---------------------------------------------------------------- 可选依赖（PDF / OCR）

EXTRAS_FILE = VENV / ".bbm-extras"
SETUP_FILE = VENV / ".bbm-setup.json"
# protobuf 必须钉在翻译栈兼容区间内，否则 google.generativeai 会损坏（见 requirements-pdf.txt）
EXTRAS_PINS = ["protobuf>=4.25.8,<5"]
EXTRAS_PACKAGES = {
    "pdf": ["PyMuPDF>=1.24", "pymupdf4llm>=0.5", "Pillow>=10.0"],
    "ocr": ["PyMuPDF>=1.24", "pymupdf4llm>=0.5", "Pillow>=10.0",
            "rapidocr>=3.0", "onnxruntime>=1.17"],
}


def _read_extras():
    try:
        return EXTRAS_FILE.read_text(encoding="utf-8").strip() or None
    except Exception:
        return None


def _ask_extras(*, full_setup=False):
    print("-" * 62, flush=True)
    info("可选功能：PDF 文档处理")
    info("  [1] 文字 PDF：提取已有文字（PyMuPDF）")
    info("  [2] 文字 PDF + OCR：另装 RapidOCR 和 ONNX Runtime 识别扫描页文字")
    info("  [s] 跳过（选择视觉直译时自动补齐 PDF 基础组件）" if full_setup else
         "  [s] 暂不安装（之后可用 --extras ask 再选）")
    while True:
        try:
            raw = input("请选择 [1/2/s]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(flush=True)
            return None  # 未决定，下次再问
        if raw in ("1", "2", "s"):
            return {"1": "pdf", "2": "ocr", "s": "skip"}[raw]
        info("输入无效，请重选。")


def run_extras_stage(vpy, args):
    """可选依赖选择与安装；任何失败只告警，不阻断 WebUI。"""
    want = args.extras
    saved = _read_extras()
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if want in (None, "auto"):
        if saved is not None:
            return
        if not interactive:
            return
        want = _ask_extras()
        if want is None:
            return
    elif want == "ask":
        if not interactive:
            warn("--extras ask 需要交互终端，已跳过。")
            return
        want = _ask_extras()
        if want is None:
            return
    install_extras(vpy, want)


def install_extras(vpy, want):
    """Install the selected PDF components and record a successful choice."""
    if want == "skip":
        EXTRAS_FILE.write_text("skip", encoding="utf-8")
        info("已跳过可选依赖（记住此选择）。")
        return True
    pkgs = EXTRAS_PACKAGES[want] + EXTRAS_PINS
    info("正在安装可选依赖 [%s]：%s" % (want, " ".join(pkgs)))
    cmd = [vpy, "-m", "pip", "install", "--disable-pip-version-check",
           "--retries", "3", "--timeout", "60"] + pkgs
    env = os.environ.copy()
    mirror = os.environ.get("BBM_PIP_INDEX")
    if mirror and not env.get("PIP_INDEX_URL"):
        env["PIP_INDEX_URL"] = mirror
    rc, tail = run_streaming(cmd, env=env)
    if rc != 0:
        warn("可选依赖安装失败（不影响其他功能）。pip 输出末尾：\n  " + "\n  ".join(tail[-8:]))
        return False
    # 验证翻译栈未被破坏
    rc2, tail2 = run_streaming([vpy, "-c", "import google.generativeai, proto; print('translation stack OK')"])
    if rc2 != 0:
        warn("安装后翻译栈 (google.generativeai) 导入失败，请反馈：\n  " + "\n  ".join(tail2[-4:]))
        return False
    EXTRAS_FILE.write_text(want, encoding="utf-8")
    info("可选依赖安装完成。")
    return True


# ---------------------------------------------------------------- 首次启动向导


def _select_models(prompt, entries):
    keys = list(entries)
    for i, key in enumerate(keys, 1):
        info("  [%d] %s" % (i, entries[key]))
    info("  [s] 跳过")
    while True:
        raw = input(prompt).strip().lower()
        if raw in ("", "s"):
            return []
        try:
            choices = [int(item) for item in raw.replace("，", ",").split(",")]
            if all(1 <= i <= len(keys) for i in choices):
                return list(dict.fromkeys(keys[i - 1] for i in choices))
        except ValueError:
            pass
        info("请输入有效编号，多个编号用逗号分隔。")


def _cached_model_file(cache, entry):
    try:
        return (cache / entry["file"]).stat().st_size == entry["bytes"]
    except OSError:
        return False


def _choose_startup_model(llm, choices):
    keys = list(choices)
    for i, key in enumerate(keys, 1):
        info("  [%d] %s%s" % (i, llm.manifest.MODEL_CATALOG[key]["label"],
                              "（视觉）" if choices[key] else ""))
    while True:
        raw = input("请选择一个启动模型，或 [s/回车] 只准备文件: ").strip().lower()
        if raw in ("", "s"):
            return None, None
        if raw.isdecimal() and 1 <= int(raw) <= len(keys):
            key = keys[int(raw) - 1]
            break
        info("请输入有效编号。")
    while True:
        try:
            mode = llm.devices.normalize_mode(input("设备 [auto/回车 / cpu / gpu:序号]: "))
            if mode != "skip":
                return key, mode
        except ValueError as exc:
            info(str(exc))


def _collect_setup(llm):
    catalog = llm.manifest.MODEL_CATALOG
    cache = llm.store.cache_dir(ROOT) / "models"
    saved = llm.store.load(ROOT) or {}
    while True:
        info("Mollibrary 首次启动配置")
        info("1/4 PDF 组件")
        extras = _ask_extras(full_setup=True)
        if extras is None:
            return None
        info("2/4 普通本地翻译模型")
        text_keys = _select_models("选择编号（可多选）[回车跳过]: ",
                                   {key: entry["label"] for key, entry in catalog.items()})
        info("3/4 扫描页视觉直译模型")
        vision_keys = _select_models("选择编号（可多选）[回车跳过]: ", {
            key: "%s + 视觉投影（共 %.2f GB）" % (
                key, (entry["bytes"] + entry["mmproj"]["bytes"]) / 1e9)
            for key, entry in catalog.items() if entry.get("mmproj")
        })
        if vision_keys and extras == "skip":
            extras = "pdf"
        choices = {
            key: key == saved.get("model_key") and bool(saved.get("vision_enabled"))
            for key, entry in catalog.items() if _cached_model_file(cache, entry)
        }
        models = dict.fromkeys(text_keys, False)
        models.update(dict.fromkeys(vision_keys, True))
        choices.update(models)
        info("4/4 启动时加载一个模型")
        active, mode = _choose_startup_model(llm, choices) if choices else (None, None)
        if active:
            models[active] = choices[active]

        info("安装摘要  ·  PDF 组件 %s" % {"skip": "跳过", "pdf": "文字 PDF", "ocr": "文字 PDF + OCR"}[extras])
        download = 0
        for key, vision in models.items():
            entry = catalog[key]
            for item in (entry, entry["mmproj"]) if vision else (entry,):
                cached = _cached_model_file(cache, item)
                info("  %s [%s]" % (item["file"], "已有，待校验" if cached else "待下载"))
                if not cached:
                    download += item["bytes"]
        info("预计下载模型 %.2f GB，Python 依赖另计。" % (download / 1e9))
        if active:
            kind = llm.devices.build_kind_for(mode, llm.devices.detect_os())
            info("llama.cpp  ·  %s 构建（按需下载）" % kind)
        info("启动模型  ·  %s" % ("%s / %s" % (active, mode) if active else "暂不加载"))
        info("Calibre  ·  " + ("已检测到 ebook-convert" if shutil.which("ebook-convert")
                             else "未检测到 ebook-convert，AZW3/MOBI 需要另装 Calibre"))
        info("云端接口可在 WebUI「模型中心」配置。")
        while True:
            answer = input("[Enter] 安装  [b] 重选  [q] 退出: ").strip().lower()
            if answer in ("", "b", "q"):
                break
        if answer == "q":
            return None
        if not answer:
            return {"extras": extras, "models": models, "active": active, "mode": mode,
                    "active_vision": choices.get(active, False)}


def _save_setup(plan):
    tmp = SETUP_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(SETUP_FILE)


def run_first_setup(vpy, args, llm, plan):
    os.environ.pop("BBM_ACTIVE_LOCAL_MODEL", None)
    if args.setup or plan is None:
        try:
            plan = _collect_setup(llm)
        except (EOFError, KeyboardInterrupt):
            print(flush=True)
            return False
        if plan is None:
            return False
        _save_setup(plan)
    else:
        info("继续首次安装中尚未完成的组件。可用 --setup 重新选择。")

    if plan["extras"] is not None and (
            _read_extras() == plan["extras"] or install_extras(vpy, plan["extras"])):
        plan["extras"] = None
        _save_setup(plan)
    for key, vision in list(plan["models"].items()):
        try:
            llm.manifest.select_model(key)
            llm.fetch.ensure_model(ROOT)
            if vision:
                llm.fetch.ensure_mmproj(ROOT)
        except Exception as exc:
            warn("%s 未准备好：%s" % (key, exc))
        else:
            info("%s 已就绪%s。" % (key, "（含视觉投影）" if vision else ""))
            del plan["models"][key]
            _save_setup(plan)

    active = plan["active"]
    if active and active not in plan["models"]:
        if run_local_stage(args, local_mode=plan["mode"], model_key=active,
                           enable_vision=plan["active_vision"]):
            plan["active"] = None
    elif not active and not args.setup:
        # A retry for another component still starts a previously configured model.
        if plan.get("resume_saved_model"):
            run_local_stage(args, interactive=False)
    if active and plan["active"] is None:
        plan["resume_saved_model"] = True
    plan["complete"] = plan["extras"] is None and not plan["models"] and not plan["active"]
    _save_setup(plan)
    if not plan["complete"]:
        warn("部分组件未就绪。WebUI 将继续启动，下次交互启动可继续安装。")
    return True


# ---------------------------------------------------------------- 本地模型阶段


def import_local_llm():
    try:
        import local_llm  # noqa: PLC0415 - 惰性导入，包缺失时仅影响本地模型功能
    except Exception as e:  # noqa: BLE001
        warn("无法加载本地模型模块（webui/local_llm）：%s" % e)
        return None
    return local_llm


def run_local_stage(args, *, local_mode=None, model_key=None, enable_vision=None, interactive=None):
    """本地模型：配置/复用/拉起。任何失败都只告警，不阻断 WebUI。"""
    llm = import_local_llm()
    if llm is None:
        return
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    os.environ.pop("BBM_ACTIVE_LOCAL_MODEL", None)
    try:
        options = {} if enable_vision is None else {"enable_vision": enable_vision}
        ready = llm.stage(ROOT, configure=args.configure_local,
                          local_mode=local_mode or args.local, interactive=interactive,
                          model_key=model_key or args.local_model, **options)
        if ready and llm.runtime.running_healthy(ROOT):
            cfg = llm.store.load(ROOT)
            if cfg and cfg.get("enabled"):
                os.environ["BBM_ACTIVE_LOCAL_MODEL"] = cfg["api_base"]
                return True
    except KeyboardInterrupt:
        warn("本地模型配置被中断，跳过；WebUI 将使用外部 API 设置。")
    except Exception as e:  # noqa: BLE001 - 本地模型任何问题都不应挡住 WebUI
        warn("本地模型不可用（WebUI 继续使用此前外部 API 设置）：%s" % e)


# ---------------------------------------------------------------- 端口与启动


def check_port():
    host = os.environ.get("BBM_WEBUI_HOST", "127.0.0.1")
    raw_port = os.environ.get("BBM_WEBUI_PORT", "8723")
    try:
        port = int(raw_port)
    except ValueError:
        die("BBM_WEBUI_PORT 不是合法整数：%r" % raw_port)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((host, port))
    except OSError:
        s.close()
        die(
            "端口 %d（%s）已被占用或不可绑定。\n"
            "可改用其他端口，例如：\n"
            "  Linux/macOS: BBM_WEBUI_PORT=8724 ./webui/start_webui.sh\n"
            "  Windows:     set BBM_WEBUI_PORT=8724 后再运行\n"
            "查看占用进程：lsof -i :%d   （Windows: netstat -ano | findstr %d）"
            % (port, host, port, port)
        )
    s.close()
    return host, port


def _warn_network_bind(host, port):
    """按统一网络策略输出监听地址安全提示与配置告警（0.0.0.0 必打明确警告）。"""
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from book_maker.network_policy import describe_bind_security, validate_network_config
    except Exception:
        return
    level, msg = describe_bind_security(host, port)
    if level == "warning" and msg:
        warn(msg)
    elif level == "info" and msg:
        info(msg)
    for w in validate_network_config():
        warn("[network] %s" % w)


def launch(vpy, host, port):
    _warn_network_bind(host, port)
    display = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    info("启动 WebUI ... 浏览器访问 http://%s:%d" % (display, port))
    if IS_WINDOWS:
        # Windows 上 os.execv 行为有坑，用子进程并透传退出码
        sys.exit(subprocess.call([vpy, str(SERVER)], cwd=str(ROOT)))
    else:
        # POSIX 用进程替换：Ctrl+C、退出码天然直传
        os.execv(vpy, [vpy, str(SERVER)])


# ---------------------------------------------------------------- 诊断与入口


def run_check(args):
    info("诊断模式（--check）：只报告，不做任何修改。")
    info("平台: %s" % ("Windows" if IS_WINDOWS else sys.platform))
    info("项目根: %s" % ROOT)
    llm = import_local_llm()
    if llm is not None:
        try:
            llm.check(ROOT)
        except Exception as e:  # noqa: BLE001 - 诊断本身不能失败
            warn("本地模型诊断出错：%s" % e)
    if VENV.exists():
        state = "存在且健康，可复用" if venv_health_ok() else "存在但不完整/损坏，启动时将重建"
        info(".venv: %s" % state)
    else:
        info(".venv: 不存在，启动时将创建")
    cands, explicit = build_candidates(args.python)
    if explicit:
        info("（已通过 BBM_PYTHON/--python 指定解释器，仅检查该项）")
    found, rejected = find_python(cands)
    if found:
        info("可用解释器: Python %s -> %s" % (fmt_ver(found["v"]), found["exe"]))
    else:
        info("未找到 3.10-3.12 的解释器。")
        for cand, v in rejected:
            info("  发现 %s，但版本 %s 不在支持区间" % (" ".join(cand), fmt_ver(v)))
    for req in REQS:
        info("依赖清单 %s: %s" % (req, "存在" if req.exists() else "缺失！"))
    bind_host = os.environ.get("BBM_WEBUI_HOST", "127.0.0.1")
    bind_port = os.environ.get("BBM_WEBUI_PORT", "8723")
    info("服务将监听: %s:%s" % (bind_host, bind_port))
    try:
        _warn_network_bind(bind_host, int(bind_port))
    except ValueError:
        pass
    return 0


def parse_args(argv):
    p = argparse.ArgumentParser(
        description="Mollibrary WebUI 一键启动：自动配置 Python 环境并安装依赖"
    )
    p.add_argument("--reinstall", action="store_true", help="忽略缓存标记，强制重新安装依赖")
    p.add_argument("--recreate-venv", action="store_true", help="删除并重建 .venv 虚拟环境")
    p.add_argument("--python", default=None, help="指定用于创建虚拟环境的 Python 解释器")
    p.add_argument("--check", action="store_true", help="只做诊断，不做任何修改")
    p.add_argument("--setup", action="store_true", help="打开完整安装向导，选择 PDF 组件和多个本地模型")
    p.add_argument("--configure-local", "--setup-local", action="store_true",
                   help="重新配置本地翻译模型（交互式选择设备）")
    p.add_argument("--local", default=None, metavar="MODE",
                   help="非交互指定本地模型：auto / cpu / gpu:<序号> / skip")
    p.add_argument("--local-model", default=None, metavar="KEY",
                   help="本地模型：hymt2-1.8b（默认）/ translategemma-4b / hunyuan-mt-7b / index-translate-2b / index-translate-9b")
    p.add_argument("--stop-local", action="store_true",
                   help="停止本启动器此前拉起的本地 llama-server")
    p.add_argument("--extras", default=None, choices=["pdf", "ocr", "skip", "ask", "auto"],
                   help="可选 PDF/OCR 依赖：pdf / ocr / skip / ask（重新询问）；默认首次交互询问")
    args = p.parse_args(argv)
    if args.setup and (args.configure_local or args.local or args.local_model or args.extras):
        p.error("--setup 请单独使用，由向导选择 PDF 组件和本地模型")
    return args


def main(argv=None):
    args = parse_args(argv)
    setup_stdio()
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if args.setup and not interactive:
        die("--setup 需要交互终端。")
    info("Mollibrary WebUI 启动器（bootstrap）")
    if args.check:
        return run_check(args)
    if args.stop_local:
        llm = import_local_llm()
        if llm is None:
            return 1
        try:
            result = llm.runtime.stop_managed(ROOT)
        except Exception as e:  # noqa: BLE001
            die("停止本地模型服务失败：%s" % e)
        if result == "stopped":
            info("已停止本地 llama-server。")
            return 0
        if result == "foreign":
            warn("PID 已被其他程序复用，未触碰；进程记录已清除。")
            return 0
        if result == "stale":
            info("记录的进程已退出，清理了过期记录。")
            return 0
        if result == "external":
            info("该服务不是本启动器拉起的（外部共享实例），未触碰。")
            return 0
        if result == "unverified":
            warn("无法核实进程身份（读取命令行/创建时间失败），按纪律不触碰。")
            return 0
        info("没有本地 llama-server 在运行。")
        return 0
    if args.recreate_venv:
        if VENV.exists():
            info("--recreate-venv：重建虚拟环境")
            remove_venv()
        vpy = create_with_detected(args)
    elif venv_health_ok():
        vpy = venv_python()
        info("复用现有虚拟环境 .venv")
    else:
        if VENV.exists():
            info(".venv 不完整或损坏，将重建")
            remove_venv()
        vpy = create_with_detected(args)
    install_deps(vpy, args.reinstall)
    host, port = check_port()
    plan = None
    if SETUP_FILE.is_file():
        try:
            plan = json.loads(SETUP_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            warn("无法读取安装记录，可用 --setup 重新配置。")
    explicit = args.configure_local or args.local or args.local_model or args.extras
    first_setup = plan is None and _read_extras() is None
    pending_setup = isinstance(plan, dict) and not plan.get("complete")
    use_wizard = args.setup or (interactive and not explicit and (first_setup or pending_setup))
    if use_wizard:
        llm = import_local_llm()
        if llm is None or not run_first_setup(vpy, args, llm, plan):
            return 1
    else:
        run_extras_stage(vpy, args)
        run_local_stage(args, interactive=interactive and (plan is None or args.configure_local))
    launch(vpy, host, port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
