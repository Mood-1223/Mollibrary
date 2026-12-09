"""下载、校验与安全解压。

仅用标准库（bootstrap 阶段还没有 venv）。要点：
  - 全部文件下载后强制 sha256 校验，校验不过就删除重下，绝不落盘使用；
  - 支持 .part 断点续传（Range），镜像列表逐个回退；
  - 压缩包解压到独立的新目录并做路径越界检查（zip-slip / tar 路径穿越）；
  - 解压后定位 llama-server（官方归档内层级偶有调整，按最深一致性搜索）。
"""

from contextlib import contextmanager
import hashlib
import os
import shutil
import stat
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import devices
from . import manifest
from .store import cache_dir

CHUNK = 1 << 20
UA = "mollibrary-bootstrap/1.0"


class FetchError(Exception):
    pass


def _is_tty():
    try:
        return sys.stdout.isatty()
    except Exception:
        return False


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _progress(label, done, total, force=False):
    now = time.time()
    if not force and now - _progress.last < 2.0:
        return
    _progress.last = now
    if total:
        msg = "%s %.1f/%.1f MB (%d%%)" % (label, done / 1e6, total / 1e6, done * 100 // total)
    else:
        msg = "%s %.1f MB" % (label, done / 1e6)
    if _is_tty():
        sys.stdout.write("\r[local-llm] " + msg + "   ")
        sys.stdout.flush()
    else:
        print("[local-llm] " + msg, flush=True)


_progress.last = 0.0
_progress_tls = threading.local()


@contextmanager
def progress_listener(callback):
    """在当前线程内注册阶段/下载进度回调（供 WebUI 轮询，不改变既有函数签名）。"""
    prev = getattr(_progress_tls, "cb", None)
    _progress_tls.cb = callback
    try:
        yield
    finally:
        _progress_tls.cb = prev


def emit_progress(stage, label="", done=0, total=0, speed_bps=0):
    cb = getattr(_progress_tls, "cb", None)
    if cb is None:
        return
    pct = round(done * 100.0 / total, 1) if total and total > 0 else None
    if pct is not None:
        pct = max(0.0, min(100.0, pct))
    try:
        cb({
            "stage": stage,
            "label": label,
            "done": int(done or 0),
            "total": int(total or 0),
            "pct": pct,
            "speed_bps": int(speed_bps or 0),
        })
    except Exception:
        pass


# 内置 GitHub 下载加速镜像（国内直连 github.com 常被重置连接）。
# 安全性：所有文件下载后强制 sha256 校验，镜像无法篡改内容。
# BBM_GH_MIRRORS（逗号分隔）可覆盖；设为 "none" 禁用内置镜像。
DEFAULT_GH_MIRRORS = (
    "https://ghfast.top",
    "https://gh-proxy.com",
    "https://ghproxy.net",
)
RETRIES_PER_URL = 2


def _gh_mirrors():
    raw = os.environ.get("BBM_GH_MIRRORS")
    if raw is None:
        return list(DEFAULT_GH_MIRRORS)
    if raw.strip().lower() in ("", "none"):
        return []
    return [m.strip() for m in raw.split(",") if m.strip()]


def _urls_for(base_urls):
    """镜像环境变量注入：BBM_HF_MIRROR 前置到 HF 链接，BBM_GH_PROXY 前置到 GitHub 链接。"""
    urls = list(base_urls)
    hf_mirror = os.environ.get("BBM_HF_MIRROR")
    gh_proxy = os.environ.get("BBM_GH_PROXY")
    extra = []
    if gh_proxy:
        for u in urls:
            if u.startswith("https://github.com/"):
                extra.append(gh_proxy.rstrip("/") + "/" + u)
    if hf_mirror:
        for u in urls:
            if "huggingface.co/" in u:
                extra.append(hf_mirror.rstrip("/") + u.split("huggingface.co", 1)[1])
    tail = []
    for u in urls:
        if u.startswith("https://github.com/"):
            for m in _gh_mirrors():
                tail.append(m.rstrip("/") + "/" + u)
    result = []
    for u in extra + urls + tail:
        if u not in result:
            result.append(u)
    return result


def _opener_for(url):
    """按统一网络策略构建 urllib opener：云端/HF 保留代理，回环与 Tailscale 镜像直连。"""
    try:
        from book_maker.network_policy import build_urllib_opener
    except ImportError:
        project_root = str(Path(__file__).resolve().parents[2])
        if project_root not in sys.path:
            sys.path.insert(0, project_root)
        try:
            from book_maker.network_policy import build_urllib_opener
        except ImportError:
            return urllib.request.build_opener()
    opener, warnings = build_urllib_opener(target=url)
    for w in warnings:
        print("[local-llm] [proxy] %s" % w, flush=True)
    return opener


def _download_once(url, part, expect_sha, expect_size, label):
    have = part.stat().st_size if part.exists() else 0
    if expect_size and have > expect_size:
        have = 0
    opener = _opener_for(url)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    if have:
        req.add_header("Range", "bytes=%d-" % have)
    resp = opener.open(req, timeout=60)
    try:
        status = getattr(resp, "status", None) or 200
        if have and status != 206:
            # 服务端不支持断点续传，从头下载
            have = 0
            resp.close()
            resp = opener.open(
                urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60)
        total = expect_size or None
        if not total:
            cl = resp.headers.get("Content-Length")
            total = (int(cl) + have) if cl else None
        hasher = hashlib.sha256()
        mode = "ab" if have else "wb"
        done = have
        started_t = time.time()
        last_emit = 0.0
        emit_progress("download", label, done=done, total=total or 0, speed_bps=0)
        with open(part, mode) as f:
            if have:
                f.seek(0)
                while True:
                    b = f.read(CHUNK)
                    if not b:
                        break
                    hasher.update(b)
                f.seek(0, os.SEEK_END)
            while True:
                b = resp.read(CHUNK)
                if not b:
                    break
                f.write(b)
                hasher.update(b)
                done += len(b)
                _progress(label, done, total)
                now = time.time()
                if now - last_emit >= 0.4:
                    elapsed = max(0.001, now - started_t)
                    emit_progress(
                        "download", label, done=done, total=total or 0,
                        speed_bps=int((done - have) / elapsed),
                    )
                    last_emit = now
    finally:
        resp.close()
    elapsed = max(0.001, time.time() - started_t)
    emit_progress(
        "download", label, done=done, total=total or done,
        speed_bps=int((done - have) / elapsed),
    )
    _progress(label, done, total, force=True)
    if _is_tty():
        sys.stdout.write("\n")
        sys.stdout.flush()
    if expect_size and done != expect_size:
        raise FetchError("大小不符：期望 %d 字节，实际 %d" % (expect_size, done))
    got = hasher.hexdigest()
    if expect_sha and got != expect_sha:
        raise FetchError(
            "sha256 校验失败（期望 %s，实际 %s）——文件可能被代理/镜像篡改，已丢弃" % (expect_sha, got))
    return got


def ensure_file(urls, dest, expect_sha, expect_size, label):
    """确保 dest 存在且通过校验；否则按镜像顺序下载。返回 dest 路径。"""
    dest = Path(dest)
    if dest.exists() and (not expect_size or dest.stat().st_size == expect_size):
        emit_progress("verifying_cache", label, done=0, total=0, speed_bps=0)
        if not expect_sha or sha256_file(dest) == expect_sha:
            print("[local-llm] 已缓存 %s：%s" % (label, dest), flush=True)
            size = dest.stat().st_size
            emit_progress("cached", label, done=size, total=size, speed_bps=0)
            return dest
        print("[local-llm] 缓存文件校验不符，重新下载 %s" % label, flush=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    errors = []
    for url in _urls_for(urls):
        for attempt in range(1, RETRIES_PER_URL + 1):
            try:
                print("[local-llm] 下载 %s（第 %d 次）\n           <- %s"
                      % (label, attempt, url), flush=True)
                _download_once(url, part, expect_sha, expect_size, label)
                os.replace(part, dest)
                return dest
            except FetchError as e:
                # 校验失败：丢掉这份数据，换下一个源
                try:
                    part.unlink()
                except FileNotFoundError:
                    pass
                errors.append("%s -> %s" % (url, e))
                break
            except urllib.error.HTTPError as e:
                errors.append("%s -> %s" % (url, e))
                break
            except (urllib.error.URLError, OSError) as e:
                # 连接被重置/超时：保留 .part 以便续传，稍后重试再换源
                errors.append("%s -> %s" % (url, e))
                if attempt < RETRIES_PER_URL:
                    time.sleep(2)
    raise FetchError(
        "下载 %s 失败，已尝试 %d 个源：\n  %s\n提示：可用 BBM_HF_MIRROR / BBM_GH_PROXY 指定镜像，"
        "或手动下载该文件放入缓存 downloads 目录；也可选 [3] 仅CPU / [s] 暂不"
        % (label, len(errors), "\n  ".join(errors)))


def _safe_target(dest, name):
    p = (dest / name)
    try:
        p = p.resolve()
    except OSError:
        raise FetchError("压缩包内路径无法解析：%s" % name)
    root = str(dest.resolve()) + os.sep
    if not (str(p) + os.sep).startswith(root) and str(p) != str(dest.resolve()):
        raise FetchError("压缩包内路径越界，已拒绝解压：%s" % name)
    return p


def extract_archive(archive, extract_root):
    """把归档解压到 extract_root 下一个全新目录（独立目录，避免与已有内容混合）。"""
    archive = Path(archive)
    stem = archive.name
    for suf in (".tar.gz", ".zip"):
        if stem.endswith(suf):
            stem = stem[: -len(suf)]
            break
    dest = Path(extract_root) / "extract" / stem
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.mkdir()
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                name = info.filename
                if name.endswith("/"):
                    continue
                _safe_target(dest, name)
                z.extract(info, dest)
    else:
        with tarfile.open(archive, "r:gz") as t:
            data_filter = getattr(tarfile, "data_filter", None)
            for m in t.getmembers():
                _safe_target(dest, m.name)
            if data_filter is not None:
                t.extractall(dest, filter="data")
            else:
                for m in t.getmembers():
                    if m.isdev():
                        continue
                    t.extract(m, dest)
    return dest


def _locate_server(extracted, os_name):
    name = manifest.SERVER_NAME + (".exe" if os_name == "windows" else "")
    hits = sorted(p for p in extracted.rglob(name) if p.is_file())
    if not hits:
        raise FetchError(
            "归档内未找到 %s（官方打包路径可能变化，请更新 local_llm/manifest.py）" % name)
    best = min(hits, key=lambda p: len(p.parts))
    return best


def _move_into(src_dir, target):
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_dir), str(target))


