"""Background thread that runs the desk's cycles, with a lease so only one process trades."""
from __future__ import annotations

import logging
import threading
import time
import uuid

from .engine import Desk
from .markets import MARKETS

log = logging.getLogger("trabot.stocks")
INTERVAL = 15.0
LEASE_SECONDS = 90.0  # also the longest wait after a crash before a restart takes over


class Runner:
    def __init__(self, desk: Desk, interval: float = INTERVAL):
        self.desk, self.interval, self.owner = desk, interval, uuid.uuid4().hex
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def acquire(self) -> bool:
        """Take or renew the lease. False while another live process holds it."""
        with self.desk.store.tx():
            lease = self.desk.store.get("lease")
            if lease and lease["owner"] != self.owner and lease["until"] > time.time():
                return False
            self.desk.store.put("lease", {"owner": self.owner, "until": time.time() + LEASE_SECONDS})
            return True

    def start(self) -> None:
        if not self._thread or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="stocks-desk", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
        with self.desk.store.tx():
            if (self.desk.store.get("lease") or {}).get("owner") == self.owner:
                self.desk.store.put("lease", None)

    def _run(self) -> None:
        while not self._stop.is_set():
            for code in MARKETS:
                try:
                    if self.acquire():
                        self.desk.cycle(code)
                except Exception:
                    log.exception("Stock desk cycle failed for %s", code)
            self._stop.wait(self.interval)
