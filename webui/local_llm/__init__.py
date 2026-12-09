"""本地翻译模型启动器（llama.cpp + 腾讯 Hy-MT2-1.8B）。

bootstrap.py 在依赖装好、WebUI 起来之前调用 stage()：
  - 首次运行（交互终端）：询问 本地GPU / 手动选GPU / 仅CPU / 暂不；
  - 非交互环境：绝不阻塞，跳过（可 --local auto|cpu 显式指定）；
  - 已有配置（local_model.json）：复用设备/API 地址/模型名，按需拉起服务；
  - 任何失败：明确报错并让 WebUI 继续用此前外部 API 设置，绝不静默回退 CPU，
    也绝不写 server.py 的 config.json。

对外契约见 store.build_contract / webui/README.md「本地翻译模型」一节。
仅用标准库。
"""

import os
import sys
from pathlib import Path

from . import devices
from . import fetch
from . import manifest
from . import runtime
from . import store
from .fetch import FetchError, progress_listener
from .runtime import ServerError


class StageError(Exception):
    """可继续启动 WebUI 的本地模型错误（bootstrap 捕获后 warn）。"""


def info(msg):
    print("[local-llm] " + msg, flush=True)


def warn(msg):
    print("[local-llm][WARN] " + msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- 交互


def _ask(prompt, valid):
    try:
        raw = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(flush=True)
        return "skip"
    return raw if raw in valid else None


def wizard(root):
    """交互式选择设备模式；返回归一化 mode 或 'skip'。"""
    print("-" * 62, flush=True)
    info("本地翻译模型：llama.cpp %s + 可选模型（Hy-MT2 / TranslateGemma / Hunyuan-MT / Index-Translate，首次下载后走缓存）"
         % manifest.LLAMA_TAG)
    info("本地服务仅监听 127.0.0.1，与外部 API 设置互不影响。")
    while True:
        raw = _ask(
            "请选择：[1] 自动检测GPU（推荐） [2] 手动选GPU [3] 仅CPU [s] 暂不（用外部 API）: ",
            {"1", "2", "3", "s"})
        if raw is None:
            info("输入无效，请重选。")
            continue
        if raw == "s":
            return "skip"
        if raw == "3":
            return "cpu"
        if raw == "1":
            return "auto"
        info("手动选GPU需要先下载 llama.cpp（约 39 MB）以枚举显卡……")
        try:
            server = fetch.ensure_llama_runtime(root, kind="vulkan")
            gpus = devices.enumerate_runtime_gpus(server)
        except Exception as e:  # noqa: BLE001 - 下载/枚举失败回到菜单，不让向导崩溃
            warn("无法枚举显卡：%s" % e)
            info("请检查网络后重试，或选 [1] 自动 / [3] 仅CPU / [s] 暂不。")
            continue
        if not gpus:
            warn("未检测到可用的 Vulkan 显卡。")
            continue
        for g in gpus:
            info("  [%d] %s（%s）" % (g["index"], g["name"], g["via"]))
        sel = _ask("请输入 GPU 序号（回车取消）: ", {str(g["index"]) for g in gpus})
        if sel is None:
            info("未选择，返回主菜单。")
            continue
        return "gpu:%d" % int(sel)


def choose_model():
    """交互选择本地模型；返回目录键。回车 = 默认。"""
    keys = list(manifest.MODEL_CATALOG)
    info("可选本地模型（均为 Q4_K_M，下载后校验 sha256，可随时用 --configure-local 更换）：")
    for i, k in enumerate(keys, 1):
        info("  [%d] %s" % (i, manifest.MODEL_CATALOG[k]["label"]))
    while True:
        raw = _ask("请选择模型 [1-%d]（回车=1）: " % len(keys),
                   {str(i) for i in range(1, len(keys) + 1)} | {""})
        if raw is None:
            info("输入无效，请重选。")
            continue
        if raw == "skip":
            return manifest.DEFAULT_MODEL_KEY
        return keys[int(raw) - 1] if raw else keys[0]


# ---------------------------------------------------------------- 复用


def _preferred_port(cfg):
    """端口偏好优先级：BBM_LLM_PORT > local_model.json server.port > 默认端口。"""
    env = os.environ.get("BBM_LLM_PORT")
    if env and env.strip().isdigit():
        return int(env)
    return (cfg.get("server", {}) or {}).get("port") or manifest.DEFAULT_PORT


def reuse(root, cfg):
    srv = cfg.get("runtime", {}).get("kind", "vulkan")
    port = _preferred_port(cfg)
    info("复用本地模型配置：%s / %s" % (cfg.get("device_label", "?"), cfg.get("api_base", "?")))
    server_path = fetch.ensure_llama_runtime(root, kind=srv)
    model_path = fetch.ensure_model(root)
    api_base = "http://%s:%d/v1" % (manifest.DEFAULT_HOST, port)
    vision = cfg.get("vision_enabled", False)
    mmproj = fetch.ensure_mmproj(root) if vision else None
    recorded = (store.load_pid(root) or {}).get("cmdline") or []
    same_vision = str(mmproj) in recorded if vision else "--mmproj" not in recorded
    # 1. 检查托管服务状态：健康且模型别名匹配直接复用
    if same_vision and runtime.running_healthy(root) == api_base and runtime.alias_matches(api_base):
        info("本地服务已在运行，直接复用：%s" % api_base)
        return
    # 2. 端口已被占用时先探测是否为外部/用户手动启动的兼容共享 llama-server：
    #    若是则直接连接复用，绝不杀该进程，也不在 pid.json 中冒领所有权。
    if not vision and not runtime.port_is_free(manifest.DEFAULT_HOST, port):
        if runtime.health_ok(api_base, timeout=3) and runtime.alias_matches(api_base):
            info("检测到外部/共享 llama-server 已在运行，直接连接复用（不由 Mollibrary 管理启停）：%s"
                 % api_base)
            return
    runtime.stop_managed(root)  # 只清掉登记过的、属于我们的残留进程
    port = runtime.pick_port(manifest.DEFAULT_HOST, port)
    api_base = "http://%s:%d/v1" % (manifest.DEFAULT_HOST, port)
    mode = cfg.get("mode", "auto")
    ctx = (cfg.get("server", {}) or {}).get("ctx") or manifest.DEFAULT_CTX
    gpu_name = None
    device_index = None
    gpu = None
    if srv == "vulkan":
        gpu = select_vulkan_device(server_path, mode)
        device_index, gpu_name = gpu["index"], gpu["name"]
        previous = (cfg.get("verified") or {}).get("gpu_name")
        if mode.startswith("gpu:") and previous and previous != gpu_name:
            raise StageError("保存的显卡已变化，请用 --setup-local 重新选择。")
    ngl = _ngl_for(cfg, kind=srv, vision=vision, gpu=gpu)
    try:
        _start_and_verify(root, mode=mode, kind=srv,
                          server_path=server_path, model_path=model_path,
                          port=port, ngl=ngl, ctx=ctx, gpu_name=gpu_name, device_index=device_index,
                          mmproj_path=mmproj)
    except (StageError, ServerError, FetchError):
        raise
    except Exception as e:  # noqa: BLE001 - 本地模型任何意外都不应阻断 WebUI
        raise StageError("本地服务重启失败：%s" % e)


def _ngl_for(cfg, *, kind="vulkan", vision=False, gpu=None):
    if kind == "cpu":
        return 0
    env = os.environ.get("BBM_LLM_NGL")
    if env and env.strip().isdigit():
        return int(env)
    if vision and kind == "vulkan":
        entry = manifest.MODEL_CATALOG[manifest.MODEL_KEY]
        budget = entry.get("vision_full_gpu_mib")
        free = (gpu or {}).get("free_vram_mib", 0)
        if budget and free >= budget:
            info("Vulkan 可用显存 %d MiB，视觉模型使用全量 GPU 卸载" % free)
            return 99
        return manifest.MODEL_NGL
    return (cfg.get("server", {}) or {}).get("ngl", manifest.MODEL_NGL)


# ---------------------------------------------------------------- 首次配置


def select_vulkan_device(server_path, mode):
    gpus = devices.enumerate_runtime_gpus(server_path)
    if mode == "auto" and gpus:
        return gpus[0]
    if mode.startswith("gpu:"):
        index = int(mode.split(":")[1])
        for gpu in gpus:
            if gpu["index"] == index:
                return gpu
    raise StageError("找不到可用的所选 Vulkan 显卡，请检查驱动或用 --setup-local 重新选择。")


def setup(root, mode, old_cfg=None, *, enable_vision=False):
    os_name = devices.detect_os()
    arch = devices.detect_arch()
    kind = devices.build_kind_for(mode, os_name)
    server_path = fetch.ensure_llama_runtime(root, os_name=os_name, arch=arch, kind=kind)
    gpu_name = None
    device_index = None
    gpu = None
    if mode != "cpu" and kind == "cpu":
        raise StageError("此平台的 GPU 构建不可用，请显式选择 CPU 或连接已有接口。")
    if kind == "vulkan":
        gpu = select_vulkan_device(server_path, mode)
        device_index, gpu_name = gpu["index"], gpu["name"]
        info("使用 Vulkan GPU %d：%s" % (device_index, gpu_name))
    model_path = fetch.ensure_model(root)
    mmproj = fetch.ensure_mmproj(root) if enable_vision else None
    info("模型：%s" % model_path)
    preferred = None
    if old_cfg:
        preferred = (old_cfg.get("server", {}) or {}).get("port")
    env_port = os.environ.get("BBM_LLM_PORT")
    if env_port and env_port.strip().isdigit():
        preferred = int(env_port)
    runtime.stop_managed(root)
    port = runtime.pick_port(manifest.DEFAULT_HOST, preferred or manifest.DEFAULT_PORT)
    same_model = (old_cfg or {}).get("model_key", manifest.DEFAULT_MODEL_KEY) == manifest.MODEL_KEY
    ngl = _ngl_for((old_cfg or {}) if same_model and not (old_cfg or {}).get("vision_enabled") else {},
                   kind=kind, vision=enable_vision, gpu=gpu)
    ctx = manifest.DEFAULT_CTX
    try:
        _start_and_verify(root, mode=mode, kind=kind,
                          server_path=server_path, model_path=model_path,
                          port=port, ngl=ngl, ctx=ctx, gpu_name=gpu_name, device_index=device_index,
                          mmproj_path=mmproj)
    except (StageError, ServerError, FetchError):
        raise
    except Exception as e:  # noqa: BLE001
        raise StageError("本地模型启动失败：%s" % e)


def _is_port_bind_conflict(root):
    tail = runtime.log_tail(root, 20).lower()
    return any(k in tail for k in (
        "address already in use", "failed to bind", "could not bind",
        "port already in use", "bind failed", "only one usage of each socket address",
    ))


def _start_and_verify(root, mode, kind, server_path, model_path,
                      port, ngl, ctx, gpu_name, device_index=None, mmproj_path=None):
    """拉起 llama-server 并按顺序验证：HTTP 健康 → 模型可用 →（GPU）卸载/试译。
    - 端口 TOCTOU 竞态导致的绑定冲突最多自动换端口重试 MAX_START_ATTEMPTS 次（绝不无限重启）；
    - 任何异常（含 KeyboardInterrupt）均先清理我们自己拉起的进程再上抛，绝不留孤儿。"""
    device = None
    if kind == "vulkan" and device_index is not None:
        device = "Vulkan%d" % device_index

    options = {}
    if mmproj_path:
        ctx = max(ctx, manifest.MODEL_CATALOG[manifest.MODEL_KEY]["vision_ctx"])
        options["mmproj_path"] = mmproj_path
    cur_port = int(port)
    max_attempts = max(1, int(getattr(runtime, "MAX_START_ATTEMPTS", 3)))
    api_base = "http://%s:%d/v1" % (manifest.DEFAULT_HOST, cur_port)

    for attempt in range(1, max_attempts + 1):
        api_base = "http://%s:%d/v1" % (manifest.DEFAULT_HOST, cur_port)
        fetch.emit_progress("starting", "llama-server (%s)" % manifest.MODEL_KEY)
        proc = runtime.start(root, server_path, model_path, manifest.DEFAULT_HOST, cur_port,
                             ctx=ctx, parallel=manifest.DEFAULT_PARALLEL, kind=kind,
                             ngl=ngl, device=device, **options)
        info("llama-server 启动中（127.0.0.1:%d，首次需加载模型，稍候）..." % cur_port)
        try:
            # 进程早退立即失败（带日志尾），不盲等 180s；健康检查为真实 HTTP 直连
            runtime.wait_health(api_base, manifest.HEALTH_TIMEOUT_S, root, proc=proc)
            # 模型可用性校验（/v1/models 含固定别名），有限次数指数退避
            runtime.verify_server_ready(
                api_base, expected_model=manifest.MODEL_ALIAS,
                max_attempts=5, base_delay=0.5, max_delay=8.0,
                total_timeout=60.0, proc=proc, root=root)
            break
        except ServerError:
            runtime.stop_managed(root)
            if attempt < max_attempts and _is_port_bind_conflict(root):
                cur_port = runtime.pick_port(manifest.DEFAULT_HOST, None)
                warn("端口绑定冲突，换端口 %d 重试启动（%d/%d）..."
                     % (cur_port, attempt + 1, max_attempts))
                continue
            raise
        except BaseException:
            runtime.stop_managed(root)
            raise

    try:
        fetch.emit_progress("verifying", "llama-server (%s)" % manifest.MODEL_KEY)
        if kind != "cpu":
            real_gpu, offloaded = runtime.verify_offload(root, mode, kind, gpu_name)
            text = runtime.test_translate(api_base)
            info("卸载验证通过：%s 层在 GPU%s" % (offloaded, ("（%s）" % real_gpu) if real_gpu else ""))
            info("短试译通过：%s" % text[:60])
        else:
            text = runtime.test_translate(api_base)
            real_gpu, offloaded = None, None
            info("CPU 模式：不涉及 GPU 卸载。短试译通过：%s" % text[:60])
        if mmproj_path:
            runtime.test_translate(api_base, vision=True)
            info("视觉试译通过")
    except BaseException:
        runtime.stop_managed(root)
        raise

    device_label = real_gpu or gpu_name or devices.mode_label(mode)
    contract = store.build_contract(
        mode=mode, device_label=device_label, host=manifest.DEFAULT_HOST,
        port=cur_port, ngl=ngl, ctx=ctx, parallel=manifest.DEFAULT_PARALLEL,
        kind=kind, llama_tag=manifest.LLAMA_TAG,
        server_path=server_path, model_path=model_path,
        gpu_name=real_gpu, offloaded=offloaded)
    if mmproj_path:
        contract["vision_enabled"] = True
        contract["runtime"]["mmproj_path"] = str(mmproj_path)
    store.save(root, contract)
    info("已保存配置 webui/local_model.json；WebUI 可用：%s（model=%s）"
         % (api_base, manifest.MODEL_ALIAS))


# ---------------------------------------------------------------- 对外入口


def stage(root, configure=False, local_mode=None, interactive=False, model_key=None, enable_vision=None):
    root = Path(root).resolve()
    mode = None
    if local_mode:
        try:
            mode = devices.normalize_mode(local_mode)
        except ValueError as e:
            raise StageError(str(e))
    cfg = store.load(root)
    try:
        if model_key:
            manifest.select_model(model_key)
        elif cfg and cfg.get("model_key"):
            manifest.select_model(cfg["model_key"])
        else:
            manifest.select_model(manifest.DEFAULT_MODEL_KEY)
    except ValueError as e:
        raise StageError(str(e))
    if mode == "skip":
        if cfg and cfg.get("enabled"):
            info("本次按 --local skip 跳过本地模型；WebUI 使用外部 API 设置。")
        else:
            info("本地模型未启用。")
        return
    if enable_vision and mode is None:
        saved = cfg or {}
        saved_mode = saved.get("mode") or "auto"
        same_vision = (saved.get("enabled") and saved.get("vision_enabled")
                       and saved.get("model_key") == manifest.MODEL_KEY and saved_mode != "cpu")
        if configure or not same_vision:
            mode = saved_mode if saved_mode.startswith("gpu:") else "auto"
    if (model_key and mode is None and cfg and cfg.get("enabled") and not configure
            and cfg.get("model_key", manifest.DEFAULT_MODEL_KEY) != manifest.MODEL_KEY):
        mode = cfg.get("mode", "auto")  # 换模型：沿用原设备，按新模型重新配置
        info("切换本地模型 -> %s（沿用设备 %s）" % (manifest.MODEL_KEY, mode))
    if mode is None and cfg and not configure and cfg.get("enabled"):
        reuse(root, cfg)
        return True
    if mode is None:
        if not interactive:
            if configure:
                warn("非交互环境无法重新配置本地模型，已跳过"
                     "（可用 --local auto|cpu|gpu:N 非交互指定）。")
            else:
                info("首次运行且非交互环境：跳过本地模型配置，WebUI 使用外部 API 设置。")
            return
        mode = wizard(root)
        if mode == "skip":
            info("已跳过本地模型；之后可用 --configure-local 重新配置。")
            return
        if not model_key:
            manifest.select_model(choose_model())
    if enable_vision is None:
        enable_vision = ((cfg or {}).get("model_key") == manifest.MODEL_KEY
                         and bool((cfg or {}).get("vision_enabled")))
    if enable_vision:
        setup(root, mode, old_cfg=cfg, enable_vision=True)
    else:
        setup(root, mode, old_cfg=cfg)
    return True


def check(root):
    """--check 的本地模型部分：只读，不建目录、不下载、不写任何文件。"""
    root = Path(root)
    info("--- 本地模型（local_llm）---")
    info("固定版本：llama.cpp %s / %s" % (manifest.LLAMA_TAG, manifest.MODEL_FILE))
    cfg = store.load(root)
    if not cfg:
        info("配置契约 webui/local_model.json：不存在（尚未配置本地模型）")
    else:
        info("配置契约：已存在 enabled=%s mode=%s" % (cfg.get("enabled"), cfg.get("mode")))
        info("  api_base=%s model=%s device=%s"
             % (cfg.get("api_base"), cfg.get("model"), cfg.get("device_label")))
        v = cfg.get("verified", {}) or {}
        info("  验证记录：offloaded=%s at=%s" % (v.get("offloaded"), v.get("at")))
    cache = store.cache_dir(root)
    info("缓存目录：%s%s" % (cache, "" if cache.exists() else "（不存在，首次配置时创建）"))
    if cache.exists():
        for sub, label in (("runtime", "运行时"), ("models", "模型"), ("downloads", "下载缓存")):
            d = cache / sub
            if d.exists():
                files = [p for p in d.rglob("*") if p.is_file()]
                size = sum(p.stat().st_size for p in files)
                info("  %s：%d 个文件，共 %.1f MB" % (label, len(files), size / 1e6))
    rec = store.load_pid(root)
    if rec:
        ours, why = runtime._is_ours(rec)
        info("进程记录：%s（%s）" % (why, rec.get("api_base")))
        if ours:
            api_base = rec.get("api_base")
            info("  健康状态：%s" % ("正常" if runtime.health_ok(api_base) else "无响应"))
    else:
        info("进程记录：无（本地服务未由启动器拉起）")
    gpus = devices.enumerate_gpus()
    if gpus:
        for g in gpus:
            info("检测到 GPU：[%d] %s（%s）" % (g["index"], g["name"], g["via"]))
    else:
        info("未检测到 GPU（本地模型将只能显式选择 CPU）。")
    port_env = os.environ.get("BBM_LLM_PORT")
    preferred = int(port_env) if port_env and port_env.strip().isdigit() else (
        (cfg.get("server", {}) or {}).get("port") if cfg else None)
    preferred = preferred or manifest.DEFAULT_PORT
    s_port_free = runtime.pick_port(manifest.DEFAULT_HOST, preferred) == preferred
    info("本地服务端口偏好 %d：%s" % (preferred, "空闲" if s_port_free else "被占用（将自动换新端口）"))
    info("重新配置：--configure-local（交互）；--local auto|cpu|gpu:N|skip（非交互）")
