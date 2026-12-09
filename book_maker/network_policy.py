"""Mollibrary 统一网络代理管理与 Tailscale 兼容策略模块。

设计原则：
1. 顶层仅依赖 Python 标准库（bootstrap 阶段尚未创建 venv 也能安全导入）；
   httpx / requests 等第三方库仅在对应客户端配置函数内惰性导入。
2. 四类请求分流：
   - A. LOCAL_LOOPBACK：127.0.0.0/8、localhost、*.localhost、::1 — 必须直连，绝不走代理。
   - B. TAILSCALE：100.64.0.0/10、fd7a:115c:a1e0::/48、.ts.net、用户配置主机/域名/CIDR、
        以及可选的本机 tailscale CLI 探测结果 — 默认直连，规则可配置可关闭；
        未安装/未配置 Tailscale 时一切照常。
   - C. CLOUD_API：云端模型 API — 保留用户代理设置（遵守用户 NO_PROXY）。
   - D. MODEL_DOWNLOAD：HuggingFace / GitHub 等模型与运行时下载 — 保留用户代理设置
        （若镜像本身指向回环或 Tailscale，按 A/B 类优先直连）。
3. 环境变量大小写全兼容（HTTP_PROXY/http_proxy、HTTPS_PROXY/https_proxy、
   ALL_PROXY/all_proxy、NO_PROXY/no_proxy），不清空用户变量、不覆盖用户已有 NO_PROXY。
4. 代理凭据（user:pass@）绝不写入告警或普通日志。
"""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import re
import shutil
import subprocess
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

# ---------------------------------------------------------------------------
# 常量与类型定义
# ---------------------------------------------------------------------------

LOOPBACK_HOSTS: set[str] = {"127.0.0.1", "localhost", "::1"}
DEFAULT_LOOPBACK_NO_PROXY: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")

# Tailscale 标准地址空间与 MagicDNS 默认后缀
DEFAULT_TAILSCALE_CIDRS: tuple[str, ...] = (
    "100.64.0.0/10",
    "fd7a:115c:a1e0::/48",
)
DEFAULT_TAILSCALE_DOMAINS: tuple[str, ...] = (".ts.net",)

# 模型与运行时下载常见源主机/域名
MODEL_DOWNLOAD_DOMAINS: tuple[str, ...] = (
    "huggingface.co",
    "hf.co",
    "hf-mirror.com",
    "github.com",
    "githubusercontent.com",
)

# 环境变量名
ENV_TAILSCALE_BYPASS = "BBM_TAILSCALE_BYPASS"
ENV_TAILSCALE_HOSTS = "BBM_TAILSCALE_HOSTS"
ENV_TAILSCALE_DOMAINS = "BBM_TAILSCALE_DOMAINS"
ENV_TAILSCALE_CIDRS = "BBM_TAILSCALE_CIDRS"
ENV_TAILSCALE_CLI_PROBE = "BBM_TAILSCALE_CLI_PROBE"

_FALSE_VALUES = {"0", "false", "no", "off", "disable", "disabled"}
_TRUE_VALUES = {"1", "true", "yes", "on", "enable", "enabled"}

_CREDENTIAL_URL_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s@]+)@")

# CLI 探测进程内缓存（仅在启用 CLI 探测时使用；None 表示尚未探测）
_TAILSCALE_CLI_CACHE: dict[str, Any] | None = None


class TargetCategory(str, Enum):
    """四类出站请求目标分类。"""

    LOCAL_LOOPBACK = "local_loopback"
    TAILSCALE = "tailscale"
    CLOUD_API = "cloud_api"
    MODEL_DOWNLOAD = "model_download"


@dataclass(frozen=True)
class NetworkPolicyConfig:
    """从环境变量加载的不可变网络策略配置快照。"""

    tailscale_bypass_enabled: bool = True
    tailscale_hosts: tuple[str, ...] = ()
    tailscale_domains: tuple[str, ...] = DEFAULT_TAILSCALE_DOMAINS
    tailscale_cidrs: tuple[str, ...] = DEFAULT_TAILSCALE_CIDRS
    tailscale_cli_probe: bool = False
    user_no_proxy: tuple[str, ...] = ()
    extra_model_download_hosts: tuple[str, ...] = ()
    invalid_tailscale_cidrs: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# 基础解析与脱敏工具
# ---------------------------------------------------------------------------


