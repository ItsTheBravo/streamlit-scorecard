"""Regression (12 October 2026): the W41 runs (about 9 minutes on one token) lost pages to "Access token has expired",
because MSAL returns a cached token until about 5 minutes before it expires. A token with too little left is refreshed
silently (cached refresh token, no sign-in)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth


class _FakeApp:
    calls: list[bool] = []
    seconds_left = 0

    def __init__(self, client_id, authority, token_cache) -> None:
        pass

    def get_accounts(self):
        return [{"username": "analyst"}]

    def acquire_token_silent(self, scopes, account, force_refresh=False):
        _FakeApp.calls.append(force_refresh)
        if force_refresh:
            return {"access_token": "refreshed", "expires_in": 3599}
        return {"access_token": "cached", "expires_in": _FakeApp.seconds_left}

    def initiate_device_flow(self, scopes):  # never reached: these tests forbid interactive sign-in
        raise AssertionError("no device-code flow expected")


def test_a_cached_token_close_to_expiry_is_refreshed_silently(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(auth, "CACHE_FILE_PATH", tmp_path / "msal_cache.bin")
    monkeypatch.setattr(auth, "PublicClientApplication", _FakeApp)
    _FakeApp.calls, _FakeApp.seconds_left = [], 6 * 60
    assert auth.get_token(allow_interactive=False)["access_token"] == "refreshed"
    assert _FakeApp.calls == [False, True]
    _FakeApp.calls, _FakeApp.seconds_left = [], 50 * 60
    assert auth.get_token(allow_interactive=False)["access_token"] == "cached"
    assert _FakeApp.calls == [False]
