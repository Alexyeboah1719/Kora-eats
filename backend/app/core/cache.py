"""Tiny in-process TTL cache for expensive PUBLIC reads (catalog home, categories, vendor lists).

Single-process deployments get the full win; with several workers each keeps its own
short-lived copy — still a large DB reduction. Entries expire fast (30-60s) so vendor
menu/hour changes show up quickly. Only cache responses that are identical for every
anonymous caller — never cache per-user personalization.
"""
import threading
import time

_store: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()
_last_clean = 0.0


def get(key: str):
    with _lock:
        hit = _store.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        _store.pop(key, None)
        return None


def set_(key: str, value, ttl_seconds: float = 45.0) -> None:
    global _last_clean
    with _lock:
        _store[key] = (time.monotonic() + ttl_seconds, value)
        now = time.monotonic()
        if now - _last_clean > 300:                      # opportunistic sweep, at most every 5 min
            _last_clean = now
            for k in [k for k, (exp, _) in _store.items() if exp <= now]:
                del _store[k]


def invalidate(prefix: str = "") -> None:
    """Drop entries (optionally only those starting with `prefix`). Call after catalog writes."""
    with _lock:
        for k in [k for k in _store if k.startswith(prefix)]:
            del _store[k]
