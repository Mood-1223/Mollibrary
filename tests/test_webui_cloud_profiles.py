"""Offline tests for named cloud provider profiles and legacy config projection."""

from __future__ import annotations

import asyncio
import hmac
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from webui import server


KEY_A = "fake-cloud-key-alpha-123456"
KEY_B = "fake-cloud-key-bravo-987654"


@pytest.fixture
def cloud_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "api_base": "https://legacy.example/v1",
        "model_name": "legacy-model",
        "api_key": KEY_A,
        "api_style": "openai",
        "language": "zh-hans",
    }), encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", config_path)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "local_model.json")
    monkeypatch.delenv("BBM_ACTIVE_LOCAL_MODEL", raising=False)
    return config_path


def invoke(awaitable):
    return asyncio.run(awaitable)


def registry(config_path: Path) -> dict:
    return json.loads(config_path.with_name("cloud_profiles.json").read_text(encoding="utf-8"))


def assert_secret_equals(actual: object, expected: str) -> None:
    if not isinstance(actual, str) or not hmac.compare_digest(actual, expected):
        raise AssertionError("saved credential did not match the expected test credential")


def assert_no_secrets(value: object, *secrets: str) -> None:
    serialized = json.dumps(value)
    if any(secret in serialized for secret in secrets):
        raise AssertionError("API response included a saved credential")


def test_legacy_config_is_migrated_and_secret_is_masked(cloud_env: Path) -> None:
    result = invoke(server.get_cloud_profiles())
    assert result["active_id"] == "default"
    assert result["profiles"] == [{
        "id": "default", "name": "Default", "api_base": "https://legacy.example/v1",
        "model_name": "legacy-model", "api_key": "****3456", "api_key_set": True,
        "api_style": "openai",
    }]
    assert_no_secrets(result, KEY_A)
    assert invoke(server.get_config())["cloud"]["api_key"] == "****3456"


def test_create_update_activate_and_switch_keeps_profile_keys_isolated(cloud_env: Path) -> None:
    created = invoke(server.create_cloud_profile(server.CloudProfilePayload(
        name="Provider B", api_base="https://b.example/v1", model_name="model-b", api_key=KEY_B,
    )))
    profile_b = next(p for p in created["profiles"] if p["name"] == "Provider B")
    profile_id = profile_b["id"]
    assert profile_b["api_key"] == "****7654"
    assert_no_secrets(created, KEY_B)

    invoke(server.activate_cloud_profile(profile_id))
    active = server.resolve_model_profile("cloud")
    assert active["api_base"] == "https://b.example/v1"
    assert active["model_name"] == "model-b"
    assert active["model_source"] == "cloud"
    assert_secret_equals(active["api_key"], KEY_B)
    on_disk = json.loads(cloud_env.read_text(encoding="utf-8"))
    assert_secret_equals(on_disk["api_key"], KEY_B)

    invoke(server.update_cloud_profile(profile_id, server.CloudProfilePayload(
        name="Provider B Updated", api_key="****7654", model_name="model-b2",
    )))
    assert_secret_equals(server.resolve_model_profile("cloud")["api_key"], KEY_B)

    invoke(server.activate_cloud_profile("default"))
    assert_secret_equals(server.resolve_model_profile("cloud")["api_key"], KEY_A)
    assert server.resolve_model_profile("cloud")["api_base"] == "https://legacy.example/v1"
    invoke(server.activate_cloud_profile(profile_id))
    assert_secret_equals(server.resolve_model_profile("cloud")["api_key"], KEY_B)


def test_explicit_empty_key_clears_only_selected_profile(cloud_env: Path) -> None:
    created = invoke(server.create_cloud_profile(server.CloudProfilePayload(
        name="Provider B", api_base="https://b.example/v1", api_key=KEY_B,
    )))
    profile_id = next(p["id"] for p in created["profiles"] if p["name"] == "Provider B")
    invoke(server.update_cloud_profile(profile_id, server.CloudProfilePayload(api_key="")))
    result = invoke(server.get_cloud_profiles())
    by_id = {p["id"]: p for p in result["profiles"]}
    assert by_id[profile_id]["api_key_set"] is False
    assert by_id["default"]["api_key_set"] is True
    assert_no_secrets(result, KEY_A, KEY_B)


def test_delete_active_chooses_remaining_and_last_delete_clears_flat_config(cloud_env: Path) -> None:
    created = invoke(server.create_cloud_profile(server.CloudProfilePayload(
        name="Provider B", api_base="https://b.example/v1", model_name="model-b", api_key=KEY_B,
    )))
    profile_id = next(p["id"] for p in created["profiles"] if p["name"] == "Provider B")
    invoke(server.activate_cloud_profile(profile_id))
    result = invoke(server.delete_cloud_profile(profile_id))
    assert result["active_id"] == "default"
    assert_secret_equals(server.resolve_model_profile("cloud")["api_key"], KEY_A)

    invoke(server.delete_cloud_profile("default"))
    cfg = json.loads(cloud_env.read_text(encoding="utf-8"))
    assert not {"api_base", "model_name", "api_key", "api_style"}.intersection(cfg)
    assert invoke(server.get_cloud_profiles())["profiles"] == []


def test_legacy_config_update_syncs_active_profile(cloud_env: Path) -> None:
    invoke(server.get_cloud_profiles())
    result = invoke(server.put_config({"cloud": {
        "api_base": "https://updated.example/v1", "model_name": "updated-model",
        "api_key": "fake-cloud-key-charlie-111111", "api_style": "anthropic",
    }}))
    assert result["cloud"]["api_key_set"] is True
    saved = registry(cloud_env)
    active = next(p for p in saved["profiles"] if p["id"] == saved["active_id"])
    assert active["api_base"] == "https://updated.example/v1"
    assert active["model_name"] == "updated-model"
    assert_secret_equals(active["api_key"], "fake-cloud-key-charlie-111111")
    assert active["api_style"] == "anthropic"


@pytest.mark.parametrize("profile_id", ["../bad", "unknown"])
def test_invalid_profile_ids_are_404(cloud_env: Path, profile_id: str) -> None:
    with pytest.raises(HTTPException) as exc:
        invoke(server.activate_cloud_profile(profile_id))
    assert exc.value.status_code == 404


@pytest.mark.parametrize("payload, status", [
    ({"name": "  "}, 400),
    ({"name": "Provider", "api_base": "file:///tmp/x"}, 400),
    ({"name": "Provider", "api_style": "unsupported"}, 400),
])
def test_invalid_profile_fields_are_rejected(cloud_env: Path, payload: dict, status: int) -> None:
    with pytest.raises(HTTPException) as exc:
        invoke(server.create_cloud_profile(server.CloudProfilePayload(**payload)))
    assert exc.value.status_code == status


def test_put_config_without_key_preserves_current_profile_key(cloud_env: Path) -> None:
    invoke(server.get_cloud_profiles())
    invoke(server.put_config({"cloud": {"api_base": "https://next.example/v1"}}))
    saved = registry(cloud_env)
    active = next(p for p in saved["profiles"] if p["id"] == saved["active_id"])
    assert_secret_equals(active["api_key"], KEY_A)
