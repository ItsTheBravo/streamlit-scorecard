from __future__ import annotations

import sys
from pathlib import Path

from msal import SerializableTokenCache
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth
import data_layer


def test_load_cache_ignores_repository_local_legacy_cache(tmp_path: Path, monkeypatch) -> None:
    global_cache_path = tmp_path / "global" / "msal_cache.bin"
    legacy_cache_path = tmp_path / ".msal_cache_organizations_client.json"
    legacy_cache_path.write_text("not-valid-msal-cache", encoding="utf-8")

    monkeypatch.setattr(auth, "CACHE_FILE_PATH", global_cache_path)
    monkeypatch.setattr(auth, "__file__", str(tmp_path / "auth.py"))

    cache = auth._load_cache()

    assert isinstance(cache, SerializableTokenCache)
    assert cache.has_state_changed is False


def test_persist_cache_writes_only_configured_cache_path(tmp_path: Path, monkeypatch) -> None:
    global_cache_path = tmp_path / "global" / "msal_cache.bin"
    monkeypatch.setattr(auth, "CACHE_FILE_PATH", global_cache_path)

    cache = SerializableTokenCache()
    auth._persist_cache(cache)

    assert global_cache_path.exists()
    assert not list(tmp_path.glob(".msal_cache_*.json"))


def test_data_layer_requires_silent_auth_before_interactive_sign_in(monkeypatch) -> None:
    observed: dict[str, object] = {}

    def fail_silent_auth(**kwargs):
        observed.update(kwargs)
        raise RuntimeError("No cached token")

    monkeypatch.setattr(data_layer, "get_token", fail_silent_auth)
    config = data_layer.PowerBIConfig(workspace_id="workspace", core_dataset_id="dataset")

    with pytest.raises(RuntimeError, match="Run 'py auth.py'"):
        data_layer.get_cached_access_token(config)

    assert observed["allow_interactive"] is False
