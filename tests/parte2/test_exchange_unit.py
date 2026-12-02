"""Testes unitários e de componente para validação e cache de câmbio (Etapa 4 — P2 e P6)."""

import io
import json
import logging
import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from imdtravel.circuit import build_circuits
from imdtravel.config import Settings
from imdtravel.exchange import (
    DEGRADATION_EXCHANGE_CACHE,
    ExchangeQuote,
    ExchangeRateCache,
    InvalidExchangeResponse,
    parse_exchange_json,
    validate_exchange_payload,
)
from imdtravel.logging import JsonFormatter
from imdtravel.main import app


class ExchangeValidationTests(unittest.TestCase):
    MIN_RATE = Decimal("5.0")
    MAX_RATE = Decimal("6.0")
    VALID_AS_OF = "2026-12-01T13:00:00Z"

    def test_accepts_valid_boundary_and_interior_rates(self) -> None:
        for raw_json, expected in [
            (f'{{"rate": 5, "asOf": "{self.VALID_AS_OF}"}}', Decimal("5")),
            (f'{{"rate": 5.0, "asOf": "{self.VALID_AS_OF}"}}', Decimal("5.0")),
            (f'{{"rate": 5.52, "asOf": "2026-12-01T10:00:00.123-03:00"}}', Decimal("5.52")),
            (f'{{"rate": 6.0, "asOf": "{self.VALID_AS_OF}"}}', Decimal("6.0")),
            (f'{{"rate": 6, "asOf": "{self.VALID_AS_OF}"}}', Decimal("6")),
        ]:
            payload = parse_exchange_json(raw_json)
            quote = validate_exchange_payload(
                payload,
                min_rate=self.MIN_RATE,
                max_rate=self.MAX_RATE,
            )
            self.assertEqual(quote.rate, expected)
            self.assertEqual(quote.as_of_dt.tzinfo, UTC)

    def test_rejects_invalid_rates(self) -> None:
        invalid_payloads = [
            ("null", {"rate": None, "asOf": self.VALID_AS_OF}, "rate-not-numeric"),
            ("bool-true", {"rate": True, "asOf": self.VALID_AS_OF}, "rate-not-numeric"),
            ("bool-false", {"rate": False, "asOf": self.VALID_AS_OF}, "rate-not-numeric"),
            ("string-non-numeric", {"rate": "abc", "asOf": self.VALID_AS_OF}, "rate-not-numeric"),
            ("string-empty", {"rate": "", "asOf": self.VALID_AS_OF}, "rate-not-numeric"),
            ("string-numeric", {"rate": "5.5", "asOf": self.VALID_AS_OF}, "rate-not-numeric"),
            ("nan-float", {"rate": float("nan"), "asOf": self.VALID_AS_OF}, "rate-not-finite"),
            ("inf-float", {"rate": float("inf"), "asOf": self.VALID_AS_OF}, "rate-not-finite"),
            ("neg-inf-float", {"rate": float("-inf"), "asOf": self.VALID_AS_OF}, "rate-not-finite"),
            ("nan-decimal", {"rate": Decimal("NaN"), "asOf": self.VALID_AS_OF}, "rate-not-finite"),
            ("snan-decimal", {"rate": Decimal("sNaN"), "asOf": self.VALID_AS_OF}, "rate-not-finite"),
            ("inf-decimal", {"rate": Decimal("Infinity"), "asOf": self.VALID_AS_OF}, "rate-not-finite"),
            ("zero", {"rate": 0, "asOf": self.VALID_AS_OF}, "rate-out-of-range"),
            ("negative", {"rate": Decimal("-5.5"), "asOf": self.VALID_AS_OF}, "rate-out-of-range"),
            ("below-min", {"rate": Decimal("4.9999"), "asOf": self.VALID_AS_OF}, "rate-out-of-range"),
            ("above-max", {"rate": Decimal("6.0001"), "asOf": self.VALID_AS_OF}, "rate-out-of-range"),
            ("absurd", {"rate": 54838000, "asOf": self.VALID_AS_OF}, "rate-out-of-range"),
            ("missing-rate", {"asOf": self.VALID_AS_OF}, "rate-missing"),
            ("non-object", [5.5, self.VALID_AS_OF], "invalid-payload"),
        ]
        for label, payload, expected_reason in invalid_payloads:
            with self.subTest(label=label):
                with self.assertRaises(InvalidExchangeResponse) as ctx:
                    validate_exchange_payload(
                        payload,
                        min_rate=self.MIN_RATE,
                        max_rate=self.MAX_RATE,
                    )
                self.assertEqual(ctx.exception.reason, expected_reason)

    def test_rejects_non_finite_json_constants_and_malformed_json(self) -> None:
        for raw, expected_reason in [
            ('{"rate": NaN, "asOf": "2026-12-01T13:00:00Z"}', "rate-not-finite"),
            ('{"rate": Infinity, "asOf": "2026-12-01T13:00:00Z"}', "rate-not-finite"),
            ('{"rate": -Infinity, "asOf": "2026-12-01T13:00:00Z"}', "rate-not-finite"),
            ('{malformado', "invalid-json"),
        ]:
            with self.subTest(raw=raw):
                with self.assertRaises(InvalidExchangeResponse) as ctx:
                    parse_exchange_json(raw)
                self.assertEqual(ctx.exception.reason, expected_reason)

    def test_rejects_invalid_as_of(self) -> None:
        for bad_as_of in [
            None,
            12345,
            "",
            "   ",
            " 2026-12-01T13:00:00Z ",
            "2026-12-01",
            "2026-12-01T13:00:00",
            "2026-13-40T99:00:00Z",
            "not-a-date",
        ]:
            with self.subTest(bad_as_of=bad_as_of):
                with self.assertRaises(InvalidExchangeResponse) as ctx:
                    validate_exchange_payload(
                        {"rate": Decimal("5.5"), "asOf": bad_as_of},
                        min_rate=self.MIN_RATE,
                        max_rate=self.MAX_RATE,
                    )
                self.assertEqual(ctx.exception.reason, "asof-invalid")