def find_cached_server(root, os_name=None, arch=None, kind="vulkan"):
    """只读查找已解压缓存的 llama-server，不下载、不建目录。"""
    os_name = os_name or devices.detect_os()
    arch = arch or devices.detect_arch()
    cache = cache_dir(root)
    runtime_dir = cache / "runtime" / ("%s-%s-%s" % (manifest.LLAMA_TAG, kind, arch))
    if not runtime_dir.exists():
        return None
    server_name = manifest.SERVER_NAME + (".exe" if os_name == "windows" else "")
    for p in runtime_dir.rglob(server_name):
        if p.is_file():
            return p
    return None


def ensure_llama_runtime(root, os_name=None, arch=None, kind="vulkan"):
    """确保官方构建已下载/解压/校验，返回 llama-server 可执行文件路径。"""
    os_name = os_name or devices.detect_os()
    arch = arch or devices.detect_arch()
    asset = devices.runtime_asset(os_name, arch, kind)
    sha = manifest.LLAMA_SHA256.get(asset)
    if not sha:
        raise FetchError("清单缺少 %s 的 sha256，拒绝下载未知来源文件" % asset)
    url = manifest.LLAMA_RELEASE_URL % (manifest.LLAMA_TAG, asset)
    cache = cache_dir(root)
    archive = ensure_file([url], cache / "downloads" / asset, sha, None, "llama.cpp " + manifest.LLAMA_TAG)
    runtime_dir = cache / "runtime" / ("%s-%s-%s" % (manifest.LLAMA_TAG, kind, arch))
    server_name = manifest.SERVER_NAME + (".exe" if os_name == "windows" else "")
    existing = runtime_dir.rglob(server_name) if runtime_dir.exists() else []
    for p in existing:
        if p.is_file():
            return p
    extracted = extract_archive(archive, cache)
    server = _locate_server(extracted, os_name)
    top = extracted
    entries = list(extracted.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        top = entries[0]
    _move_into(top, runtime_dir)
    shutil.rmtree(extracted, ignore_errors=True)
    server = runtime_dir.rglob(server_name)
    server = next(p for p in server if p.is_file())
    if os_name != "windows":
        try:
            server.chmod(server.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass
    return server


def ensure_model(root):
    cache = cache_dir(root)
    return ensure_file(
        manifest.MODEL_URLS, cache / "models" / manifest.MODEL_FILE,
        manifest.MODEL_SHA256, manifest.MODEL_BYTES, "模型 " + manifest.MODEL_FILE)


def ensure_mmproj(root):
    entry = manifest.MODEL_CATALOG[manifest.MODEL_KEY]
    projector = entry.get("mmproj")
    if not projector:
        raise FetchError("所选模型没有视觉投影器")
    name = projector["file"]
    urls = manifest.model_urls(entry, name)
    return ensure_file(urls, cache_dir(root) / "models" / name,
                       projector["sha256"], projector["bytes"], "视觉投影器 " + name)
