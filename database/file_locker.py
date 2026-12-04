import asyncio
import threading
import weakref
from typing import Dict


class FileLocker:
    """
    Manages in-memory locks for atomic, concurrency-safe access across threads
    and per-event-loop async tasks (auto-cleaned when loops close).
    """

    def __init__(self):
        self._loop_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()
        self._fallback_async_locks: Dict[str, asyncio.Lock] = {}
        self._thread_locks: Dict[str, threading.Lock] = {}
        self._meta_lock = threading.Lock()

    def get_thread_lock(self, file_key: str) -> threading.Lock:
        with self._meta_lock:
            if file_key not in self._thread_locks:
                self._thread_locks[file_key] = threading.Lock()
            return self._thread_locks[file_key]

    def get_async_lock(self, file_key: str) -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        with self._meta_lock:
            if loop is None:
                if file_key not in self._fallback_async_locks:
                    self._fallback_async_locks[file_key] = asyncio.Lock()
                return self._fallback_async_locks[file_key]
            bucket = self._loop_locks.setdefault(loop, {})
            if file_key not in bucket:
                bucket[file_key] = asyncio.Lock()
            return bucket[file_key]


locker = FileLocker()
