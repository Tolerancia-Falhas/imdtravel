"""Testes unitários e de componente para omissão em POST /sell e degradações (Etapa 6 — P3 e P4)."""

import asyncio
import io
import json
import logging
import tempfile
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from imdtravel.circuit import build_circuits
from imdtravel.config import Settings
from imdtravel.exchange import DEGRADATION_EXCHANGE_CACHE, ExchangeRateCache
from imdtravel.flight import DEGRADATION_FLIGHT_CACHE, FlightPriceCache
from imdtravel.logging import JsonFormatter
from imdtravel.main import DEGRADATION_SELL_OMISSION, app


class SellOmissionAndDegradationsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_settings = app.state.settings
        self.seats = 20
        self.sell_calls = 0
        self.bonus_calls = 0
        self.flight_mode = "ok"
        self.exchange_mode = "ok"
        self.sell_mode = "ok"
        self.now_dt = datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC)
        self.clock = 1000.0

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
                if self.flight_mode == "slow":
                    await asyncio.sleep(2.0)
                return httpx.Response(200, json={"priceUSD": 469.50, "seatsAvailable": self.seats})
            if path == "/convert":
                if self.exchange_mode == "invalid":
                    return httpx.Response(200, json={"rate": 0, "asOf": "2026-12-01T14:00:00Z"})
                return httpx.Response(200, json={"rate": 5.50, "asOf": "2026-12-01T14:00:00Z"})
            if path == "/sell":
                self.sell_calls += 1
                if self.sell_mode == "ok":
                    if self.seats <= 0:
                        return httpx.Response(409, json={"error": "sold-out"})
                    self.seats -= 1
                    return httpx.Response(201, json={"transactionId": f"tx-{self.sell_calls}"})
                if self.sell_mode == "omission_drop":
                    # Simula AirlinesHub vendendo o assento e fechando o socket sem resposta
                    self.seats -= 1
                    raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
                if self.sell_mode == "omission_timeout":
                    # Simula AirlinesHub vendendo o assento e segurando a conexão além do timeout
                    self.seats -= 1
                    await asyncio.sleep(2.0)
                    return httpx.Response(201, json={"transactionId": "late"})
                if self.sell_mode == "omission_read_error":
                    self.seats -= 1
                    raise httpx.ReadError("Connection reset by peer", request=request)
                if self.sell_mode == "omission_500":
                    self.seats -= 1
                    return httpx.Response(500, json={"error": "internal-error"})
                if self.sell_mode == "connect_error":
                    raise httpx.ConnectError("Connection refused", request=request)
                if self.sell_mode == "sold_out":
                    return httpx.Response(409, json={"error": "sold-out"})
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

    def _run_client(self) -> TestClient:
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
            flight_timeout_ms=200,
            flight_cache_max_age_sec=300.0,
            sell_timeout_ms=250,
        )
        return TestClient(app)

    def test_etapa6_scenarios_a_b_c_d(self) -> None:
        with self._run_client() as client:
            app.state.dependency_client = httpx.AsyncClient(transport=self._make_transport())
            app.state.exchange_cache = ExchangeRateCache(max_age_sec=60.0, now_fn=lambda: self.now_dt)
            app.state.flight_cache = FlightPriceCache(max_age_sec=300.0, clock_fn=lambda: self.clock)

            # (a) Compra normal -> 201 com os 9 campos + degraded=false + degradations=[]
            cid_a = "unit-e6-normal"
            resp_a = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "ana"},
                headers={"X-Correlation-Id": cid_a},
            )
            self.assertEqual(resp_a.status_code, 201)
            body_a = resp_a.json()
            for field in (
                "transactionId", "flight", "day", "user",
                "valueUSD", "valueBRL", "rate", "rateAsOf", "bonus",
            ):
                self.assertIn(field, body_a)
            self.assertIs(body_a["degraded"], False)
            self.assertEqual(body_a["degradations"], [])
            self.assertEqual(self.seats, 19)
            self.assertEqual(self.bonus_calls, 1)
            self.assertEqual(len(client.get("/sales").json()), 1)

            # (b) Compra com câmbio E preço em cache -> 201 com degraded=true e ambas degradações
            self.flight_mode = "slow"
            self.exchange_mode = "invalid"
            cid_b = "unit-e6-cached"
            resp_b = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "bia"},
                headers={"X-Correlation-Id": cid_b},
            )
            self.assertEqual(resp_b.status_code, 201)
            body_b = resp_b.json()
            self.assertIs(body_b["degraded"], True)
            self.assertEqual(
                body_b["degradations"],
                [DEGRADATION_FLIGHT_CACHE, DEGRADATION_EXCHANGE_CACHE],
            )
            self.assertEqual(self.seats, 18)
            self.assertEqual(self.bonus_calls, 2)
            self.assertEqual(len(client.get("/sales").json()), 2)

            # (c) Voo esgotado -> 409
            self.flight_mode = "ok"
            self.exchange_mode = "ok"
            self.sell_mode = "sold_out"
            cid_c = "unit-e6-soldout"
            resp_c = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "caio"},
                headers={"X-Correlation-Id": cid_c},
            )
            self.assertEqual(resp_c.status_code, 409)
            self.assertEqual(resp_c.json()["error"], "sold-out")
            self.assertIs(resp_c.json()["degraded"], False)
            self.assertEqual(resp_c.json()["degradations"], [])

            # (d) Omissão em POST /sell (drop, timeout, read_error, 500) -> 200, degraded=true, sem retry/bonus/sales
            for mode in ("omission_drop", "omission_timeout", "omission_read_error", "omission_500"):
                with self.subTest(mode=mode):
                    app.state.circuits = build_circuits(failure_threshold=3, open_sec=5.0)
                    self.sell_mode = mode
                    seats_before = self.seats
                    sell_before = self.sell_calls
                    bonus_before = self.bonus_calls
                    sales_before = len(client.get("/sales").json())
                    cid_d = f"unit-e6-{mode}"

                    resp_d = client.post(
                        "/buyTicket",
                        json={"flight": "IMD200", "day": "2026-12-05", "user": f"user-{mode}"},
                        headers={"X-Correlation-Id": cid_d},
                    )
                    self.assertEqual(resp_d.status_code, 200)
                    body_d = resp_d.json()
                    self.assertEqual(body_d["status"], "unknown")
                    self.assertIs(body_d["degraded"], True)
                    self.assertIn(DEGRADATION_SELL_OMISSION, body_d["degradations"])
                    self.assertNotIn("transactionId", body_d)
                    self.assertIn("message", body_d)

                    # Exatamente 1 chamada a POST /sell (nenhum retry -> no máximo 1 assento consumido)
                    self.assertEqual(self.sell_calls, sell_before + 1)
                    self.assertEqual(seats_before - self.seats, 1)
                    # Nenhum POST /bonus e nenhuma venda confirmada gravada em /sales
                    self.assertEqual(self.bonus_calls, bonus_before)
                    self.assertEqual(len(client.get("/sales").json()), sales_before)

                    events_d = self._events_for(cid_d)
                    by_event = {e["event"]: e for e in events_d}
                    self.assertIn("airlineshub.sell.omission", by_event)
                    self.assertEqual(
                        by_event["http.request"]["degradations"],
                        [DEGRADATION_SELL_OMISSION],
                    )
                    self.assertIs(by_event["http.request"]["degraded"], True)
                    self.assertEqual(
                        sum(1 for e in events_d if e["event"] == "airlineshub.sell"),
                        1,
                    )

            # (e) ConnectError antes de enviar POST /sell -> 500 (não consome assento)
            self.sell_mode = "connect_error"
            seats_before = self.seats
            resp_conn = client.post(
                "/buyTicket",
                json={"flight": "IMD200", "day": "2026-12-05", "user": "davi"},
                headers={"X-Correlation-Id": "unit-e6-connect"},
            )
            self.assertEqual(resp_conn.status_code, 500)
            self.assertEqual(resp_conn.json()["error"], "sell-unavailable")
            self.assertEqual(self.seats, seats_before)


if __name__ == "__main__":
    unittest.main()