def _env_map(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def _pick_env(env: Mapping[str, str], *names: str) -> str | None:
    """按顺序读取第一个非空环境变量（通常小写优先，大写回退）。"""
    for name in names:
        value = env.get(name)
        if value is not None and value.strip():
            return value.strip()
    return None


def _split_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    lowered = raw.strip().lower()
    if lowered in _FALSE_VALUES:
        return False
    if lowered in _TRUE_VALUES:
        return True
    return default


def safe_proxy_desc(url: str) -> str:
    """剥离代理或接口 URL 中的用户名与密码（用于日志/告警），仅保留 scheme://host[:port]。"""
    try:
        parts = urlsplit(url)
        if parts.username or parts.password:
            host = parts.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            netloc = f"{host}:{parts.port}" if parts.port else host
            return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except ValueError:
        pass
    return scrub_proxy_credentials(url)


def scrub_proxy_credentials(text: str) -> str:
    """将任意文本中的 ``scheme://user[:pass]@host`` 凭据段替换为 ``scheme://***@host``。"""
    if not text or "://" not in text or "@" not in text:
        return text
    return _CREDENTIAL_URL_RE.sub(r"\1***@", text)


def extract_host_port(target: str | None) -> tuple[str, int | None]:
    """从 URL 或裸 host[:port] 提取归一化后的 (host, port)。

    支持：
    - 完整 URL（``http://127.0.0.1:8724/v1``、``http://[::1]:8724/v1``）
    - 裸主机名/IP（``localhost``、``100.64.1.2``、``::1``、``[fd7a:115c:a1e0::1]:8080``）
    """
    raw = (target or "").strip()
    if not raw:
        return "", None

    if "://" in raw:
        try:
            parts = urlsplit(raw)
            host = (parts.hostname or "").strip().strip("[]").rstrip(".").lower()
            try:
                port = parts.port
            except ValueError:
                port = None
            return host, port
        except ValueError:
            return "", None

    # 裸 IPv6 地址（不含方括号且至少有两个冒号）
    if raw.count(":") >= 2 and not raw.startswith("["):
        return raw.rstrip(".").lower(), None

    try:
        parts = urlsplit("http://" + raw)
        host = (parts.hostname or "").strip().strip("[]").rstrip(".").lower()
        try:
            port = parts.port
        except ValueError:
            port = None
        return host, port
    except ValueError:
        return raw.strip("[]").rstrip(".").lower(), None


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not host:
        return None
    # 剥离 IPv6 zone identifier（如 fe80::1%eth0）
    clean = host.strip("[]").split("%", 1)[0]
    try:
        return ipaddress.ip_address(clean)
    except ValueError:
        return None


def _parse_network(cidr: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    try:
        return ipaddress.ip_network(cidr.strip(), strict=False)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# 回环与 Tailscale 判定
# ---------------------------------------------------------------------------


def is_loopback_host(host: str | None) -> bool:
    """判断主机名或 IP 是否指向本地回环（127.0.0.0/8、::1、localhost、*.localhost）。"""
    clean = (host or "").strip().strip("[]").rstrip(".").lower()
    if not clean:
        return False
    if clean in LOOPBACK_HOSTS or clean.endswith(".localhost"):
        return True
    ip = _parse_ip(clean)
    if ip is None:
        return False
    if ip.is_loopback:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return False


def is_loopback_api_base(api_base: str | None) -> bool:
    """api_base 指向本机回环服务（llama-server / Ollama 等）时返回 True。"""
    host, _ = extract_host_port(api_base)
    return is_loopback_host(host)


def clear_tailscale_cli_cache() -> None:
    """清空 Tailscale CLI 探测缓存（供测试或配置热更新使用）。"""
    global _TAILSCALE_CLI_CACHE
    _TAILSCALE_CLI_CACHE = None


def detect_tailscale_info(*, timeout: float = 1.5, use_cache: bool = True) -> dict[str, Any]:
    """可选探测本机 Tailscale CLI 状态。

    未安装 tailscale、服务未运行、权限不足、JSON 格式异常或超时，均静默返回
    ``available=False`` 的空结构，绝不抛异常或阻断启动。
    """
    global _TAILSCALE_CLI_CACHE
    if use_cache and _TAILSCALE_CLI_CACHE is not None:
        return _TAILSCALE_CLI_CACHE

    empty: dict[str, Any] = {
        "available": False,
        "ips": [],
        "domains": [],
        "hosts": [],
    }
    exe = shutil.which("tailscale")
    if not exe:
        if use_cache:
            _TAILSCALE_CLI_CACHE = empty
        return empty

    try:
        proc = subprocess.run(
            [exe, "status", "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            if use_cache:
                _TAILSCALE_CLI_CACHE = empty
            return empty
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except Exception:
        if use_cache:
            _TAILSCALE_CLI_CACHE = empty
        return empty

    ips: list[str] = []
    domains: list[str] = []
    hosts: list[str] = []

    suffix = str(data.get("MagicDNSSuffix") or "").strip().strip(".").lower()
    if suffix:
        domains.append("." + suffix)

    self_node = data.get("Self")
    if isinstance(self_node, dict):
        for ip in self_node.get("TailscaleIPs") or []:
            if isinstance(ip, str) and ip.strip():
                ips.append(ip.strip().lower())
        dns_name = str(self_node.get("DNSName") or "").strip().rstrip(".").lower()
        if dns_name:
            hosts.append(dns_name)
        host_name = str(self_node.get("HostName") or "").strip().lower()
        if host_name:
            hosts.append(host_name)

    peers = data.get("Peer")
    if isinstance(peers, dict):
        for peer in peers.values():
            if not isinstance(peer, dict):
                continue
            for ip in peer.get("TailscaleIPs") or []:
                if isinstance(ip, str) and ip.strip():
                    ips.append(ip.strip().lower())
            dns_name = str(peer.get("DNSName") or "").strip().rstrip(".").lower()
            if dns_name:
                hosts.append(dns_name)
            host_name = str(peer.get("HostName") or "").strip().lower()
            if host_name:
                hosts.append(host_name)

    result = {
        "available": True,
        "ips": list(dict.fromkeys(ips)),
        "domains": list(dict.fromkeys(domains)),
        "hosts": list(dict.fromkeys(hosts)),
    }
    if use_cache:
        _TAILSCALE_CLI_CACHE = result
    return result


def _host_matches_domain_suffix(host: str, suffix: str) -> bool:
    s = suffix.strip().rstrip(".").lower()
    if not s:
        return False
    bare = s.lstrip(".")
    if not bare:
        return False
    return host == bare or host.endswith("." + bare)


def load_network_policy(env: Mapping[str, str] | None = None) -> NetworkPolicyConfig:
    """从环境变量加载统一网络策略配置（绝不修改 os.environ）。"""
    e = _env_map(env)
    ts_enabled = _parse_bool(e.get(ENV_TAILSCALE_BYPASS), default=True)
    ts_cli_probe = _parse_bool(e.get(ENV_TAILSCALE_CLI_PROBE), default=False)

    ts_hosts: list[str] = []
    for item in _split_csv(e.get(ENV_TAILSCALE_HOSTS)):
        host, _ = extract_host_port(item)
        if host:
            ts_hosts.append(host)

    ts_domains: list[str] = list(DEFAULT_TAILSCALE_DOMAINS)
    for dom in _split_csv(e.get(ENV_TAILSCALE_DOMAINS)):
        cleaned = dom.strip().rstrip(".").lower()
        if cleaned:
            if not cleaned.startswith("."):
                cleaned = "." + cleaned
            if cleaned not in ts_domains:
                ts_domains.append(cleaned)

    ts_cidrs: list[str] = list(DEFAULT_TAILSCALE_CIDRS)
    invalid_cidrs: list[str] = []
    for raw_cidr in _split_csv(e.get(ENV_TAILSCALE_CIDRS)):
        if _parse_network(raw_cidr) is not None:
            if raw_cidr not in ts_cidrs:
                ts_cidrs.append(raw_cidr)
        else:
            invalid_cidrs.append(raw_cidr)

    if ts_enabled and ts_cli_probe:
        cli_info = detect_tailscale_info()
        if cli_info.get("available"):
            for ip in cli_info.get("ips") or ():
                if ip not in ts_hosts:
                    ts_hosts.append(ip)
            for h in cli_info.get("hosts") or ():
                if h not in ts_hosts:
                    ts_hosts.append(h)
            for d in cli_info.get("domains") or ():
                if d not in ts_domains:
                    ts_domains.append(d)

    # 收集大小写 NO_PROXY/no_proxy，保留用户全部条目
    user_no_proxy = _collect_no_proxy_entries(e)

    # 从镜像变量收集额外的模型下载主机
    extra_dl_hosts: list[str] = []
    for var_name in ("BBM_HF_MIRROR", "BBM_GH_PROXY"):
        mirror_val = (e.get(var_name) or "").strip()
        if mirror_val:
            h, _ = extract_host_port(mirror_val)
            if h and h not in extra_dl_hosts:
                extra_dl_hosts.append(h)

    return NetworkPolicyConfig(
        tailscale_bypass_enabled=ts_enabled,
        tailscale_hosts=tuple(dict.fromkeys(ts_hosts)),
        tailscale_domains=tuple(dict.fromkeys(ts_domains)),
        tailscale_cidrs=tuple(dict.fromkeys(ts_cidrs)),
        tailscale_cli_probe=ts_cli_probe,
        user_no_proxy=tuple(user_no_proxy),
        extra_model_download_hosts=tuple(extra_dl_hosts),
        invalid_tailscale_cidrs=tuple(invalid_cidrs),
    )


def _is_tailscale_host(host: str, policy: NetworkPolicyConfig) -> bool:
    if not host:
        return False

    # 1. 显式主机/IP 列表或域后缀
    for entry in policy.tailscale_hosts:
        if entry.startswith("."):
            if _host_matches_domain_suffix(host, entry):
                return True
        elif host == entry:
            return True

    # 2. MagicDNS 域名后缀（默认 .ts.net 及用户扩展）
    for dom in policy.tailscale_domains:
        if _host_matches_domain_suffix(host, dom):
            return True

    # 3. IP 网段（默认 100.64.0.0/10 与 fd7a:115c:a1e0::/48 及用户扩展）
    ip = _parse_ip(host)
    if ip is not None:
        check_ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            check_ips.append(ip.ipv4_mapped)
        for cidr in policy.tailscale_cidrs:
            net = _parse_network(cidr)
            if net is None:
                continue
            for candidate_ip in check_ips:
                if candidate_ip.version == net.version and candidate_ip in net:
                    return True

    return False


def _is_model_download_host(host: str, policy: NetworkPolicyConfig) -> bool:
    if not host:
        return False
    for dom in MODEL_DOWNLOAD_DOMAINS:
        if _host_matches_domain_suffix(host, dom):
            return True
    for extra in policy.extra_model_download_hosts:
        if _host_matches_domain_suffix(host, extra):
            return True
    return False


def classify_target(
    target: str | None,
    *,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> TargetCategory:
    """将目标 URL 或主机名分类为 A/B/C/D 四类之一。

    优先级：LOCAL_LOOPBACK > TAILSCALE > MODEL_DOWNLOAD > CLOUD_API。
    """
    host, _ = extract_host_port(target)
    if not host:
        return TargetCategory.CLOUD_API

    if is_loopback_host(host):
        return TargetCategory.LOCAL_LOOPBACK

    cfg = policy if policy is not None else load_network_policy(env)
    if _is_tailscale_host(host, cfg):
        return TargetCategory.TAILSCALE

    if _is_model_download_host(host, cfg):
        return TargetCategory.MODEL_DOWNLOAD

    return TargetCategory.CLOUD_API


# ---------------------------------------------------------------------------
# NO_PROXY 解析、匹配与合并
# ---------------------------------------------------------------------------


def _collect_no_proxy_entries(env: Mapping[str, str]) -> list[str]:
    """合并读取 no_proxy 与 NO_PROXY（小写条目在前，大写新增条目紧随其后，保序去重）。"""
    seen: set[str] = set()
    out: list[str] = []
    for name in ("no_proxy", "NO_PROXY"):
        for item in _split_csv(env.get(name)):
            key = item.lower()
            if key not in seen:
                seen.add(key)
                out.append(item)
    return out


def no_proxy_matches(target: str | None, entries: Sequence[str]) -> bool:
    """判断 target 是否命中 NO_PROXY 条目列表（完整支持通配符、域名后缀、端口、IPv6、CIDR）。"""
    host, port = extract_host_port(target)
    if not host or not entries:
        return False

    target_ip = _parse_ip(host)

    for raw in entries:
        entry = raw.strip()
        if not entry:
            continue
        if entry == "*":
            return True

        # CIDR 规则（如 100.64.0.0/10、192.168.0.0/16、fd7a:115c:a1e0::/48）
        if "/" in entry:
            net = _parse_network(entry)
            if net is not None and target_ip is not None:
                if target_ip.version == net.version and target_ip in net:
                    return True
                if (
                    isinstance(target_ip, ipaddress.IPv6Address)
                    and target_ip.ipv4_mapped is not None
                    and net.version == 4
                    and target_ip.ipv4_mapped in net
                ):
                    return True
            continue

        entry_host, entry_port = extract_host_port(entry)
        if not entry_host:
            continue

        # 若规则指定了端口且目标也带端口，则要求端口一致
        if entry_port is not None and port is not None and entry_port != port:
            continue

        # IP 地址精确比对（兼容 ::1 与 0:0:0:0:0:0:0:1）
        entry_ip = _parse_ip(entry_host)
        if entry_ip is not None and target_ip is not None:
            if entry_ip == target_ip:
                return True
            continue

        # 主机名 / 域名后缀比对
        if entry.startswith("."):
            if _host_matches_domain_suffix(host, entry):
                return True
        else:
            if _host_matches_domain_suffix(host, entry_host):
                return True

    return False


def should_bypass_proxy(
    target: str | None,
    *,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """判断给定目标是否应绕过代理直接连接。

    - A. LOCAL_LOOPBACK：恒返回 True（绝不走代理）。
    - B. TAILSCALE：当 tailscale_bypass_enabled 为 True 时返回 True。
    - C/D. CLOUD_API / MODEL_DOWNLOAD：仅当命中用户 NO_PROXY 时返回 True。
    """
    if not target or not str(target).strip():
        return False

    cfg = policy if policy is not None else load_network_policy(env)
    category = classify_target(target, policy=cfg, env=env)
    if category == TargetCategory.LOCAL_LOOPBACK:
        return True
    if category == TargetCategory.TAILSCALE and cfg.tailscale_bypass_enabled:
        return True
    if no_proxy_matches(target, cfg.user_no_proxy):
        return True
    return False


def merge_no_proxy(
    existing: str | None = None,
    *,
    extra_entries: Sequence[str] = (),
    include_tailscale: bool = True,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """将 Mollibrary 默认直连规则与用户已有 NO_PROXY 合并，绝不覆盖用户条目。"""
    cfg = policy if policy is not None else load_network_policy(env)
    items: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        cleaned = value.strip()
        if not cleaned:
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            items.append(cleaned)

    # 1. 保留显式传入的 existing 与环境中的用户 NO_PROXY
    for entry in _split_csv(existing):
        add(entry)
    for entry in cfg.user_no_proxy:
        add(entry)

    # 2. 追加 Mollibrary 默认回环直连
    for entry in DEFAULT_LOOPBACK_NO_PROXY:
        add(entry)

    # 3. 若启用 Tailscale 直连，追加 Tailscale 网段、域名与用户配置主机
    if include_tailscale and cfg.tailscale_bypass_enabled:
        for entry in cfg.tailscale_cidrs:
            add(entry)
        for entry in cfg.tailscale_domains:
            add(entry)
        for entry in cfg.tailscale_hosts:
            add(entry)

    # 4. 额外条目
    for entry in extra_entries:
        add(entry)

    return ",".join(items)


def sync_proxy_env(proxy_url: str, environ: dict[str, str] | None = None) -> None:
    """同步写入大小写 HTTP_PROXY/HTTPS_PROXY，同时合并默认直连规则进 NO_PROXY/no_proxy。

    用于 CLI ``--proxy`` 等显式代理入口：
    - 避免只写小写时与父环境大写变量冲突；
    - 保留用户已有的 NO_PROXY/no_proxy 并追加回环（及 Tailscale）直连规则。
    """
    target_env = os.environ if environ is None else environ
    cleaned = (proxy_url or "").strip()
    if not cleaned:
        return
    target_env["http_proxy"] = cleaned
    target_env["https_proxy"] = cleaned
    target_env["HTTP_PROXY"] = cleaned
    target_env["HTTPS_PROXY"] = cleaned

    merged_no_proxy = merge_no_proxy(env=target_env)
    target_env["NO_PROXY"] = merged_no_proxy
    target_env["no_proxy"] = merged_no_proxy


def build_subprocess_env(
    base_env: Mapping[str, str] | None = None,
    *,
    api_base: str | None = None,
    policy: NetworkPolicyConfig | None = None,
) -> dict[str, str]:
    """为翻译等子进程构建网络安全的环境变量副本。

    - 不清空用户的 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY；
    - 合并（绝不覆盖）NO_PROXY 与 no_proxy，保证本机回环及启用时的 Tailscale 目标直连。
    """
    env = dict(os.environ if base_env is None else base_env)
    cfg = policy if policy is not None else load_network_policy(env)

    extra: list[str] = []
    if api_base and should_bypass_proxy(api_base, policy=cfg, env=env):
        host, _ = extract_host_port(api_base)
        if host:
            extra.append(host)

    # 仅在存在任意代理环境变量、或目标需要直连时注入合并后的 NO_PROXY
    has_proxy = bool(
        _pick_env(env, "http_proxy", "HTTP_PROXY")
        or _pick_env(env, "https_proxy", "HTTPS_PROXY")
        or _pick_env(env, "all_proxy", "ALL_PROXY")
    )
    if has_proxy or extra:
        merged = merge_no_proxy(extra_entries=extra, policy=cfg, env=env)
        env["NO_PROXY"] = merged
        env["no_proxy"] = merged

    return env


# ---------------------------------------------------------------------------
# 代理环境变量解析与归一化
# ---------------------------------------------------------------------------


def _no_proxy_mount_pattern(entry: str) -> str | None:
    """no_proxy 条目 → 合法的 httpx mount pattern；无法表达时返回 None。

    裸 IPv6（如 ``::1``）必须加方括号：``all://::1`` 会被 httpx 解析成
    空 host + 端口 ``:1``，``Client(mounts=...)`` 在创建阶段即抛
    ``InvalidURL: Invalid port ':1'``。
    带端口的方括号 IPv6（如 ``[::1]:8724``）须保持 ``[host]:port`` 形态，
    不能整体再包一层括号（``all://[[::1]:8724]`` 会被 httpx 判为非法 IPv6）。
    """
    host = entry.strip()
    if host.startswith("["):
        close = host.find("]")
        if close == -1:
            return None  # 方括号未闭合
        inner = host[1:close].strip()
        rest = host[close + 1:]
        if not inner or "[" in inner:
            return None  # 空括号或嵌套括号（如 [[::1]:8724]）
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return None  # ] 后仅允许 :端口
        if ":" in inner:
            return f"all://[{inner}]{rest}"  # IPv6 字面量，保留方括号
        host = inner + rest  # 普通主机名的方括号写法，剥掉括号（端口保留）
    if not host:
        return None
    if ":" in host and (host.count(":") > 1 or not host.rsplit(":", 1)[1].isdigit()):
        host = f"[{host}]"  # 裸 IPv6 地址（多冒号或非法端口段）
    return f"all://{host}"


def _env_proxy_map(env: Mapping[str, str] | None = None) -> dict[str, str | None]:
    """解析代理相关环境变量为 httpx mounts 语义的映射（不依赖 httpx 私有 API）。
    值为 None 表示该 pattern 直连（no_proxy 语义）。"""
    e = _env_map(env)
    no_proxy_entries = _collect_no_proxy_entries(e)
    if "*" in no_proxy_entries:
        return {}

    out: dict[str, str | None] = {}
    all_proxy = _pick_env(e, "all_proxy", "ALL_PROXY")
    if all_proxy:
        out["all://"] = all_proxy
    http_proxy = _pick_env(e, "http_proxy", "HTTP_PROXY")
    if http_proxy:
        out["http://"] = http_proxy
    https_proxy = _pick_env(e, "https_proxy", "HTTPS_PROXY")
    if https_proxy:
        out["https://"] = https_proxy

    for entry in no_proxy_entries:
        pattern = _no_proxy_mount_pattern(entry)
        if pattern is not None:
            out[pattern] = None
    return out


def _normalize_proxy_url(value: str) -> str | None:
    """归一化代理值；非法（空 host、坏端口、无法解析）返回 None。

    接受的合法形式：``http(s)://host[:port]``、``socks5://host[:port]``
    （``socks``/``socks5h`` 由调用方归一化 scheme），以及缺 scheme 的
    ``host:port``（按 http 代理处理）。
    """
    value = value.strip()
    if not value:
        return None
    candidate = value if "://" in value else "http://" + value
    try:
        parts = urlsplit(candidate)
        host = parts.hostname
        _ = parts.port  # 端口非法（如 ':1'）时 urlsplit 抛 ValueError
    except ValueError:
        return None
    if not host:
        return None
    return candidate


def _normalize_and_validate_proxy(
    raw_proxy: str,
    *,
    allow_socks: bool = True,
    socks_dep: str = "socksio",
    socks_hint: str = "pip install socksio",
) -> tuple[str | None, list[str]]:
    """归一化单条代理 URL 并校验协议与依赖，返回 (proxy_url_or_None, warnings)。

    SOCKS5 的依赖探测按客户端区分：httpx 需要 ``socksio``（默认），
    requests 需要 PySocks（``socks`` 模块），缺失时降级直连并告警，
    绝不让依赖缺失以 InvalidSchema 等异常形式冒泡到请求阶段。
    """
    warnings: list[str] = []
    normalized = _normalize_proxy_url(raw_proxy)
    if normalized is None:
        warnings.append(
            f"系统代理 {safe_proxy_desc(raw_proxy)} 不是合法的代理地址"
            "（缺少 host 或端口非法），该类请求已降级为直连"
        )
        return None, warnings

    scheme = normalized.split("://", 1)[0].lower()
    if scheme in ("socks", "socks5h"):
        scheme = "socks5"
        normalized = "socks5://" + normalized.split("://", 1)[1]

    if scheme in ("http", "https"):
        return normalized, warnings

    if scheme == "socks5":
        if not allow_socks:
            warnings.append(
                f"当前标准库 HTTP 客户端不支持 SOCKS5 代理（{safe_proxy_desc(normalized)}），"
                "该请求已降级为直连"
            )
            return None, warnings
        if importlib.util.find_spec(socks_dep) is None:
            warnings.append(
                f"系统代理为 SOCKS5，但缺少 {socks_dep} 依赖"
                f"（{socks_hint}），本类请求已降级为直连"
            )
            return None, warnings
        return normalized, warnings

    warnings.append(
        f"系统代理协议 {scheme}:// 不受支持（{safe_proxy_desc(normalized)}），"
        "该类请求已降级为直连"
    )
    return None, warnings


def resolve_proxy(
    target: str | None = None,
    *,
    scheme: str | None = None,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
    allow_socks: bool = True,
    socks_dep: str = "socksio",
    socks_hint: str = "pip install socksio",
) -> tuple[str | None, list[str]]:
    """解析指定目标最终应使用的代理 URL（归一化后）及告警列表。

    - 若目标应直连（回环 / 启用中的 Tailscale / 命中用户 NO_PROXY），返回 ``(None, [])``；
    - 否则按目标 scheme 依次查找对应协议代理变量（大小写兼容）及 ``all_proxy/ALL_PROXY``；
    - 若代理地址非法或协议/依赖不支持，降级直连并返回脱敏告警。
      SOCKS5 依赖按客户端区分：``socks_dep`` 默认 ``socksio``（httpx），
      requests 路径应传 ``socks``（PySocks）。
    """
    e = _env_map(env)
    cfg = policy if policy is not None else load_network_policy(e)

    if target and should_bypass_proxy(target, policy=cfg, env=e):
        return None, []

    if "*" in cfg.user_no_proxy:
        return None, []

    resolved_scheme = (scheme or "").strip().lower()
    if not resolved_scheme and target and "://" in target:
        try:
            resolved_scheme = urlsplit(target).scheme.lower()
        except ValueError:
            resolved_scheme = ""
    if not resolved_scheme:
        resolved_scheme = "https"

    raw_proxy: str | None = None
    if resolved_scheme == "http":
        raw_proxy = _pick_env(e, "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")
    elif resolved_scheme == "https":
        raw_proxy = _pick_env(e, "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")
    else:
        raw_proxy = _pick_env(e, "all_proxy", "ALL_PROXY", "https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY")

    if not raw_proxy:
        return None, []

    return _normalize_and_validate_proxy(
        raw_proxy, allow_socks=allow_socks, socks_dep=socks_dep, socks_hint=socks_hint
    )


# ---------------------------------------------------------------------------
# 多 HTTP 客户端库统一配置工厂（httpx / requests / urllib）
# ---------------------------------------------------------------------------


def _build_httpx_config(
    *,
    target: str | None = None,
    timeout: Any = None,
    trust_env: bool = True,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """构建 httpx.Client(**kwargs) 的安全参数，返回 (kwargs, warnings)。"""
    import httpx

    e = _env_map(env)
    cfg = policy if policy is not None else load_network_policy(e)

    def base_kwargs(use_trust_env: bool) -> dict[str, Any]:
        kw: dict[str, Any] = {"trust_env": use_trust_env}
        if timeout is not None:
            kw["timeout"] = timeout
        return kw

    # A 类回环、启用时的 B 类 Tailscale、或命中用户 NO_PROXY（含 CIDR/IPv6）：
    # 显式使用 direct client（trust_env=False 且不挂任何代理 mount），彻底规避
    # httpx 自身对 CIDR/IPv6/Tailscale 规则的解析差异。
    if target and should_bypass_proxy(target, policy=cfg, env=e):
        return base_kwargs(False), []

    proxies = _env_proxy_map(e)
    if not proxies:
        return base_kwargs(trust_env), []

    warnings: list[str] = []
    socks_ok = importlib.util.find_spec("socksio") is not None
    mounts: dict[str, Any] = {}

    for pattern, proxy_url in sorted(proxies.items()):
        # mount 的 pattern 键也会被 httpx 按 URL 解析（Client 创建阶段），
        # 这里先验证，非法条目（如无法解析的 no_proxy 条目）降级为告警而非崩溃。
        try:
            httpx.URL(pattern)
        except Exception:
            warnings.append(
                f"代理环境条目 {pattern} 不是合法的 URL"
                "（常见于 no_proxy 含裸 IPv6 地址），该条目已忽略"
            )
            continue

        if proxy_url is None:
            mounts[pattern] = None  # no_proxy → 直连
            continue

        normalized = _normalize_proxy_url(proxy_url)
        if normalized is None:
            warnings.append(
                f"系统代理 {safe_proxy_desc(proxy_url)} 不是合法的代理地址"
                "（缺少 host 或端口非法），该类请求已降级为直连"
            )
            continue

        proxy_url = normalized
        scheme = proxy_url.split("://", 1)[0].lower()
        if scheme in ("socks", "socks5h"):
            scheme = "socks5"
            proxy_url = "socks5://" + proxy_url.split("://", 1)[1]

        try:
            if scheme in ("http", "https", "socks5"):
                if scheme == "socks5" and not socks_ok:
                    warnings.append(
                        "系统代理为 SOCKS5，但缺少 socksio 依赖"
                        "（pip install socksio），本类请求已降级为直连"
                    )
                    continue
                mounts[pattern] = httpx.HTTPTransport(proxy=httpx.Proxy(proxy_url))
            else:
                warnings.append(
                    f"系统代理协议 {scheme}:// 不受支持（{safe_proxy_desc(proxy_url)}），"
                    "该类请求已降级为直连"
                )
        except Exception:
            warnings.append(
                f"系统代理 {safe_proxy_desc(proxy_url)} 无法解析，该类请求已降级为直连"
            )

    kw = base_kwargs(False)
    if mounts:
        kw["mounts"] = mounts
    return kw, warnings


def _build_requests_config(
    *,
    target: str | None = None,
    timeout: Any = None,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """构建 requests.Session / requests.request 的安全参数，返回 (config, warnings)。

    返回字典包含 ``trust_env`` 与 ``proxies``（以及可选 ``timeout``）。
    """
    e = _env_map(env)
    cfg = policy if policy is not None else load_network_policy(e)

    base: dict[str, Any] = {"trust_env": False}
    if timeout is not None:
        base["timeout"] = timeout

    if target and should_bypass_proxy(target, policy=cfg, env=e):
        base["proxies"] = {"http": None, "https": None}
        return base, []

    if "*" in cfg.user_no_proxy:
        base["proxies"] = {"http": None, "https": None}
        return base, []

    warnings: list[str] = []
    proxies: dict[str, str | None] = {}

    if target and "://" in target:
        scheme = urlsplit(target).scheme.lower() or "https"
        proxy_url, w = resolve_proxy(
            target, scheme=scheme, policy=cfg, env=e,
            allow_socks=True, socks_dep="socks",
            socks_hint="pip install 'requests[socks]' 或 pysocks",
        )
        warnings.extend(w)
        if proxy_url:
            proxies[scheme] = proxy_url
        else:
            proxies = {"http": None, "https": None}
    else:
        for scheme in ("http", "https"):
            proxy_url, w = resolve_proxy(
                None, scheme=scheme, policy=cfg, env=e,
                allow_socks=True, socks_dep="socks",
                socks_hint="pip install 'requests[socks]' 或 pysocks",
            )
            for msg in w:
                if msg not in warnings:
                    warnings.append(msg)
            if proxy_url:
                proxies[scheme] = proxy_url

    base["proxies"] = proxies
    return base, warnings


def build_requests_session(
    *,
    target: str | None = None,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[Any, list[str]]:
    """构建已按统一网络策略配置好的 ``requests.Session``，返回 ``(session, warnings)``。"""
    import requests

    cfg, warnings = _build_requests_config(target=target, policy=policy, env=env)
    session = requests.Session()
    session.trust_env = bool(cfg.get("trust_env", False))
    session.proxies = dict(cfg.get("proxies") or {})
    return session, warnings


def build_urllib_opener(
    *,
    target: str | None = None,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[urllib.request.OpenerDirector, list[str]]:
    """构建按统一网络策略配置好的 ``urllib.request.OpenerDirector``。

    - 回环 / Tailscale / 命中 NO_PROXY：显式使用 ``ProxyHandler({})`` 直连；
    - 云端 API / 模型下载：保留用户 HTTP/HTTPS 代理（大小写兼容，忽略非法代理并告警）；
    - 无任何代理环境变量：显式直连，不受平台注册表/大小写歧义干扰。
    """
    e = _env_map(env)
    cfg = policy if policy is not None else load_network_policy(e)

    if target and should_bypass_proxy(target, policy=cfg, env=e):
        return urllib.request.build_opener(urllib.request.ProxyHandler({})), []

    if "*" in cfg.user_no_proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({})), []

    warnings: list[str] = []
    proxies: dict[str, str] = {}

    if target and "://" in target:
        scheme = urlsplit(target).scheme.lower() or "https"
        proxy_url, w = resolve_proxy(target, scheme=scheme, policy=cfg, env=e, allow_socks=False)
        warnings.extend(w)
        if proxy_url:
            proxies[scheme] = proxy_url
    else:
        for scheme in ("http", "https"):
            proxy_url, w = resolve_proxy(None, scheme=scheme, policy=cfg, env=e, allow_socks=False)
            for msg in w:
                if msg not in warnings:
                    warnings.append(msg)
            if proxy_url:
                proxies[scheme] = proxy_url

    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies)), warnings


def get_http_client_config(
    client_kind: str = "httpx",
    *,
    target: str | None = None,
    timeout: Any = None,
    trust_env: bool = True,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """统一 HTTP 客户端配置入口，支持 ``httpx`` / ``requests`` / ``urllib``。"""
    kind = (client_kind or "httpx").strip().lower()
    if kind == "httpx":
        return _build_httpx_config(
            target=target,
            timeout=timeout,
            trust_env=trust_env,
            policy=policy,
            env=env,
        )
    if kind == "requests":
        return _build_requests_config(
            target=target,
            timeout=timeout,
            policy=policy,
            env=env,
        )
    if kind == "urllib":
        opener, warnings = build_urllib_opener(target=target, policy=policy, env=env)
        out: dict[str, Any] = {"opener": opener}
        if timeout is not None:
            out["timeout"] = timeout
        return out, warnings
    raise ValueError(f"Unsupported HTTP client kind: {client_kind!r}")


def safe_httpx_kwargs(
    timeout: Any = None,
    *,
    api_base: str | None = None,
    trust_env: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    """构建 httpx.Client(**kwargs) 的安全参数，返回 (kwargs, warnings)。

    与历史 ``book_maker.utils.safe_httpx_kwargs`` 保持完全一致的签名与返回契约，
    同时接入统一网络策略（回环 + Tailscale + 用户 NO_PROXY 识别）。
    """
    return _build_httpx_config(
        target=api_base,
        timeout=timeout,
        trust_env=trust_env,
    )


# ---------------------------------------------------------------------------
# 服务监听地址安全评估与网络配置校验（入站监听与出站代理分离）
# ---------------------------------------------------------------------------


def classify_bind_host(
    host: str | None,
    *,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """对服务监听地址分类：``loopback`` / ``wildcard`` / ``tailscale`` / ``remote``。"""
    clean = (host or "").strip().strip("[]").lower()
    if clean in ("", "0.0.0.0", "::", "*"):
        return "wildcard"
    if is_loopback_host(clean):
        return "loopback"
    cfg = policy if policy is not None else load_network_policy(env)
    if _is_tailscale_host(clean, cfg):
        return "tailscale"
    return "remote"


def describe_bind_security(
    host: str | None,
    port: int | None = None,
    *,
    policy: NetworkPolicyConfig | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str | None]:
    """评估服务监听地址的安全级别，返回 ``(level, message)``。

    - ``("safe", None)``：本机回环绑定（127.0.0.1 / localhost / ::1）；
    - ``("info", msg)``：显式绑定 Tailscale 地址（远程安全模式）；
    - ``("warning", msg)``：绑定 ``0.0.0.0`` / ``::`` 或普通非回环网卡，输出明确安全警告。
    """
    clean = (host or "").strip() or "0.0.0.0"
    addr = f"{clean}:{port}" if port is not None else clean
    kind = classify_bind_host(clean, policy=policy, env=env)
    if kind == "loopback":
        return "safe", None
    if kind == "wildcard":
        return (
            "warning",
            f"安全警告：WebUI 正在监听所有网卡（{addr}），且 WebUI 无内建鉴权，"
            "局域网或公网上的任何设备都可能直接访问或触发翻译任务！"
            "建议保持默认 127.0.0.1，或在远程服务器上显式绑定 Tailscale 地址"
            "（如 BBM_WEBUI_HOST=100.x.y.z）或使用 `tailscale serve` 反代 127.0.0.1。",
        )
    if kind == "tailscale":
        return (
            "info",
            f"已启用 Tailscale 远程监听（{addr}）。WebUI 无内建鉴权，请确保仅通过 Tailscale "
            "私有网络与 ACL 控制访问；后端本地模型仍固定监听 127.0.0.1 并直连。",
        )
    return (
        "warning",
        f"安全提醒：WebUI 监听在非回环地址（{addr}），且无内建鉴权；"
        "请确认该网卡处于可信内网或防火墙保护之下，推荐优先使用 Tailscale 地址或 `tailscale serve`。",
    )


def validate_network_config(
    *,
    host: str | None = None,
    port: int | None = None,
    env: Mapping[str, str] | None = None,
    policy: NetworkPolicyConfig | None = None,
) -> list[str]:
    """校验当前网络代理配置与监听地址，返回脱敏后的告警列表（绝不抛异常）。"""
    e = _env_map(env)
    cfg = policy if policy is not None else load_network_policy(e)
    warnings: list[str] = []

    # 1. 监听地址安全检查（仅当显式传入 host 时）
    if host is not None:
        level, msg = describe_bind_security(host, port, policy=cfg, env=e)
        if level == "warning" and msg:
            warnings.append(msg)

    # 2. Tailscale 自定义 CIDR 合法性检查
    for bad_cidr in cfg.invalid_tailscale_cidrs:
        warnings.append(
            f"{ENV_TAILSCALE_CIDRS} 中的条目 {bad_cidr!r} 不是合法的 CIDR 网段，已忽略"
        )

    # 3. 代理环境变量合法性检查（所有代理 URL 均脱敏）
    seen_values: set[str] = set()
    for var_name in ("all_proxy", "ALL_PROXY", "http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
        raw = (e.get(var_name) or "").strip()
        if not raw or raw in seen_values:
            continue
        seen_values.add(raw)
        _, proxy_warnings = _normalize_and_validate_proxy(raw, allow_socks=True)
        for msg in proxy_warnings:
            if msg not in warnings:
                warnings.append(msg)

    return warnings
