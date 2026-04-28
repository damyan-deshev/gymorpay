from __future__ import annotations

import os
from pathlib import Path

import fcntl


class ProcessLockError(RuntimeError):
    pass


class ProcessLock:
    def __init__(self, lock_file: Path) -> None:
        self.lock_file = lock_file
        self._fd: int | None = None

    def acquire(self) -> None:
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise ProcessLockError(f"lock already held: {self.lock_file}") from exc

        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode("ascii", errors="ignore"))
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None
