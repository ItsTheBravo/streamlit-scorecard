from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


_thread_locks: dict[str, threading.Lock] = {}
_thread_locks_guard = threading.Lock()


@contextmanager
def file_lock(path: Path, *, timeout: float = 60.0) -> Iterator[None]:
    """Coordinate cache transactions across threads and dashboard processes."""
    key = os.path.normcase(str(path.resolve()))
    with _thread_locks_guard:
        thread_lock = _thread_locks.setdefault(key, threading.Lock())
    deadline = time.monotonic() + timeout
    if not thread_lock.acquire(timeout=max(0.0, timeout)):
        raise RuntimeError(f"Timed out waiting for cache lock {path.name}.")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as error:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(
                            f"Timed out waiting for cache lock {path.name}."
                        ) from error
                    time.sleep(0.05)
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        thread_lock.release()


def atomic_write_text(path: Path, value: str) -> None:
    """Publish a complete file using a unique sibling, never a shared staging name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.name}.{uuid.uuid4().hex}.staging")
    try:
        with staging.open("x", encoding="utf-8") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def merge_json_cache_changes(before: str, after: str, latest: str) -> str:
    """Apply one MSAL transaction's changes without losing a concurrent transaction."""
    original = json.loads(before)
    updated = json.loads(after)
    merged = json.loads(latest)
    for section in original.keys() | updated.keys():
        old_entries = original.get(section, {})
        new_entries = updated.get(section, {})
        if isinstance(old_entries, dict) and isinstance(new_entries, dict):
            target = merged.setdefault(section, {})
            for key in old_entries.keys() | new_entries.keys():
                if key not in new_entries:
                    if target.get(key) == old_entries[key]:
                        target.pop(key, None)
                elif key not in old_entries or new_entries[key] != old_entries[key]:
                    target[key] = new_entries[key]
        elif original.get(section) != updated.get(section):
            if section in updated:
                merged[section] = updated[section]
            else:
                merged.pop(section, None)
    return json.dumps(merged)
