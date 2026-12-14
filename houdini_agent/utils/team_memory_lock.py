"""Cross-process writer ordering on the shared Team Memory filesystem."""

import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def publication_lock(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.with_name(target.name + ".lock").open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield