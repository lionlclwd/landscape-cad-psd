"""Small cross-process helpers for shared landscape render caches."""

from __future__ import annotations

import errno
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


@contextmanager
def cache_lock(lock_path: Path, *, timeout_s: float = 600.0) -> Iterator[None]:
    """The OS releases the file lock even if the builder exits during publication."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_s
    with lock_path.open("a+b") as stream:
        stream.seek(0)
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for cache lock: {lock_path}") from error
                time.sleep(0.05)
        yield


def cached_result(entry: Path, load, build):
    """Return (value, hit), with only one cold builder for a particular key."""
    def lookup():
        try:
            return load()
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return None

    result = lookup()
    if result is not None:
        return result, True
    with cache_lock(entry.with_name(entry.name + ".lock")):
        result = lookup()
        if result is not None:
            return result, True
        return build(), False


def atomic_json_write(path: Path, value: Any) -> None:
    """Write JSON through the same-directory temp file and atomic replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
        os.replace(name, path)
    except Exception:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise
