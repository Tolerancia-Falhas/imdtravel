"""Testa omissão em POST /sell (P3) e resposta honesta com degradações (P4) nas imagens da Parte 2."""

import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
LIMIT_S = 5.0
PROJECT = f"imdtravel-omissao-{uuid4().hex[:8]}"
FLIGHT = "IMD200"
DAY = "2026-12-05"
FAULT_DEFAULTS = {
    f"FAULT_{endpoint}_{parameter}": "0"
    for endpoint in ("FLIGHT", "CONVERT", "SELL", "BONUS")
    for parameter in ("P", "TTL_SEC")
}
BASE_ENV = {
    **os.environ,
    **FAULT_DEFAULTS,
    "IMAGE_TAG": "parte2",
    "IMDTRAVEL_HOST_PORT": "0",
    "PURCHASE_TIMEOUT_MS": "5000",
    "PURCHASE_RESPONSE_MARGIN_MS": "250",
    "EXCHANGE_RATE_MIN": "5.0",
    "EXCHANGE_RATE_MAX": "6.0",
    "EXCHANGE_CACHE_MAX_AGE_SEC": "60",
    "FLIGHT_TIMEOUT_MS": "1500",
    "FLIGHT_CACHE_MAX_AGE_SEC": "300",
    "SELL_TIMEOUT_MS": "2500",
    "CATALOG_FLIGHTS": "IMD100,IMD200,IMD300",
    "CATALOG_START_DATE": "2026-12-01",
    "CATALOG_DAYS": "7",
    "CATALOG_SEATS": "20",
    "SELL_MIN_MS": "300",
    "SELL_MAX_MS": "900",
}


def compose(*args, env_overrides=None, capture=False):
    return subprocess.run(
        ["docker", "compose", "-p", PROJECT, *args],
        cwd=ROOT,
        env={**BASE_ENV, **(env_overrides or {})},
        stdout=subprocess.PIPE if capture else sys.stderr,
        encoding="utf-8",
        check=True,
    ).stdout


def buy_ticket(cid: str, user: str) -> tuple[int, float, dict]:
    output = compose(
        "exec", "-T", "imdtravel", "curl", "--silent", "--show-error", "--max-time", "8",
        "--write-out", "\n%{http_code} %{time_total}\n",
        "--header", "Content-Type: application/json",
        "--header", f"X-Correlation-Id: {cid}",
        "--data", json.dumps({"flight": FLIGHT, "day": DAY, "user": user}),
        "http://127.0.0.1:8080/buyTicket",
        capture=True,
    )
    body, metrics = output.rstrip().rsplit("\n", 1)
    raw_status, raw_seconds = metrics.split()
    code, seconds = int(raw_status), float(raw_seconds)
    if not 0 < seconds <= LIMIT_S:
        raise AssertionError(f"{cid}: excedeu limite de {LIMIT_S}s ({seconds:.3f}s)")
    return code, seconds, json.loads(body)


def get_seats() -> int:
    raw = compose(
        "exec", "-T", "airlineshub", "curl", "--silent", "--show-error", "--max-time", "20",
        f"http://127.0.0.1:8080/flight?flight={FLIGHT}&day={DAY}",
        capture=True,
    )
    return int(json.loads(raw)["seatsAvailable"])


def get_sales() -> list[dict]:
    raw = compose(
        "exec", "-T", "imdtravel", "curl", "--silent", "--show-error",
        "http://127.0.0.1:8080/sales",
        capture=True,
    )
    return json.loads(raw)


def get_bonus_entries(user: str) -> int:
    raw = compose(
        "exec", "-T", "imdtravel", "curl", "--silent", "--show-error",
        f"http://fidelity:8080/points?user={user}",
        capture=True,
    )
    return len(json.loads(raw).get("entries", []))


def get_logs_for_cid(cid: str) -> list[dict]:
    logs = compose("logs", "--no-log-prefix", capture=True)
    result = []
    for line in logs.splitlines():
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("cid") == cid:
            result.append(event)
    return result


