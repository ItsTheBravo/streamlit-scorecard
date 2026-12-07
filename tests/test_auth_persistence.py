from __future__ import annotations

import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth
import data_layer as d
from file_persistence import merge_json_cache_changes


def _record(cache, key):
    state = json.loads(cache.serialize())
    state.setdefault("Account", {})[key] = {"test": key}
    cache.deserialize(json.dumps(state))
    cache.has_state_changed = True


def test_silent_refresh_transactions_do_not_lose_other_clients(tmp_path, monkeypatch):
    path = tmp_path / "shared" / "cache.bin"
    monkeypatch.setattr(auth, "CACHE_FILE_PATH", path)

    class FakeApplication:
        def __init__(self, *, client_id, authority, token_cache):
            self.client_id, self.cache = client_id, token_cache

        def get_accounts(self):
            return [{"test": "account"}]

        def acquire_token_silent(self, **kwargs):
            time.sleep(0.01)
            _record(self.cache, self.client_id)
            return {"access_token": "offline"}

    monkeypatch.setattr(auth, "PublicClientApplication", FakeApplication)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(
            lambda index: auth.get_token(client_id=f"client-{index}", allow_interactive=False),
            range(4),
        ))
    assert all(result["auth_source"] == "silent" for result in results)
    assert set(json.loads(path.read_text())["Account"]) == {f"client-{index}" for index in range(4)}
    assert not list(path.parent.glob("*.staging"))


def test_unchanged_silent_cache_is_not_rewritten(tmp_path, monkeypatch):
    path = tmp_path / "shared" / "cache.bin"
    monkeypatch.setattr(auth, "CACHE_FILE_PATH", path)
    monkeypatch.setattr(auth, "_persist_cache", lambda cache: pytest.fail("Unchanged cache must not be written"))

    class FakeApplication:
        def __init__(self, **kwargs):
            pass

        def get_accounts(self):
            return [{}]

        def acquire_token_silent(self, **kwargs):
            return {"access_token": "offline"}

    monkeypatch.setattr(auth, "PublicClientApplication", FakeApplication)
    assert auth.get_token(allow_interactive=False)["auth_source"] == "silent"
    assert not path.exists()


def test_interactive_merge_preserves_a_refresh_during_sign_in(tmp_path, monkeypatch):
    path = tmp_path / "shared" / "cache.bin"
    monkeypatch.setattr(auth, "CACHE_FILE_PATH", path)
    events = []

    class FakeApplication:
        def __init__(self, *, client_id, authority, token_cache):
            self.client_id, self.cache = client_id, token_cache

        def get_accounts(self):
            return [{}] if self.client_id == "peer" else []

        def acquire_token_silent(self, **kwargs):
            _record(self.cache, "peer")
            return {"access_token": "offline"}

        def initiate_device_flow(self, **kwargs):
            events.append("initiate")
            return {"user_code": "offline", "message": "offline sign-in instructions"}

        def acquire_token_by_device_flow(self, flow):
            auth.get_token(client_id="peer", allow_interactive=False)
            _record(self.cache, "interactive")
            return {"access_token": "offline"}

    monkeypatch.setattr(auth, "PublicClientApplication", FakeApplication)
    result = auth.get_token(client_id="interactive", message_handler=events.append)
    assert events[0].startswith("Silent Power BI token acquisition failed")
    assert events[1] == "initiate"
    assert result["auth_source"] == "device_code"
    assert set(json.loads(path.read_text())["Account"]) == {"peer", "interactive"}


def test_concurrent_refresh_is_not_deleted_by_stale_interactive_cleanup():
    before = json.dumps({"AccessToken": {"shared": {"value": "old"}}})
    after = json.dumps({"AccessToken": {}})
    latest = json.dumps({"AccessToken": {"shared": {"value": "refreshed"}, "other": {}}})
    merged = json.loads(merge_json_cache_changes(before, after, latest))
    assert set(merged["AccessToken"]) == {"shared", "other"}
    assert merged["AccessToken"]["shared"]["value"] == "refreshed"


def test_invalid_shared_cache_is_reported_without_overwriting(tmp_path, monkeypatch):
    path = tmp_path / "cache.bin"
    path.write_text("invalid cache")
    monkeypatch.setattr(auth, "CACHE_FILE_PATH", path)
    monkeypatch.setattr(auth, "PublicClientApplication", lambda **kw: pytest.fail("No authentication after corrupt cache"))
    with pytest.raises(RuntimeError, match="has not been overwritten"):
        auth.get_token(allow_interactive=False)
    assert path.read_text() == "invalid cache"


def test_concurrent_distribution_saves_publish_complete_payloads(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "DISTRIBUTION_LOCK_DIR", tmp_path / "locks")
    rows = pd.DataFrame([
        {"chart_group": "distribution_brand", "product": "Brand", "period": "W37 2026",
         "value": 0.2, "wow_delta": pd.NA},
    ])
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(
            lambda index: d._save_distribution_week_lock(
                lock_key="same", rows=rows.assign(value=index / 10), selected_week="W37 2026",
            ),
            range(4),
        ))
    restored = d._load_distribution_week_lock(lock_key="same")
    assert len(restored) == 1
    assert restored.iloc[0]["value"] in {0.0, 0.1, 0.2, 0.3}
    assert not list(d.DISTRIBUTION_LOCK_DIR.glob("*.staging"))


def test_file_lock_coordinates_separate_python_processes(tmp_path):
    counter = tmp_path / "counter.json"
    counter.write_text("0")
    code = """
import json, sys, time
from pathlib import Path
from file_persistence import atomic_write_text, file_lock
path = Path(sys.argv[1])
for _ in range(4):
    with file_lock(path.with_suffix('.lock')):
        value = json.loads(path.read_text())
        time.sleep(0.01)
        atomic_write_text(path, json.dumps(value + 1))
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-B", "-c", code, str(counter)],
            cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        for _ in range(3)
    ]
    try:
        for process in processes:
            output, error = process.communicate(timeout=30)
            assert process.returncode == 0, (output, error)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
    assert json.loads(counter.read_text()) == 12
    assert not list(tmp_path.glob("*.staging"))


def test_lock_clear_between_exists_and_read_is_a_cache_miss(monkeypatch):
    class DisappearingFile:
        def exists(self):
            return True

        def read_text(self, **kwargs):
            raise FileNotFoundError("cleared concurrently")

    monkeypatch.setattr(d, "_distribution_week_lock_path", lambda key: DisappearingFile())
    assert d._load_distribution_week_lock(lock_key="offline") is None
