"""Testes unitários e de componente para cache de preço de voo (Etapa 5 — P6 e P1)."""

import asyncio
import io
import json
import logging
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from imdtravel.circuit import build_circuits
from imdtravel.config import Settings
from imdtravel.flight import (
    DEGRADATION_FLIGHT_CACHE,
    FlightPriceCache,
    InvalidFlightResponse,
    parse_flight_payload,
)
from imdtravel.logging import JsonFormatter
from imdtravel.main import app


class FlightCacheUnitTests(unittest.TestCase):
    def test_strict_flight_day_keying_and_expiration(self) -> None:
        now = 1000.0
        cache = FlightPriceCache(max_age_sec=60.0, clock_fn=lambda: now)

        self.assertEqual(cache.get_usable("IMD200", "2026-12-05").status, "miss")

        cache.update("IMD200", "2026-12-05", Decimal("469.50"))

        now = 1020.0
        hit = cache.get_usable("IMD200", "2026-12-05")
        self.assertEqual(hit.status, "hit")
        self.assertIsNotNone(hit.entry)
        self.assertEqual(hit.entry.price_usd, Decimal("469.50"))
        self.assertEqual(hit.age_sec, 20.0)

        # Mesmo voo, outra data -> miss
        self.assertEqual(cache.get_usable("IMD200", "2026-12-06").status, "miss")
        # Outro voo, mesma data -> miss
        self.assertEqual(cache.get_usable("IMD100", "2026-12-05").status, "miss")

        # Após validade -> expired
        now = 1061.0
        expired = cache.get_usable("IMD200", "2026-12-05")
        self.assertEqual(expired.status, "expired")
        self.assertEqual(expired.age_sec, 61.0)

        # Invalidação (ex.: 404)
        cache.invalidate("IMD200", "2026-12-05")
        self.assertEqual(cache.get_usable("IMD200", "2026-12-05").status, "miss")

    def test_thread_safety(self) -> None:
        cache = FlightPriceCache(max_age_sec=300.0)
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                day = f"2026-12-0{(idx % 7) + 1}"
                for step in range(40):
                    cache.update("IMD200", day, Decimal("420.50") + Decimal(step))
                    res = cache.get_usable("IMD200", day)
                    if res.status != "hit" or res.entry is None:
                        raise AssertionError(f"worker {idx}: esperado hit, obtido {res}")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_parse_flight_payload_validation(self) -> None:
        quote = parse_flight_payload('{"priceUSD": 469.50, "seatsAvailable": 12}', flight="IMD200", day="2026-12-05")
        self.assertEqual(quote.price_usd, Decimal("469.50"))
        self.assertEqual(quote.seats_available, 12)

        for bad in [
            "{malformado",
            "[]",
            '{"priceUSD": 0, "seatsAvailable": 10}',
            '{"priceUSD": true, "seatsAvailable": 10}',
            '{"priceUSD": NaN, "seatsAvailable": 10}',
            '{"priceUSD": 469.50, "seatsAvailable": -1}',
        ]:
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidFlightResponse):
                    parse_flight_payload(bad, flight="IMD200", day="2026-12-05")


class BuyTicketFlightFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_settings = app.state.settings
        self.seats = {("IMD200", "2026-12-05"): 20, ("IMD200", "2026-12-06"): 20}
        self.prices = {("IMD200", "2026-12-05"): 469.50, ("IMD200", "2026-12-06"): 481.75}
        self.sell_calls = 0
        self.bonus_calls = 0
        self.flight_mode = "ok"
        self.flight_delay_sec = 4.0
        self.clock = 5000.0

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
        async def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/flight":
                flight = request.url.params.get("flight", "")
                day = request.url.params.get("day", "")
                if self.flight_mode == "slow":
                    await asyncio.sleep(self.flight_delay_sec)
                    return httpx.Response(200, json={"priceUSD": self.prices[(flight, day)], "seatsAvailable": self.seats[(flight, day)]})
                if self.flight_mode == "404":
                    return httpx.Response(404, json={"error": "not-found"})
                if self.flight_mode == "http500":
                    return httpx.Response(500, json={"error": "boom"})
                if (flight, day) not in self.prices:
                    return httpx.Response(404, json={"error": "not-found"})
                return httpx.Response(
                    200,
                    json={"priceUSD": self.prices[(flight, day)], "seatsAvailable": self.seats[(flight, day)]},
                )
            if path == "/convert":
                return httpx.Response(200, json={"rate": 5.50, "asOf": "2026-12-01T14:00:00Z"})
            if path == "/sell":
                self.sell_calls += 1
                body = json.loads(request.content.decode("utf-8"))
                key = (body["flight"], body["day"])
                if self.seats.get(key, 0) <= 0:
                    return httpx.Response(409, json={"error": "sold-out"})
                self.seats[key] -= 1
                return httpx.Response(201, json={"transactionId": f"tx-{self.sell_calls}"})
            if path == "/bonus":
                self.bonus_calls += 1
                return httpx.Response(201, json={"ok": True})
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    def _events_for(self, cid: str) -> list[dict[str, object]]:
        return [
            json.loads(line)
            for line in self.log_buffer.getvalue().splitlines()
            if line.startswith("{") and json.loads(line).get("cid") == cid
        ]

    def _run_client(self, *, flight_timeout_ms: int = 200, max_age_sec: float = 30.0) -> TestClient:
        app.state.settings = Settings(
            airlineshub_url="http://airlineshub.test",
            exchange_url="http://exchange.test",
            fidelity_url="http://fidelity.test",
            sales_dir=Path(self._tmpdir.name),
            purchase_timeout_ms=5000,
            purchase_response_margin_ms=250,
            exchange_rate_min=Decimal("5.0"),
            exchange_rate_max=Decimal("6.0"),
            exchange_cache_max_age_sec=60.0,
            flight_timeout_ms=flight_timeout_ms,
            flight_cache_max_age_sec=max_age_sec,
        )
        return TestClient(app)

    def test_scenarios_a_b_c_d_plus_404_and_sold_out(self) -> None:
        with self._run_client(flight_timeout_ms=200, max_age_sec=30.0) as client:
            app.state.dependency_client = httpx.AsyncClient(transport=self._make_transport())
            app.state.flight_cache = FlightPriceCache(max_age_sec=30.0, clock_fn=lambda: self.clock)

            # (a) Consulta saudável popula o cache para (IMD200, 2026-12-05)
            cid_a = "unit-flight-a"
            resp_a = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "ana"},
                headers={"X-Correlation-Id": cid_a},
            )
            self.assertEqual(resp_a.status_code, 201)
            self.assertEqual(resp_a.json()["valueUSD"], 469.5)
            self.assertIs(resp_a.json()["degraded"], False)
            self.assertEqual(resp_a.json()["degradations"], [])
            self.assertEqual(self.sell_calls, 1)
            events_a = {e["event"]: e for e in self._events_for(cid_a)}
            self.assertNotIn("flight.cache_used", events_a)
            self.assertEqual(events_a["http.request"]["degradations"], [])
            self.assertIs(events_a["http.request"]["degraded"], False)

            # (b) Falha de Tempo em /flight -> timeout dedicado + uso de cache + 201
            self.clock += 12.0
            self.flight_mode = "slow"
            cid_b = "unit-flight-b"
            resp_b = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "bia"},
                headers={"X-Correlation-Id": cid_b},
            )
            self.assertEqual(resp_b.status_code, 201)
            self.assertEqual(resp_b.json()["valueUSD"], 469.5)
            self.assertEqual(self.sell_calls, 2)
            events_b = {e["event"]: e for e in self._events_for(cid_b)}
            self.assertIn("flight.timeout", events_b)
            self.assertIn("flight.cache_used", events_b)
            self.assertEqual(events_b["flight.cache_used"]["ageSec"], 12.0)
            self.assertEqual(events_b["http.request"]["degradations"], [DEGRADATION_FLIGHT_CACHE])

            # (d) Outra data do mesmo voo durante falha de Tempo -> miss (chave respeita flight + day)
            cid_d = "unit-flight-d"
            sell_before_d = self.sell_calls
            sales_before_d = len(client.get("/sales").json())
            resp_d = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-06", "user": "caio"},
                headers={"X-Correlation-Id": cid_d},
            )
            self.assertEqual(resp_d.status_code, 504)
            self.assertEqual(resp_d.json(), {"error": "flight-timeout", "degraded": False, "degradations": []})
            self.assertEqual(self.sell_calls, sell_before_d)
            self.assertEqual(len(client.get("/sales").json()), sales_before_d)
            events_d = {e["event"]: e for e in self._events_for(cid_d)}
            self.assertIn("flight.timeout", events_d)
            self.assertIn("flight.cache_unavailable", events_d)
            self.assertEqual(events_d["flight.cache_unavailable"]["cacheStatus"], "miss")

            # (b2) Durante fallback em cache, POST /sell continua decidindo atomicamente 409 se esgotado
            self.seats[("IMD200", "2026-12-05")] = 0
            cid_sold = "unit-flight-soldout"
            resp_sold = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "davi"},
                headers={"X-Correlation-Id": cid_sold},
            )
            self.assertEqual(resp_sold.status_code, 409)
            self.assertEqual(
                resp_sold.json(),
                {"error": "sold-out", "degraded": True, "degradations": [DEGRADATION_FLIGHT_CACHE]},
            )
            self.seats[("IMD200", "2026-12-05")] = 18

            # (c) Cache vencido durante falha de Tempo -> 504 sem chamar POST /sell
            app.state.circuits = build_circuits(failure_threshold=3, open_sec=5.0)
            self.clock += 25.0  # total = 37s > 30s
            cid_c = "unit-flight-c"
            sell_before_c = self.sell_calls
            sales_before_c = len(client.get("/sales").json())
            resp_c = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "eva"},
                headers={"X-Correlation-Id": cid_c},
            )
            self.assertEqual(resp_c.status_code, 504)
            self.assertEqual(resp_c.json(), {"error": "flight-timeout", "degraded": False, "degradations": []})
            self.assertEqual(self.sell_calls, sell_before_c)
            self.assertEqual(len(client.get("/sales").json()), sales_before_c)
            events_c = {e["event"]: e for e in self._events_for(cid_c)}
            self.assertIn("flight.timeout", events_c)
            self.assertIn("flight.cache_unavailable", events_c)
            self.assertEqual(events_c["flight.cache_unavailable"]["cacheStatus"], "expired")
            self.assertEqual(events_c["flight.cache_unavailable"]["ageSec"], 37.0)

            # 404 real de GET /flight NÃO usa cache mesmo com entrada válida
            self.flight_mode = "ok"
            client.post("/buyTicket", json={"flight": "IMD200", "day": "2026-12-05", "user": "fabi"})
            self.flight_mode = "404"
            cid_404 = "unit-flight-404"
            sell_before_404 = self.sell_calls
            resp_404 = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "gabi"},
                headers={"X-Correlation-Id": cid_404},
            )
            self.assertEqual(resp_404.status_code, 404)
            self.assertEqual(resp_404.json(), {"error": "not-found", "degraded": False, "degradations": []})
            self.assertEqual(self.sell_calls, sell_before_404)

    def _buy(self, client: TestClient, cid: str, day: str) -> tuple[httpx.Response, float]:
        started = time.monotonic()
        response = client.post(
            "/buyTicket",
            json={"flight": "IMD200", "day": day, "user": "ana"},
            headers={"X-Correlation-Id": cid},
        )
        return response, time.monotonic() - started

    def test_waits_for_slow_flight_only_when_there_is_no_cached_price(self) -> None:
        with self._run_client(flight_timeout_ms=200, max_age_sec=30.0) as client:
            app.state.dependency_client = httpx.AsyncClient(transport=self._make_transport())
            app.state.flight_cache = FlightPriceCache(max_age_sec=30.0, clock_fn=lambda: self.clock)
            self.flight_mode = "slow"
            self.flight_delay_sec = 2.0

            response, elapsed = self._buy(client, "unit-flight-wait", "2026-12-05")
            self.assertEqual(response.status_code, 201)
            self.assertIs(response.json()["degraded"], False)
            self.assertGreaterEqual(elapsed, 2.0)
            self.assertLess(elapsed, 4.75)
            events = {e["event"]: e for e in self._events_for("unit-flight-wait")}
            self.assertNotIn("flight.timeout", events)
            self.assertEqual(events["airlineshub.flight"]["status"], 200)

            response, elapsed = self._buy(client, "unit-flight-hit", "2026-12-05")
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()["degradations"], [DEGRADATION_FLIGHT_CACHE])
            self.assertLess(elapsed, 1.5)
            timeout = {e["event"]: e for e in self._events_for("unit-flight-hit")}["flight.timeout"]
            self.assertEqual(timeout["timeoutMs"], 200)
            self.assertEqual(timeout["cacheStatus"], "hit")

            self.flight_delay_sec = 6.0
            sell_before = self.sell_calls
            response, elapsed = self._buy(client, "unit-flight-reserve", "2026-12-06")
            self.assertEqual(response.status_code, 504)
            self.assertEqual(response.json()["error"], "flight-timeout")
            self.assertLess(elapsed, 4.75)
            self.assertEqual(self.sell_calls, sell_before)
            timeout = {e["event"]: e for e in self._events_for("unit-flight-reserve")}["flight.timeout"]
            self.assertEqual(timeout["cacheStatus"], "miss")
            self.assertGreater(timeout["timeoutMs"], 3000)
            self.assertGreaterEqual(timeout["remainingMs"], 1400)


if __name__ == "__main__":
    unittest.main()