def scenarios_a_and_b_normal_and_cached() -> None:
    print("\n== Cenários (a) e (b): compra normal (201, degraded=false) e com cache (201, degraded=true) ==", flush=True)
    compose("up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90")

    # (a) Compra normal
    cid_a = f"e6-a-{uuid4().hex[:6]}"
    code_a, sec_a, body_a = buy_ticket(cid_a, "user-e6-a")
    print(f"  (a) normal: HTTP {code_a} em {sec_a:.3f}s  degraded={body_a.get('degraded')}  degradations={body_a.get('degradations')}", flush=True)
    if code_a != 201 or body_a.get("degraded") is not False or body_a.get("degradations") != []:
        raise AssertionError(f"(a) resposta inesperada: {code_a} {body_a}")
    for field in ("transactionId", "flight", "day", "user", "valueUSD", "valueBRL", "rate", "rateAsOf", "bonus"):
        if body_a.get(field) is None:
            raise AssertionError(f"(a) faltou campo {field}: {body_a}")
    print("  OK (a): 201 com os 9 campos, degraded=false, degradations=[]", flush=True)

    # (b1) Câmbio em cache
    compose(
        "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "90", "exchange",
        env_overrides={"FAULT_CONVERT_P": "1", "FAULT_CONVERT_TTL_SEC": "0"},
    )
    cid_b1 = f"e6-b-cambio-{uuid4().hex[:6]}"
    code_b1, sec_b1, body_b1 = buy_ticket(cid_b1, "user-e6-b1")
    print(f"  (b1) câmbio em cache: HTTP {code_b1} em {sec_b1:.3f}s  degraded={body_b1.get('degraded')}  degradations={body_b1.get('degradations')}", flush=True)
    if code_b1 != 201 or body_b1.get("degraded") is not True or body_b1.get("degradations") != ["exchange-rate-cached"]:
        raise AssertionError(f"(b1) resposta inesperada: {code_b1} {body_b1}")

    # (b2) Preço de voo em cache (e câmbio saudável)
    compose(
        "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "90", "exchange", "airlineshub",
        env_overrides={"FAULT_CONVERT_P": "0", "FAULT_FLIGHT_P": "1", "FAULT_FLIGHT_TTL_SEC": "10"},
    )
    cid_b2 = f"e6-b-voo-{uuid4().hex[:6]}"
    code_b2, sec_b2, body_b2 = buy_ticket(cid_b2, "user-e6-b2")
    print(f"  (b2) voo em cache: HTTP {code_b2} em {sec_b2:.3f}s  degraded={body_b2.get('degraded')}  degradations={body_b2.get('degradations')}", flush=True)
    if code_b2 != 201 or body_b2.get("degraded") is not True or body_b2.get("degradations") != ["flight-price-cached"]:
        raise AssertionError(f"(b2) resposta inesperada: {code_b2} {body_b2}")
    print("  OK (b): 201 com degraded=true e degradations preenchido (câmbio e voo)", flush=True)


def scenario_c_sold_out() -> None:
    print("\n== Cenário (c): voo esgotado -> 409 ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"CATALOG_SEATS": "1"},
    )
    code_1, _, _ = buy_ticket(f"e6-c-1-{uuid4().hex[:6]}", "user-e6-c1")
    if code_1 != 201:
        raise AssertionError(f"(c) primeira compra deveria ser 201, obtido {code_1}")
    cid_2 = f"e6-c-2-{uuid4().hex[:6]}"
    code_2, sec_2, body_2 = buy_ticket(cid_2, "user-e6-c2")
    print(f"  (c) esgotado: HTTP {code_2} em {sec_2:.3f}s  body={body_2}", flush=True)
    if code_2 != 409 or body_2.get("error") != "sold-out":
        raise AssertionError(f"(c) esperava 409 sold-out, obtido {code_2} {body_2}")
    if get_seats() != 0:
        raise AssertionError("(c) estoque esperado 0")
    print("  OK (c): 409 sold-out confirmado com estoque em 0", flush=True)