class ExchangeCacheTests(unittest.TestCase):
    def test_cache_empty_hit_expired_and_monotonic_update(self) -> None:
        base = datetime(2026, 12, 1, 13, 0, 0, tzinfo=UTC)
        now = base
        cache = ExchangeRateCache(max_age_sec=60, now_fn=lambda: now)

        self.assertEqual(cache.get_usable().status, "empty")

        older = ExchangeQuote(rate=Decimal("5.40"), as_of="2026-12-01T12:59:50Z", as_of_dt=base - timedelta(seconds=10))
        newer = ExchangeQuote(rate=Decimal("5.55"), as_of="2026-12-01T13:00:00Z", as_of_dt=base)
        cache.update(newer)
        cache.update(older)  # não deve sobrescrever cotação mais nova

        now = base + timedelta(seconds=30)
        hit = cache.get_usable()
        self.assertEqual(hit.status, "hit")
        self.assertEqual(hit.quote, newer)
        self.assertEqual(hit.age_sec, 30.0)

        now = base + timedelta(seconds=61)
        expired = cache.get_usable()
        self.assertEqual(expired.status, "expired")
        self.assertEqual(expired.quote, newer)
        self.assertEqual(expired.age_sec, 61.0)

    def test_cache_thread_safety(self) -> None:
        base = datetime(2026, 12, 1, 13, 0, 0, tzinfo=UTC)
        cache = ExchangeRateCache(max_age_sec=120, now_fn=lambda: base + timedelta(seconds=60))
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                for step in range(50):
                    dt = base + timedelta(seconds=step)
                    cache.update(
                        ExchangeQuote(
                            rate=Decimal("5.50"),
                            as_of=dt.isoformat().replace("+00:00", "Z"),
                            as_of_dt=dt,
                        )
                    )
                    res = cache.get_usable()
                    if res.status != "hit" or res.quote is None:
                        raise AssertionError(f"worker {idx}: esperado hit, obtido {res}")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])


class BuyTicketExchangeFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_settings = app.state.settings
        self.seats = 20
        self.sell_calls = 0
        self.bonus_calls = 0
        self.exchange_mode: str = "valid"
        self.exchange_payload: dict[str, object] | str = {}
        self.clock = datetime(2026, 12, 1, 13, 0, 0, tzinfo=UTC)

        self.log_buffer = io.StringIO()
        self.log_handler = logging.StreamHandler(self.log_buffer)
        self.log_handler.setFormatter(JsonFormatter())
        self.logger = logging.getLogger("imdtravel")
        self.logger.addHandler(self.log_handler)

    def tearDown(self) -> None:
        self.logger.removeHandler(self.log_handler)
        app.state.settings = self._orig_settings
        self._tmpdir.cleanup()

    def _make_transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/flight":
                return httpx.Response(200, json={"priceUSD": 400.00, "seatsAvailable": self.seats})
            if path == "/convert":
                if self.exchange_mode == "valid":
                    return httpx.Response(
                        200,
                        json={
                            "rate": 5.50,
                            "asOf": self.clock.isoformat().replace("+00:00", "Z"),
                        },
                    )
                if self.exchange_mode == "raw":
                    return httpx.Response(200, text=str(self.exchange_payload))
                if self.exchange_mode == "json":
                    return httpx.Response(200, json=self.exchange_payload)
                if self.exchange_mode == "http500":
                    return httpx.Response(500, json={"error": "boom"})
                if self.exchange_mode == "connect_error":
                    raise httpx.ConnectError("connection refused", request=request)
            if path == "/sell":
                self.sell_calls += 1
                self.seats -= 1
                return httpx.Response(201, json={"transactionId": f"tx-{self.sell_calls}"})
            if path == "/bonus":
                self.bonus_calls += 1
                return httpx.Response(201, json={"ok": True})
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    def _events_for(self, cid: str) -> list[dict[str, object]]:
        events = []
        for line in self.log_buffer.getvalue().splitlines():
            if not line.startswith("{"):
                continue
            item = json.loads(line)
            if item.get("cid") == cid:
                events.append(item)
        return events

    def _run_client(self, max_age_sec: float = 60.0):
        app.state.settings = Settings(
            airlineshub_url="http://airlineshub.test",
            exchange_url="http://exchange.test",
            fidelity_url="http://fidelity.test",
            sales_dir=Path(self._tmpdir.name),
            purchase_timeout_ms=5000,
            purchase_response_margin_ms=250,
            exchange_rate_min=Decimal("5.0"),
            exchange_rate_max=Decimal("6.0"),
            exchange_cache_max_age_sec=max_age_sec,
        )
        return TestClient(app)

    def test_scenarios_a_b_c_d(self) -> None:
        # (c) Taxa inválida com cache vazio: nenhum assento consumido, nada em /sales
        with self._run_client(max_age_sec=30.0) as client:
            app.state.dependency_client = httpx.AsyncClient(transport=self._make_transport())
            app.state.exchange_cache = ExchangeRateCache(max_age_sec=30.0, now_fn=lambda: self.clock)

            for idx, (mode, payload) in enumerate([
                ("json", {"rate": 0, "asOf": "2026-12-01T13:00:00Z"}),
                ("json", {"rate": -5.5, "asOf": "2026-12-01T13:00:00Z"}),
                ("json", {"rate": "abc", "asOf": "2026-12-01T13:00:00Z"}),
                ("json", {"rate": None, "asOf": "2026-12-01T13:00:00Z"}),
                ("json", {"rate": True, "asOf": "2026-12-01T13:00:00Z"}),
                ("json", {"rate": 54838000, "asOf": "2026-12-01T13:00:00Z"}),
                ("raw", '{"rate": NaN, "asOf": "2026-12-01T13:00:00Z"}'),
                ("json", {"rate": 5.5, "asOf": "data-invalida"}),
            ]):
                app.state.circuits = build_circuits(failure_threshold=3, open_sec=5.0)
                self.exchange_mode = mode
                self.exchange_payload = payload
                cid = f"unit-empty-{idx}"
                resp = client.post(
                    "/buyTicket",
                    json={"flight": "IMD200", "day": "2026-12-05", "user": "ana"},
                    headers={"X-Correlation-Id": cid},
                )
                self.assertEqual(resp.status_code, 500)
                self.assertEqual(
                    resp.json(),
                    {"error": "exchange-rate-unavailable", "degraded": False, "degradations": []},
                )
                events = {e["event"]: e for e in self._events_for(cid)}
                self.assertIn("exchange.invalid_rate", events)
                self.assertIn("exchange.cache_unavailable", events)
                self.assertEqual(events["exchange.cache_unavailable"]["cacheStatus"], "empty")

            self.assertEqual(self.sell_calls, 0)
            self.assertEqual(self.bonus_calls, 0)
            self.assertEqual(self.seats, 20)
            self.assertEqual(client.get("/sales").json(), [])

            # (a) Taxa válida: 201, sem degradação, popula cache
            self.exchange_mode = "valid"
            cid_a = "unit-valid-a"
            resp_a = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "ana"},
                headers={"X-Correlation-Id": cid_a},
            )
            self.assertEqual(resp_a.status_code, 201)
            body_a = resp_a.json()
            self.assertEqual(body_a["rate"], 5.5)
            self.assertEqual(body_a["valueBRL"], 2200.0)
            self.assertIs(body_a["degraded"], False)
            self.assertEqual(body_a["degradations"], [])
            self.assertEqual(self.sell_calls, 1)
            self.assertEqual(len(client.get("/sales").json()), 1)
            events_a = {e["event"]: e for e in self._events_for(cid_a)}
            self.assertNotIn("exchange.cache_used", events_a)
            self.assertEqual(events_a["http.request"]["degradations"], [])
            self.assertIs(events_a["http.request"]["degraded"], False)

            # (b) Taxa inválida com cache recente (10s <= 30s): 201 com taxa do cache e degradação marcada
            self.clock += timedelta(seconds=10)
            self.exchange_mode = "json"
            self.exchange_payload = {"rate": 0, "asOf": "2026-12-01T13:00:10Z"}
            cid_b = "unit-cache-hit-b"
            resp_b = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "bia"},
                headers={"X-Correlation-Id": cid_b},
            )
            self.assertEqual(resp_b.status_code, 201)
            body_b = resp_b.json()
            self.assertEqual(body_b["rate"], body_a["rate"])
            self.assertEqual(body_b["rateAsOf"], body_a["rateAsOf"])
            self.assertEqual(body_b["valueBRL"], 2200.0)
            self.assertEqual(self.sell_calls, 2)
            self.assertEqual(len(client.get("/sales").json()), 2)
            events_b = {e["event"]: e for e in self._events_for(cid_b)}
            self.assertIn("exchange.invalid_rate", events_b)
            self.assertIn("exchange.cache_used", events_b)
            self.assertEqual(events_b["exchange.cache_used"]["ageSec"], 10.0)
            self.assertEqual(
                events_b["http.request"]["degradations"],
                [DEGRADATION_EXCHANGE_CACHE],
            )

            # (b2) Exchange retorna HTTP 500 com cache recente: também reutiliza cache
            self.clock += timedelta(seconds=5)
            self.exchange_mode = "http500"
            cid_b2 = "unit-cache-hit-http500"
            resp_b2 = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "caio"},
                headers={"X-Correlation-Id": cid_b2},
            )
            self.assertEqual(resp_b2.status_code, 201)
            self.assertEqual(self.sell_calls, 3)

            # (d) Taxa inválida com cache vencido (31s > 30s): interrompe antes de /sell
            self.clock += timedelta(seconds=16)  # total = 31s desde asOf
            self.exchange_mode = "json"
            self.exchange_payload = {"rate": 54838000, "asOf": "2026-12-01T13:00:31Z"}
            cid_d = "unit-cache-expired-d"
            seats_before_d = self.seats
            sell_before_d = self.sell_calls
            sales_before_d = len(client.get("/sales").json())

            resp_d = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "davi"},
                headers={"X-Correlation-Id": cid_d},
            )
            self.assertEqual(resp_d.status_code, 500)
            self.assertEqual(
                resp_d.json(),
                {"error": "exchange-rate-unavailable", "degraded": False, "degradations": []},
            )
            self.assertEqual(self.seats, seats_before_d)
            self.assertEqual(self.sell_calls, sell_before_d)
            self.assertEqual(len(client.get("/sales").json()), sales_before_d)
            events_d = {e["event"]: e for e in self._events_for(cid_d)}
            self.assertIn("exchange.invalid_rate", events_d)
            self.assertIn("exchange.cache_unavailable", events_d)
            self.assertEqual(events_d["exchange.cache_unavailable"]["cacheStatus"], "expired")
            self.assertEqual(events_d["exchange.cache_unavailable"]["ageSec"], 31.0)


if __name__ == "__main__":
    unittest.main()
