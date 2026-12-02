"""Testa o prazo total da compra com as imagens da Parte 2 do professor."""

import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[2]
LIMIT_S = 5
TIMEOUT_ERRORS = ("purchase-timeout", "flight-timeout")
PROJECT = f"imdtravel-prazo-{uuid4().hex[:8]}"
REQUEST = {"flight": "IMD200", "day": "2026-12-05", "user": "teste-prazo"}
FAULT_DEFAULTS = {
    f"FAULT_{endpoint}_{parameter}": "0"
    for endpoint in ("FLIGHT", "CONVERT", "SELL", "BONUS")
    for parameter in ("P", "TTL_SEC")
}
ENV = {
    **os.environ,
    **FAULT_DEFAULTS,
    "IMAGE_TAG": "parte2",
    "IMDTRAVEL_HOST_PORT": "0",
    "PURCHASE_TIMEOUT_MS": "5000",
    "PURCHASE_RESPONSE_MARGIN_MS": "250",
    "CATALOG_FLIGHTS": "IMD100,IMD200,IMD300",
    "CATALOG_START_DATE": "2026-12-01",
    "CATALOG_DAYS": "7",
    "CATALOG_SEATS": "20",
    "SELL_MIN_MS": "300",
    "SELL_MAX_MS": "900",
}


def compose(*args, faults=None, capture=False):
    return subprocess.run(
        ["docker", "compose", "-p", PROJECT, *args],
        cwd=ROOT,
        env={**ENV, **(faults or {})},
        stdout=subprocess.PIPE if capture else sys.stderr,
        encoding="utf-8",
        check=True,
    ).stdout


def test_case(name, statuses, *, faults=None, pause=None, events=()):
    compose("up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90", faults=faults)
    cid = f"prazo-{name}-{uuid4().hex[:8]}"
    if pause:
        compose("pause", pause)
    try:
        output = compose(
            "exec", "-T", "imdtravel", "curl", "--silent", "--show-error", "--max-time", "8",
            "--write-out", "\n%{http_code} %{time_total}\n",
            "--header", "Content-Type: application/json",
            "--header", f"X-Correlation-Id: {cid}",
            "--data", json.dumps(REQUEST),
            "http://127.0.0.1:8080/buyTicket", capture=True,
        )
    finally:
        if pause:
            compose("unpause", pause)

    body, metrics = output.rstrip().rsplit("\n", 1)
    raw_status, raw_seconds = metrics.split()
    code, seconds = int(raw_status), float(raw_seconds)
    payload = json.loads(body)
    detail = payload.get("error") or payload.get("status") or ",".join(payload.get("degradations", [])) or "-"
    print(f"{name:<23} HTTP {code} em {seconds:.3f} s  {detail:<28} cid={cid}", flush=True)
    if code not in statuses or not 0 < seconds <= LIMIT_S:
        raise AssertionError(f"{name}: esperava HTTP {statuses} em até {LIMIT_S} s. Resposta: {body}")
    if code == 504 and payload.get("error") not in TIMEOUT_ERRORS:
        raise AssertionError(f"{name}: resposta de prazo inesperada: {body}")

    logs = compose("logs", "--no-log-prefix", capture=True)
    seen = {
        (event.get("svc"), event.get("event"), event.get("tipo"))
        for line in logs.splitlines()
        if line.startswith("{")
        for event in [json.loads(line)]
        if event.get("cid") == cid or event.get("event") == "falha.crash.inicio"
    }
    if missing := set(events) - seen:
        raise AssertionError(f"{name}: faltaram eventos esperados nos logs: {missing}")


def injected(endpoint, ttl):
    return {f"FAULT_{endpoint}_P": "1", f"FAULT_{endpoint}_TTL_SEC": str(ttl)}


def main():
    try:
        compose("build", "imdtravel")
        test_case("normal", (201,))
        test_case(
            "tempo", (201,), faults=injected("FLIGHT", 3),
            events=(("airlineshub", "falha.aplicada", "tempo"),),
        )
        test_case(
            "tempo-longo", (504,), faults=injected("FLIGHT", 10),
            events=(("airlineshub", "falha.aplicada", "tempo"),),
        )
        test_case(
            "resposta", (500,), faults=injected("CONVERT", 0),
            events=(("exchange", "falha.corrupcao", None),),
        )
        test_case(
            "omissao", (200,), faults=injected("SELL", 5),
            events=(("airlineshub", "falha.aplicada", "omissao"),),
        )
        test_case(
            "crash", (201,), faults=injected("BONUS", 10),
            events=(("fidelity", "falha.crash.inicio", None),),
        )
        test_case(
            "tempo-e-omissao", (200,), faults={**injected("FLIGHT", 2), **injected("SELL", 5)},
            events=(("airlineshub", "falha.aplicada", "tempo"), ("airlineshub", "falha.aplicada", "omissao")),
        )
        test_case(
            "exchange-pausado", (504,), pause="exchange", faults=injected("FLIGHT", 2),
            events=(("airlineshub", "falha.aplicada", "tempo"), ("imdtravel", "exchange.convert", None)),
        )
        test_case(
            "todas-as-falhas", (500,),
            faults={**injected("FLIGHT", 3), **injected("CONVERT", 0), **injected("SELL", 5), **injected("BONUS", 10)},
            events=(("airlineshub", "falha.aplicada", "tempo"), ("exchange", "falha.corrupcao", None)),
        )
        print("9 cenários confirmados em até 5 s.", flush=True)
    finally:
        # O projeto e o volume são exclusivos desta execução.
        compose("down", "--volumes")


if __name__ == "__main__":
    main()
