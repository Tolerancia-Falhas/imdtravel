import asyncio
import io
import json
import logging
import sqlite3
import tempfile
import unittest
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic

import httpx
from fastapi.testclient import TestClient

from imdtravel.bonus import DEGRADATION_BONUS_PENDING, BonusDispatcher
from imdtravel.circuit import BONUS, CircuitBreaker
from imdtravel.config import Settings
from imdtravel.exchange import ExchangeRateCache
from imdtravel.flight import FlightPriceCache
from imdtravel.logging import JsonFormatter
from imdtravel.main import app, call_dependency
from imdtravel.sales import Sale, SalesStore


class FakeFidelity:
    def __init__(self) -> None:
        self.mode = "ok"
        self.entries: dict[str, list[dict[str, object]]] = {}
        self.bonus_posts = 0
        self.points_gets = 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/bonus":
            self.bonus_posts += 1
            if self.mode == "down":
                raise httpx.ConnectError("Connection refused", request=request)
            body = json.loads(request.content)
            entry = {"bonus": body["bonus"], "cid": request.headers.get("X-Correlation-Id")}
            if self.mode == "crash":
                raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)
            self.entries.setdefault(body["user"], []).append(entry)
            if self.mode == "lost":
                raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/points":
            self.points_gets += 1
            if self.mode == "down":
                raise httpx.ConnectError("Connection refused", request=request)
            user = request.url.params["user"]
            entries = self.entries.get(user, [])
            return httpx.Response(
                200,
                json={"user": user, "totalPoints": sum(e["bonus"] for e in entries), "entries": entries},
            )
        return httpx.Response(404)

    def credits(self, user: str, cid: str) -> int:
        return sum(1 for e in self.entries.get(user, []) if e["cid"] == cid)


class BonusTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "sales.sqlite3"
        self._orig_settings = app.state.settings
        self.fidelity = FakeFidelity()
        self.seats = 20
        self.tx_counter = 0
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
                self.seats -= 1
                self.tx_counter += 1
                return httpx.Response(201, json={"transactionId": f"tx-{self.tx_counter}"})
            return await self.fidelity.handle(request)

        return httpx.MockTransport(handler)

    def _client(self) -> TestClient:
        app.state.settings = Settings(
            airlineshub_url="http://airlineshub.test",
            exchange_url="http://exchange.test",
            fidelity_url="http://fidelity.test",
            sales_dir=Path(self._tmpdir.name),
            flight_timeout_ms=200,
            sell_timeout_ms=250,
            bonus_timeout_ms=300,
            bonus_retry_interval_sec=3600.0,
        )
        return TestClient(app)

    def _prepare(self) -> None:
        app.state.dependency_client = httpx.AsyncClient(transport=self._transport())
        app.state.exchange_cache = ExchangeRateCache(
            max_age_sec=60.0,
            now_fn=lambda: datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC),
        )
        app.state.flight_cache = FlightPriceCache(max_age_sec=300.0)

    def _buy(self, client: TestClient, cid: str, user: str) -> httpx.Response:
        return client.post(
            "/buyTicket",
            json={"flight": "IMD200", "day": "2026-12-05", "user": user},
            headers={"X-Correlation-Id": cid},
        )

    def _restarted_worker(self) -> tuple[SalesStore, BonusDispatcher]:
        store = SalesStore(self.db_path)
        store.initialize()
        dispatcher = BonusDispatcher(
            store=store,
            fidelity_url="http://fidelity.test",
            timeout_sec=0.3,
            retry_interval_sec=3600.0,
            breaker=CircuitBreaker(BONUS, failure_threshold=3, open_sec=5.0),
            call=call_dependency,
        )
        return store, dispatcher

    def _run_worker(self, dispatcher: BonusDispatcher) -> int:
        async def run() -> int:
            async with httpx.AsyncClient(transport=self._transport()) as client:
                return await dispatcher.deliver_pending(client)

        return asyncio.run(run())

    def _events(self, cid: str) -> list[str]:
        return [
            json.loads(line)["event"]
            for line in self.log_buffer.getvalue().splitlines()
            if line.startswith("{") and json.loads(line).get("cid") == cid
        ]

    def test_healthy_fidelity_credits_once_without_degradation(self) -> None:
        with self._client() as client:
            self._prepare()
            response = self._buy(client, "unit-bonus-ok", "ana")
            self.assertEqual(response.status_code, 201)
            self.assertIs(response.json()["degraded"], False)
            self.assertEqual(response.json()["degradations"], [])
            self.assertEqual(len(client.get("/sales").json()), 1)
        self.assertEqual(self.fidelity.credits("ana", "unit-bonus-ok"), 1)
        store, _ = self._restarted_worker()
        self.assertEqual(store.pending_bonuses(), [])

    def test_fidelity_down_returns_201_and_worker_delivers_after_restart(self) -> None:
        self.fidelity.mode = "down"
        with self._client() as client:
            self._prepare()
            response = self._buy(client, "unit-bonus-down", "bia")
            self.assertEqual(response.status_code, 201)
            body = response.json()
            self.assertIs(body["degraded"], True)
            self.assertEqual(body["degradations"], [DEGRADATION_BONUS_PENDING])
            self.assertEqual(body["bonus"], 469)
            sales = client.get("/sales").json()
            self.assertEqual([s["correlationId"] for s in sales], ["unit-bonus-down"])
        self.assertIn("bonus.pending", self._events("unit-bonus-down"))

        store, dispatcher = self._restarted_worker()
        pending = store.pending_bonuses()
        self.assertEqual(len(pending), 1)
        self.assertFalse(pending[0].uncertain)

        self.assertEqual(self._run_worker(dispatcher), 0)
        self.assertEqual(len(store.pending_bonuses()), 1)

        self.fidelity.mode = "ok"
        gets_before = self.fidelity.points_gets
        self.assertEqual(self._run_worker(dispatcher), 1)
        self.assertEqual(self.fidelity.points_gets, gets_before)
        self.assertEqual(self.fidelity.credits("bia", "unit-bonus-down"), 1)
        self.assertEqual(store.pending_bonuses(), [])
        self.assertEqual(self._run_worker(dispatcher), 0)
        self.assertEqual(self.fidelity.credits("bia", "unit-bonus-down"), 1)

    def test_lost_response_is_reconciled_without_second_credit(self) -> None:
        self.fidelity.mode = "lost"
        with self._client() as client:
            self._prepare()
            response = self._buy(client, "unit-bonus-lost", "caio")
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()["degradations"], [DEGRADATION_BONUS_PENDING])
        self.assertEqual(self.fidelity.credits("caio", "unit-bonus-lost"), 1)

        store, dispatcher = self._restarted_worker()
        self.assertTrue(store.pending_bonuses()[0].uncertain)
        self.fidelity.mode = "ok"
        posts_before = self.fidelity.bonus_posts
        self.assertEqual(self._run_worker(dispatcher), 1)
        self.assertEqual(self.fidelity.bonus_posts, posts_before)
        self.assertEqual(self.fidelity.credits("caio", "unit-bonus-lost"), 1)
        self.assertEqual(store.pending_bonuses(), [])
        self.assertIn("bonus.reconciled", self._events("unit-bonus-lost"))

    def test_uncertain_attempt_without_credit_is_resent_once(self) -> None:
        self.fidelity.mode = "crash"
        with self._client() as client:
            self._prepare()
            response = self._buy(client, "unit-bonus-crash", "davi")
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()["degradations"], [DEGRADATION_BONUS_PENDING])
        self.assertEqual(self.fidelity.credits("davi", "unit-bonus-crash"), 0)

        store, dispatcher = self._restarted_worker()
        self.fidelity.mode = "ok"
        self.assertEqual(self._run_worker(dispatcher), 0)
        self.assertEqual(self.fidelity.credits("davi", "unit-bonus-crash"), 0)
        self.assertIn("bonus.check_deferred", self._events("unit-bonus-crash"))
        self.assertEqual(self._run_worker(dispatcher), 1)
        self.assertEqual(self._run_worker(dispatcher), 0)
        self.assertEqual(self.fidelity.credits("davi", "unit-bonus-crash"), 1)
        self.assertEqual(store.pending_bonuses(), [])

    def test_credit_that_arrives_late_is_found_on_second_check(self) -> None:
        self.fidelity.mode = "crash"
        with self._client() as client:
            self._prepare()
            self.assertEqual(self._buy(client, "unit-bonus-late", "gil").status_code, 201)

        store, dispatcher = self._restarted_worker()
        self.fidelity.mode = "ok"
        self.assertEqual(self._run_worker(dispatcher), 0)
        self.fidelity.entries.setdefault("gil", []).append({"bonus": 469, "cid": "unit-bonus-late"})
        posts_before = self.fidelity.bonus_posts
        self.assertEqual(self._run_worker(dispatcher), 1)
        self.assertEqual(self.fidelity.bonus_posts, posts_before)
        self.assertEqual(self.fidelity.credits("gil", "unit-bonus-late"), 1)
        self.assertEqual(store.pending_bonuses(), [])

    def test_fidelity_failure_restarts_the_double_check(self) -> None:
        self.fidelity.mode = "crash"
        with self._client() as client:
            self._prepare()
            self.assertEqual(self._buy(client, "unit-bonus-flap", "hugo").status_code, 201)

        store, dispatcher = self._restarted_worker()
        self.fidelity.mode = "ok"
        self.assertEqual(self._run_worker(dispatcher), 0)
        self.fidelity.mode = "down"
        self.assertEqual(self._run_worker(dispatcher), 0)
        self.fidelity.mode = "ok"
        self.assertEqual(self._run_worker(dispatcher), 0)
        self.assertEqual(self.fidelity.credits("hugo", "unit-bonus-flap"), 0)
        self.assertEqual(self._run_worker(dispatcher), 1)
        self.assertEqual(self.fidelity.credits("hugo", "unit-bonus-flap"), 1)

    def test_reused_correlation_id_counts_each_sale(self) -> None:
        self.fidelity.mode = "lost"
        with self._client() as client:
            self._prepare()
            self.assertEqual(self._buy(client, "unit-bonus-same", "eva").status_code, 201)
            self.fidelity.mode = "crash"
            self.assertEqual(self._buy(client, "unit-bonus-same", "eva").status_code, 201)
        self.assertEqual(self.fidelity.credits("eva", "unit-bonus-same"), 1)

        store, dispatcher = self._restarted_worker()
        self.fidelity.mode = "ok"
        self.assertEqual(self._run_worker(dispatcher), 1)
        self.assertEqual(self.fidelity.credits("eva", "unit-bonus-same"), 1)
        self.assertEqual(self._run_worker(dispatcher), 1)
        self.assertEqual(self.fidelity.credits("eva", "unit-bonus-same"), 2)
        self.assertEqual(store.pending_bonuses(), [])

    def test_sale_and_bonus_are_written_in_one_transaction(self) -> None:
        store = SalesStore(self.db_path)
        store.initialize()
        sale = Sale(
            correlation_id="unit-bonus-tx",
            transaction_id="tx-repetido",
            flight="IMD200",
            day=date(2026, 12, 5),
            user="fabi",
            value_usd=Decimal("469.50"),
            value_brl=Decimal("2582.25"),
        )
        store.record(sale, bonus=469, deadline=monotonic() + 5)
        with self.assertRaises(sqlite3.IntegrityError):
            store.record(sale, bonus=469, deadline=monotonic() + 5)
        self.assertEqual(len(store.list_sales()), 1)
        self.assertEqual(len(store.pending_bonuses()), 1)


if __name__ == "__main__":
    unittest.main()
