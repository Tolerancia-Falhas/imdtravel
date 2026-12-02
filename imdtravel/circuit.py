import math
from collections.abc import Callable
from time import monotonic
from typing import Literal

from .logging import log_event

CircuitState = Literal["closed", "open", "half_open"]

FLIGHT = "airlineshub.flight"
CONVERT = "exchange.convert"
SELL = "airlineshub.sell"
BONUS = "fidelity.bonus"
OPERATIONS = (FLIGHT, CONVERT, SELL, BONUS)


class CircuitOpenError(Exception):
    pass


class CircuitPermit:
    def __init__(self, breaker: "CircuitBreaker", *, probe: bool, cid: str | None) -> None:
        self._breaker = breaker
        self.probe = probe
        self._cid = cid
        self._settled = False

    def success(self) -> None:
        if not self._settled:
            self._settled = True
            self._breaker._on_success(self.probe, self._cid)

    def failure(self, reason: str | None = None) -> None:
        if not self._settled:
            self._settled = True
            self._breaker._on_failure(self.probe, self._cid, reason)

    def release(self) -> None:
        if not self._settled:
            self._settled = True
            if self.probe:
                self._breaker._on_failure(True, self._cid, "probe-cancelled")


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int,
        open_sec: float,
        clock_fn: Callable[[], float] | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold deve ser pelo menos 1")
        if not (math.isfinite(open_sec) and open_sec > 0):
            raise ValueError("open_sec deve ser finito e maior que zero")
        self.name = name
        self._threshold = failure_threshold
        self._open_sec = float(open_sec)
        self._clock = clock_fn or monotonic
        self._state: CircuitState = "closed"
        self._failures = 0
        self._opened_at = 0.0
        self._probe_in_flight = False

    @property
    def state(self) -> CircuitState:
        return self._state

    def acquire(self, cid: str | None = None) -> CircuitPermit | None:
        if self._state == "open":
            elapsed = self._clock() - self._opened_at
            if elapsed < self._open_sec:
                self._log("circuit.rejected", cid, state="open", retryInMs=round((self._open_sec - elapsed) * 1000))
                return None
            self._state = "half_open"
            self._probe_in_flight = False
            self._log("circuit.half_open", cid, openedForMs=round(elapsed * 1000))
        if self._state == "half_open":
            if self._probe_in_flight:
                self._log("circuit.rejected", cid, state="half_open")
                return None
            self._probe_in_flight = True
            return CircuitPermit(self, probe=True, cid=cid)
        return CircuitPermit(self, probe=False, cid=cid)

    def _on_success(self, probe: bool, cid: str | None) -> None:
        previous = self._state
        self._state = "closed"
        self._failures = 0
        self._probe_in_flight = False
        if previous != "closed":
            self._log("circuit.closed", cid, previous=previous, probe=probe)

    def _on_failure(self, probe: bool, cid: str | None, reason: str | None) -> None:
        if probe and self._state == "half_open":
            self._open(cid, reason)
            return
        if self._state != "closed":
            return
        self._failures += 1
        if self._failures >= self._threshold:
            self._open(cid, reason)

    def _open(self, cid: str | None, reason: str | None) -> None:
        previous = self._state
        self._state = "open"
        self._opened_at = self._clock()
        self._probe_in_flight = False
        self._log(
            "circuit.opened",
            cid,
            previous=previous,
            failures=self._failures,
            reason=reason,
            openSec=self._open_sec,
        )

    def _log(self, event: str, cid: str | None, **fields: object) -> None:
        log_event(cid=cid, event=event, ms=0, operation=self.name, **fields)


def build_circuits(*, failure_threshold: int, open_sec: float) -> dict[str, CircuitBreaker]:
    return {
        name: CircuitBreaker(name, failure_threshold=failure_threshold, open_sec=open_sec)
        for name in OPERATIONS
    }
