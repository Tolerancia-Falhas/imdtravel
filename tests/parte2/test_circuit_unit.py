import asyncio
import io
import json
import logging
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from imdtravel.bonus import DEGRADATION_BONUS_PENDING
from imdtravel.circuit import CircuitBreaker
from imdtravel.config import Settings
from imdtravel.exchange import ExchangeRateCache
from imdtravel.flight import FlightPriceCache
from imdtravel.logging import JsonFormatter
from imdtravel.main import app
from imdtravel.sales import SalesStore


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class CircuitBreakerStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.breaker = CircuitBreaker("teste", failure_threshold=3, open_sec=5.0, clock_fn=self.clock)

    def fail_times(self, times: int) -> None:
        for _ in range(times):
            permit = self.breaker.acquire()
            self.assertIsNotNone(permit)
            permit.failure("erro")

    def test_opens_after_consecutive_failures_and_rejects(self) -> None:
        self.fail_times(2)
        self.assertEqual(self.breaker.state, "closed")
        self.fail_times(1)
        self.assertEqual(self.breaker.state, "open")
        self.assertIsNone(self.breaker.acquire())
        self.clock.now += 4.9
        self.assertIsNone(self.breaker.acquire())

    def test_success_resets_the_failure_count(self) -> None:
        self.fail_times(2)
        self.breaker.acquire().success()
        self.fail_times(2)
        self.assertEqual(self.breaker.state, "closed")

    def test_half_open_allows_a_single_probe_and_closes_on_success(self) -> None:
        self.fail_times(3)
        self.clock.now += 5.0
        probe = self.breaker.acquire()
        self.assertIsNotNone(probe)
        self.assertTrue(probe.probe)
        self.assertEqual(self.breaker.state, "half_open")
        self.assertIsNone(self.breaker.acquire())
        probe.success()
        self.assertEqual(self.breaker.state, "closed")
        permit = self.breaker.acquire()
        self.assertIsNotNone(permit)
        self.assertFalse(permit.probe)

    def test_failed_probe_reopens_and_restarts_the_interval(self) -> None:
        self.fail_times(3)
        self.clock.now += 5.0
        self.breaker.acquire().failure("ainda fora")
        self.assertEqual(self.breaker.state, "open")
        self.clock.now += 4.9
        self.assertIsNone(self.breaker.acquire())
        self.clock.now += 0.1
        self.assertIsNotNone(self.breaker.acquire())

    def test_cancelled_probe_reopens(self) -> None:
        self.fail_times(3)
        self.clock.now += 5.0
        self.breaker.acquire().release()
        self.assertEqual(self.breaker.state, "open")

    def test_released_call_while_closed_is_not_a_failure(self) -> None:
        self.fail_times(1)
        self.breaker.acquire().release()
        self.fail_times(1)
        self.assertEqual(self.breaker.state, "closed")
        self.fail_times(1)
        self.assertEqual(self.breaker.state, "open")

    def test_late_failure_while_open_does_not_extend_the_interval(self) -> None:
        early = self.breaker.acquire()
        self.fail_times(3)
        self.clock.now += 4.0
        early.failure("chegou atrasada")
        self.clock.now += 1.0
        self.assertIsNotNone(self.breaker.acquire())

    def test_settled_permit_ignores_later_calls(self) -> None:
        permit = self.breaker.acquire()
        permit.success()
        permit.failure("ignorada")
        permit.release()
        self.fail_times(2)
        self.assertEqual(self.breaker.state, "closed")


class CircuitInPurchaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_settings = app.state.settings
        self.seats = 20
        self.sell_calls = 0
        self.bonus_posts = 0
        self.sell_mode = "ok"
        self.fidelity_mode = "ok"
        self.credits: list[str] = []
        self.log_buffer = io.StringIO()
        self.log_handler = logging.StreamHandler(self.log_buffer)
        self.log_handler.setFormatter(JsonFormatter())
        logging.getLogger("imdtravel").addHandler(self.log_handler)

    def tearDown(self) -> None:
        logging.getLogger("imdtravel").removeHandler(self.log_handler)
        app.state.settings = self._orig_settings
        self._tmpdir.cleanup()

    def _transport(self) -> httpx.MockTransport:
        async def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/flight":
                return httpx.Response(200, json={"priceUSD": 469.50, "seatsAvailable": self.seats})
            if path == "/convert":
                return httpx.Response(200, json={"rate": 5.50, "asOf": "2026-12-01T14:00:00Z"})
            if path == "/sell":
                self.sell_calls += 1
                self.seats -= 1
                if self.sell_mode == "omission":
                    raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
                return httpx.Response(201, json={"transactionId": f"tx-{self.sell_calls}"})
            if path == "/bonus":
                self.bonus_posts += 1
                if self.fidelity_mode == "down":
                    raise httpx.ConnectError("Connection refused", request=request)
                self.credits.append(request.headers["X-Correlation-Id"])
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    def _client(self) -> TestClient:
        app.state.settings = Settings(
            airlineshub_url="http://airlineshub.test",
            exchange_url="http://exchange.test",
            fidelity_url="http://fidelity.test",
            sales_dir=Path(self._tmpdir.name),
            sell_timeout_ms=250,
            bonus_timeout_ms=300,
            bonus_retry_interval_sec=3600.0,
            circuit_failure_threshold=3,
            circuit_open_sec=0.5,
        )
        return TestClient(app)

    def _prepare(self) -> None:
        app.state.dependency_client = httpx.AsyncClient(transport=self._transport())
        app.state.exchange_cache = ExchangeRateCache(
            max_age_sec=60.0,
            now_fn=lambda: datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        app.state.flight_cache = FlightPriceCache(max_age_sec=300.0)

    def _buy(self, client: TestClient, cid: str) -> tuple[httpx.Response, float]:
        started = time.monotonic()
        response = client.post(
            "/buyTicket",
            json={"flight": "IMD200", "day": "2026-12-05", "user": "ana"},
            headers={"X-Correlation-Id": cid},
        )
        return response, time.monotonic() - started

    def _events(self, cid: str | None = None, event: str | None = None) -> list[dict[str, object]]:
        found = []
        for line in self.log_buffer.getvalue().splitlines():
            if not line.startswith("{"):
                continue
            item = json.loads(line)
            if (cid is None or item.get("cid") == cid) and (event is None or item.get("event") == event):
                found.append(item)
        return found

    def test_sell_circuit_fails_fast_without_consuming_seats_and_recovers(self) -> None:
        with self._client() as client:
            self._prepare()
            self.sell_mode = "omission"
            for i in range(1, 4):
                response, _ = self._buy(client, f"unit-cb-sell-{i}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "unknown")
            self.assertEqual(self.sell_calls, 3)
            opened = self._events(event="circuit.opened")
            self.assertEqual([e["operation"] for e in opened], ["airlineshub.sell"])

            seats_before = self.seats
            response, elapsed = self._buy(client, "unit-cb-sell-4")
            self.assertEqual(response.status_code, 500)
            self.assertEqual(response.json()["error"], "sell-unavailable")
            self.assertEqual(self.sell_calls, 3)
            self.assertEqual(self.seats, seats_before)
            self.assertLess(elapsed, 0.2)
            rejected = self._events("unit-cb-sell-4", "circuit.rejected")
            self.assertEqual(rejected[0]["operation"], "airlineshub.sell")

            time.sleep(0.6)
            self.sell_mode = "ok"
            response, _ = self._buy(client, "unit-cb-sell-5")
            self.assertEqual(response.status_code, 201)
            self.assertIs(response.json()["degraded"], False)
            self.assertEqual(self.sell_calls, 4)
            events = [e["event"] for e in self._events("unit-cb-sell-5")]
            self.assertIn("circuit.half_open", events)
            self.assertIn("circuit.closed", events)

    def test_bonus_circuit_skips_fidelity_and_worker_delivers_after_recovery(self) -> None:
        with self._client() as client:
            self._prepare()
            self.fidelity_mode = "down"
            for i in range(1, 5):
                response, _ = self._buy(client, f"unit-cb-bonus-{i}")
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()["degradations"], [DEGRADATION_BONUS_PENDING])
            self.assertEqual(self.bonus_posts, 3)
            rejected = self._events("unit-cb-bonus-4", "circuit.rejected")
            self.assertEqual(rejected[0]["operation"], "fidelity.bonus")

            store = SalesStore(Path(self._tmpdir.name) / "sales.sqlite3")
            pending = store.pending_bonuses()
            self.assertEqual(len(pending), 4)
            self.assertFalse(any(p.uncertain for p in pending))

            dispatcher = app.state.bonus_dispatcher

            async def run_worker() -> int:
                async with httpx.AsyncClient(transport=self._transport()) as worker_client:
                    return await dispatcher.deliver_pending(worker_client)

            self.assertEqual(asyncio.run(run_worker()), 0)
            self.assertEqual(self.bonus_posts, 3)

            time.sleep(0.6)
            self.fidelity_mode = "ok"
            self.assertEqual(asyncio.run(run_worker()), 4)
            self.assertEqual(sorted(self.credits), [f"unit-cb-bonus-{i}" for i in range(1, 5)])
            self.assertEqual(store.pending_bonuses(), [])


if __name__ == "__main__":
    unittest.main()
