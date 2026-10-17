"""Opt-in, read-only Kraken equity checkpoint cadence."""

import threading
from time import time_ns


class EquityCheckScheduler:
    INTERVAL_MS = 55 * 60_000
    RETRY_MS = 5 * 60_000

    def __init__(self, enabled_loader, last_observed_loader, run_check, poll_seconds=60):
        self.enabled_loader = enabled_loader
        self.last_observed_loader = last_observed_loader
        self.run_check = run_check
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._last_attempt_ms = None
        self._last_result = "No automatic check run yet."
        self._running = False

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()

    def tick(self, now_ms=None):
        now_ms = now_ms if now_ms is not None else time_ns() // 1_000_000
        if not self.enabled_loader():
            return False
        last_observed = self.last_observed_loader()
        if last_observed is not None and now_ms - last_observed < self.INTERVAL_MS:
            return False
        with self._lock:
            if self._running:
                return False
            if self._last_attempt_ms is not None and now_ms - self._last_attempt_ms < self.RETRY_MS:
                return False
            self._last_attempt_ms = now_ms
            self._running = True
        try:
            self.run_check()
        except Exception:
            with self._lock:
                self._last_result = "Automatic Kraken equity check failed; no checkpoint recorded."
        else:
            with self._lock:
                self._last_result = "Read-only Kraken equity checkpoint recorded."
        finally:
            with self._lock:
                self._running = False
        return True

    def status(self):
        with self._lock:
            return {
                "enabled": self.enabled_loader(),
                "last_attempt_ms": self._last_attempt_ms,
                "last_result": self._last_result,
                "running": self._running,
            }

    def _run(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                with self._lock:
                    self._last_result = "Automatic Kraken equity scheduler could not read settings."
            self._stop.wait(self.poll_seconds)
