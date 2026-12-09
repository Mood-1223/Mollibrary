"""本地模型状态存储。

两个文件，职责严格分离：
  webui/local_model.json —— 配置契约（设备 / API 地址 / 模型名），给 WebUI 读。
      只在短试译通过后才写入；失败时绝不触碰，更不写 server.py 的 config.json。
  <缓存目录>/pid.json    —— llama-server 进程身份（PID 管理），与契约无关。
"""

import json
import os
import time
from pathlib import Path

SCHEMA = "mollibrary-local-model-v1"


def cache_dir(root):
    """下载缓存根目录。--check 等只读路径下不得调用其 mkdir。"""
    env = os.environ.get("BBM_LLM_CACHE")
    if env:
        return Path(env)
    return Path(root) / "webui" / ".llm-cache"


def config_path(root):
    return Path(root) / "webui" / "local_model.json"


def load(root):
    """读取契约；不存在或 schema 不符返回 None（损坏时也返回 None 并容忍）。"""
    p = config_path(root)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return None
    return data


def save(root, cfg):
    p = config_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def pid_path(root):
    return cache_dir(root) / "pid.json"


def load_pid(root):
    try:
        return json.loads(pid_path(root).read_text(encoding="utf-8"))
    except Exception:
        return None


def save_pid(root, rec):
    p = pid_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def clear_pid(root):
    try:
        pid_path(root).unlink()
    except FileNotFoundError:
        pass


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def build_contract(mode, device_label, host, port, ngl, ctx, parallel,
                   kind, llama_tag, server_path, model_path,
                   gpu_name=None, offloaded=None, model_key=None):
    """短试译通过后调用；产出 WebUI 消费的完整契约。"""
    return {
        "schema": SCHEMA,
        "enabled": True,
        "mode": mode,                       # "auto" | "gpu:<n>" | "cpu"
        "device_label": device_label,       # 人类可读设备描述
        "api_base": "http://%s:%d/v1" % (host, port),   # OpenAI 兼容地址
        "model": manifest_alias(),          # OpenAI 客户端用的模型名
        "model_key": model_key or _model_key(),   # 目录中的模型键（hymt2-1.8b / translategemma-4b / hunyuan-mt-7b）
        "api_key": "local",                 # 本地服务不校验，占位即可
        "runtime": {
            "kind": kind,                   # vulkan / cpu / metal
            "llama_tag": llama_tag,
            "server_path": str(server_path),
            "model_path": str(model_path),
            "model_sha256": model_sha(),
        },
        "server": {
            "host": host,
            "port": port,
            "ctx": ctx,
            "parallel": parallel,
            "ngl": ngl,                     # cpu 模式下为 0
        },
        "verified": {
            "gpu_name": gpu_name or ("CPU" if mode == "cpu" else device_label),
            "offloaded": offloaded,         # 如 "16/28"；cpu 模式为 None
            "test_ok": True,
            "at": now_str(),
        },
    }


def _model_key():
    from . import manifest
    return manifest.MODEL_KEY


def manifest_alias():
    from . import manifest
    return manifest.MODEL_ALIAS


def model_sha():
    from . import manifest
    return manifest.MODEL_SHA256