def scenario_d_sell_omission() -> None:
    print("\n== Cenário (d): omissão em POST /sell -> 200 degraded=true em < 5s, <= 1 assento/req ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_SELL_P": "1", "FAULT_SELL_TTL_SEC": "5"},
    )
    seats_before = get_seats()
    sales_before = len(get_sales())
    user = f"user-e6-d-{uuid4().hex[:6]}"

    attempts = 3
    for i in range(1, attempts + 1):
        cid = f"e6-d-{i}-{uuid4().hex[:6]}"
        code, seconds, body = buy_ticket(cid, user)
        print(
            f"  compra {i}: HTTP {code} em {seconds:.3f}s  status={body.get('status')}  "
            f"degraded={body.get('degraded')}  degradations={body.get('degradations')}",
            flush=True,
        )
        if code != 200:
            raise AssertionError(f"(d) esperava HTTP 200, obtido {code} {body}")
        if body.get("degraded") is not True or body.get("degradations") != ["sell-confirmation-unknown"]:
            raise AssertionError(f"(d) campos de degradação inesperados: {body}")
        if body.get("status") != "unknown" or "transactionId" in body:
            raise AssertionError(f"(d) payload deve sinalizar incerteza sem transactionId: {body}")

        events = get_logs_for_cid(cid)
        imd_events = [e for e in events if e.get("svc") == "imdtravel"]
        sell_calls = sum(1 for e in imd_events if e.get("event") == "airlineshub.sell")
        bonus_calls = sum(1 for e in imd_events if e.get("event") == "fidelity.bonus")
        has_omission_log = any(e.get("event") == "airlineshub.sell.omission" for e in imd_events)
        req_evt = next((e for e in imd_events if e.get("event") == "http.request"), {})
        if sell_calls != 1:
            raise AssertionError(f"(d) POST /sell deve ser chamado exatamente 1 vez (sem retry), obtido {sell_calls}")
        if bonus_calls != 0:
            raise AssertionError(f"(d) POST /bonus não deve ser chamado em omissão, obtido {bonus_calls}")
        if not has_omission_log:
            raise AssertionError(f"(d) faltou evento airlineshub.sell.omission em {cid}")
        if req_evt.get("degraded") is not True or req_evt.get("degradations") != ["sell-confirmation-unknown"]:
            raise AssertionError(f"(d) http.request sem degradações esperadas: {req_evt}")

    seats_after = get_seats()
    sales_after = len(get_sales())
    bonus_after = get_bonus_entries(user)
    consumed = seats_before - seats_after
    print(
        f"  balanço: estoque {seats_before}->{seats_after} (consumidos={consumed} <= {attempts} reqs), "
        f"/sales {sales_before}->{sales_after}, bônus={bonus_after}",
        flush=True,
    )
    if consumed > attempts:
        raise AssertionError(f"(d) cobrança dupla detectada: {consumed} assentos para {attempts} requisições")
    if sales_after != sales_before:
        raise AssertionError(f"(d) nenhuma venda confirmada deveria ser gravada em /sales ({sales_before}->{sales_after})")
    if bonus_after != 0:
        raise AssertionError(f"(d) nenhum bônus deveria ser creditado no Fidelity (obtido {bonus_after})")
    print(f"  OK (d): {attempts}x HTTP 200 degraded=true em < 5s, <= 1 assento/req ({consumed}/{attempts}), 0 vendas em /sales, 0 bônus", flush=True)


def main() -> None:
    try:
        compose("build", "imdtravel")
        scenarios_a_and_b_normal_and_cached()
        scenario_c_sold_out()
        scenario_d_sell_omission()
        print("\nTodos os 4 cenários (a, b, c, d) de omissão e degradações confirmados!", flush=True)
    finally:
        compose("down", "--volumes")


if __name__ == "__main__":
    main()
