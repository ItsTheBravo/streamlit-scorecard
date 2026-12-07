from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable

from msal import PublicClientApplication, SerializableTokenCache

from file_persistence import atomic_write_text, file_lock, merge_json_cache_changes

PBI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"
DEFAULT_CLIENT_ID = "1950a258-227b-4e31-a9cf-717495945fc2"
DEFAULT_TENANT_ID = "organizations"
# Each Windows user's own sign-in cache: the product owner's is where it always was (C:\Users\you\.pbi-auth); anyone
# else running the Scorecard Builder kit signs in once with its setup.
CACHE_FILE_PATH = Path.home() / ".pbi-auth" / "msal_cache.bin"
# A scorecard run takes up to about 10 minutes on one token, and MSAL returns a cached token until about 5 minutes
# before it expires (12 October 2026: W41 runs lost pages to "Access token has expired"), so a token with less than
# this left is refreshed silently with the cached refresh token.
MIN_TOKEN_LIFETIME_SECONDS = 20 * 60


def _normalize_scopes(scopes: Iterable[str] | None) -> list[str]:
    if scopes is None:
        return [PBI_SCOPE]
    normalized = [scope for scope in scopes if str(scope).strip()]
    if not normalized:
        raise RuntimeError("At least one scope is required for token acquisition.")
    return normalized


def _load_cache() -> SerializableTokenCache:
    cache = SerializableTokenCache()
    if CACHE_FILE_PATH.exists():
        serialized = CACHE_FILE_PATH.read_text(encoding="utf-8")
        if serialized.strip():
            try:
                cache.deserialize(serialized)
            except (ValueError, TypeError) as error:
                raise RuntimeError(
                    "The shared Power BI authentication cache is invalid. "
                    "It has not been overwritten; repair it before signing in again."
                ) from error
    return cache


def _persist_cache(cache: SerializableTokenCache) -> None:
    atomic_write_text(CACHE_FILE_PATH, cache.serialize())


def _seconds_left(result: dict[str, Any]) -> int:
    try:
        return int(result.get("expires_in", 0))
    except (TypeError, ValueError):
        return 0


def get_token(
    *,
    scopes: Iterable[str] | None = None,
    client_id: str = DEFAULT_CLIENT_ID,
    tenant_id: str = DEFAULT_TENANT_ID,
    allow_interactive: bool = True,
    message_handler: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    requested_scopes = _normalize_scopes(scopes)
    authority = f"https://login.microsoftonline.com/{tenant_id}"
    lock_path = CACHE_FILE_PATH.with_name(f"{CACHE_FILE_PATH.name}.lock")
    with file_lock(lock_path):
        token_cache = _load_cache()
        app = PublicClientApplication(
            client_id=client_id, authority=authority, token_cache=token_cache
        )
        for account in app.get_accounts():
            result = app.acquire_token_silent(scopes=requested_scopes, account=account)
            if result and "access_token" in result and _seconds_left(result) < MIN_TOKEN_LIFETIME_SECONDS:
                refreshed = app.acquire_token_silent(scopes=requested_scopes, account=account, force_refresh=True)
                if refreshed and "access_token" in refreshed:
                    result = refreshed
            if result and "access_token" in result:
                result["auth_source"] = "silent"
                if token_cache.has_state_changed:
                    _persist_cache(token_cache)
                return result
        if token_cache.has_state_changed:
            _persist_cache(token_cache)
        if not allow_interactive:
            raise RuntimeError(
                "Silent token acquisition failed (no valid cached account/token). "
                "Interactive sign-in is required."
            )
        before_interactive = token_cache.serialize()

    notify = message_handler or print
    notify("Silent Power BI token acquisition failed; interactive sign-in is required.")
    flow = app.initiate_device_flow(scopes=requested_scopes)
    if "user_code" not in flow:
        raise RuntimeError("Failed to initialize device code flow.")

    message = flow.get("message", "Complete device sign-in to continue.")
    notify(message)

    result = app.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        error_message = result.get("error_description") or result.get("error") or "Unknown auth error"
        raise RuntimeError(f"Authentication failed: {error_message}")

    result["auth_source"] = "device_code"
    with file_lock(lock_path):
        latest_cache = _load_cache()
        latest_cache.deserialize(
            merge_json_cache_changes(
                before_interactive, token_cache.serialize(), latest_cache.serialize()
            )
        )
        _persist_cache(latest_cache)
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Acquire a Power BI access token using shared cache persistence.")
    parser.add_argument("--tenant-id", default=DEFAULT_TENANT_ID)
    parser.add_argument("--client-id", default=DEFAULT_CLIENT_ID)
    parser.add_argument(
        "--no-interactive",
        action="store_true",
        help="Disable device-code fallback and require silent token acquisition.",
    )
    args = parser.parse_args()

    result = get_token(
        tenant_id=args.tenant_id,
        client_id=args.client_id,
        allow_interactive=not args.no_interactive,
    )
    print(f"auth_source={result.get('auth_source', 'unknown')}")
    print(f"cache_path={CACHE_FILE_PATH}")
