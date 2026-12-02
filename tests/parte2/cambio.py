"""Testa validação de câmbio (P2) e fallback com cache recente (P6) nas imagens da Parte 2."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
LIMIT_S = 5.0
PROJECT = f"imdtravel-cambio-{uuid4().hex[:8]}"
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
        "exec", "-T", "airlineshub", "curl", "--silent", "--show-error",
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


def assert_all_sales_valid(sales: list[dict]) -> None:
    for sale in sales:
        ratio = sale["valueBRL"] / sale["valueUSD"]
        if not (4.99 <= ratio <= 6.01):
            raise AssertionError(f"Venda inválida encontrada em /sales: {sale} (ratio={ratio})")


def scenario_c_invalid_empty_cache() -> None:
    print("\n== Cenário (c): taxa inválida com cache vazio ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_CONVERT_P": "1", "FAULT_CONVERT_TTL_SEC": "0"},
    )
    seats_before = get_seats()
    sales_before = len(get_sales())

    variants_seen: set[str] = set()
    for i in range(1, 6):
        cid = f"cambio-c-{i}-{uuid4().hex[:6]}"
        code, seconds, body = buy_ticket(cid, f"user-c-{i}")
        print(f"  compra {i}: HTTP {code} em {seconds:.3f}s  body={body}", flush=True)
        if code != 500 or body.get("error") != "exchange-rate-unavailable":
            raise AssertionError(f"(c) esperava 500 exchange-rate-unavailable, obtido {code} {body}")
        events = get_logs_for_cid(cid)
        by_event = {e.get("event"): e for e in events if e.get("svc") == "imdtravel"}
        rejected = by_event.get("circuit.rejected", {}).get("operation") == "exchange.convert"
        if "exchange.invalid_rate" not in by_event and not rejected:
            raise AssertionError(f"(c) faltou log exchange.invalid_rate ou circuit.rejected em {cid}")
        if rejected:
            print("       disjuntor aberto: o Exchange não foi chamado", flush=True)
        cache_evt = by_event.get("exchange.cache_unavailable")
        if not cache_evt or cache_evt.get("cacheStatus") != "empty":
            raise AssertionError(f"(c) faltou log exchange.cache_unavailable(empty) em {cid}: {cache_evt}")
        for e in events:
            if e.get("svc") == "exchange" and e.get("event") == "falha.corrupcao":
                variants_seen.add(str(e.get("variante")))

    seats_after = get_seats()
    sales_after = get_sales()
    if seats_after != seats_before:
        raise AssertionError(f"(c) assentos alterados: {seats_before} -> {seats_after}")
    if len(sales_after) != sales_before:
        raise AssertionError(f"(c) /sales alterado: {sales_before} -> {len(sales_after)}")
    assert_all_sales_valid(sales_after)
    print(
        f"  OK (c): 0 assentos consumidos ({seats_before}->{seats_after}), "
        f"0 novas vendas, variantes={sorted(variants_seen)}",
        flush=True,
    )


def scenario_a_and_b_valid_then_invalid_with_fresh_cache() -> None:
    print("\n== Cenários (a) e (b): taxa válida seguida de taxa inválida com cache recente ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_CONVERT_P": "0", "EXCHANGE_CACHE_MAX_AGE_SEC": "60"},
    )
    seats_before = get_seats()
    sales_before = len(get_sales())

    # (a) Taxa válida
    cid_a = f"cambio-a-{uuid4().hex[:6]}"
    code_a, sec_a, body_a = buy_ticket(cid_a, "user-a")
    print(f"  (a) válida: HTTP {code_a} em {sec_a:.3f}s  rate={body_a.get('rate')}  asOf={body_a.get('rateAsOf')}", flush=True)
    if code_a != 201:
        raise AssertionError(f"(a) esperava 201, obtido {code_a} {body_a}")
    if not (5.0 <= body_a["rate"] <= 6.0):
        raise AssertionError(f"(a) taxa fora da faixa: {body_a}")
    events_a = {e.get("event"): e for e in get_logs_for_cid(cid_a) if e.get("svc") == "imdtravel"}
    if "exchange.cache_used" in events_a:
        raise AssertionError("(a) não deveria usar cache com Exchange saudável")

    seats_after_a = get_seats()
    sales_after_a = get_sales()
    if seats_after_a != seats_before - 1 or len(sales_after_a) != sales_before + 1:
        raise AssertionError(f"(a) divergência de estoque/vendas: seats={seats_after_a}, sales={len(sales_after_a)}")
    print(f"  OK (a): estoque {seats_before}->{seats_after_a}, vendas {sales_before}->{len(sales_after_a)}", flush=True)

    # (b) Liga falha no Exchange SEM reiniciar IMDTravel (preserva cache recente em memória)
    compose(
        "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "90", "exchange",
        env_overrides={"FAULT_CONVERT_P": "1", "FAULT_CONVERT_TTL_SEC": "0"},
    )

    used_after_invalid = 0
    for i in range(1, 4):
        cid_b = f"cambio-b-{i}-{uuid4().hex[:6]}"
        code_b, sec_b, body_b = buy_ticket(cid_b, f"user-b-{i}")
        print(
            f"  (b) compra {i}: HTTP {code_b} em {sec_b:.3f}s  rate={body_b.get('rate')}  asOf={body_b.get('rateAsOf')}",
            flush=True,
        )
        if code_b != 201:
            raise AssertionError(f"(b) esperava 201 via cache recente, obtido {code_b} {body_b}")
        if body_b["rate"] != body_a["rate"] or body_b["rateAsOf"] != body_a["rateAsOf"]:
            raise AssertionError(f"(b) deveria reutilizar taxa do cache: {body_b} vs {body_a}")
        events_b = {e.get("event"): e for e in get_logs_for_cid(cid_b) if e.get("svc") == "imdtravel"}
        cache_evt = events_b.get("exchange.cache_used")
        if not cache_evt or cache_evt.get("ageSec") is None:
            raise AssertionError(f"(b) faltou log exchange.cache_used com ageSec em {cid_b}: {events_b}")
        req_evt = events_b.get("http.request", {})
        if req_evt.get("degradations") != ["exchange-rate-cached"]:
            raise AssertionError(f"(b) degradação interna não sinalizada no log http.request: {req_evt}")
        if "exchange.invalid_rate" in events_b:
            used_after_invalid += 1
        print(f"       ageSec={cache_evt['ageSec']}s  reason={cache_evt['reason']}", flush=True)

    if used_after_invalid == 0:
        raise AssertionError("(b) nenhuma compra observou exchange.invalid_rate antes do uso de cache")

    seats_after_b = get_seats()
    sales_after_b = get_sales()
    if seats_after_b != seats_after_a - 3 or len(sales_after_b) != len(sales_after_a) + 3:
        raise AssertionError(f"(b) divergência estoque/vendas: seats={seats_after_b}, sales={len(sales_after_b)}")
    assert_all_sales_valid(sales_after_b)
    print(f"  OK (b): 3 compras com cache recente, estoque {seats_after_a}->{seats_after_b}", flush=True)


def scenario_d_invalid_expired_cache() -> None:
    print("\n== Cenário (d): taxa inválida com cache vencido ==", flush=True)
    max_age = 2
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_CONVERT_P": "0", "EXCHANGE_CACHE_MAX_AGE_SEC": str(max_age)},
    )
    # 1. Popula o cache com uma compra válida
    cid_seed = f"cambio-d-seed-{uuid4().hex[:6]}"
    code_seed, sec_seed, body_seed = buy_ticket(cid_seed, "user-d-seed")
    if code_seed != 201:
        raise AssertionError(f"(d) seed esperava 201, obtido {code_seed} {body_seed}")
    print(
        f"  seed válido: HTTP {code_seed} em {sec_seed:.3f}s  rate={body_seed['rate']}  asOf={body_seed['rateAsOf']}",
        flush=True,
    )

    # 2. Aguarda expiração e liga falha no Exchange SEM reiniciar IMDTravel
    time.sleep(max_age + 1)
    compose(
        "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "90", "exchange",
        env_overrides={"FAULT_CONVERT_P": "1", "FAULT_CONVERT_TTL_SEC": "0"},
    )

    seats_before = get_seats()
    sales_before = len(get_sales())
    expired_after_invalid = 0
    for i in range(1, 4):
        cid_d = f"cambio-d-{i}-{uuid4().hex[:6]}"
        code_d, sec_d, body_d = buy_ticket(cid_d, f"user-d-{i}")
        print(f"  compra {i}: HTTP {code_d} em {sec_d:.3f}s  body={body_d}", flush=True)
        if code_d != 500 or body_d.get("error") != "exchange-rate-unavailable":
            raise AssertionError(f"(d) esperava 500 exchange-rate-unavailable, obtido {code_d} {body_d}")
        events_d = {e.get("event"): e for e in get_logs_for_cid(cid_d) if e.get("svc") == "imdtravel"}
        cache_evt = events_d.get("exchange.cache_unavailable")
        if not cache_evt or cache_evt.get("cacheStatus") != "expired":
            raise AssertionError(f"(d) faltou log exchange.cache_unavailable(expired) em {cid_d}: {events_d}")
        if not (isinstance(cache_evt.get("ageSec"), (int, float)) and cache_evt["ageSec"] > max_age):
            raise AssertionError(f"(d) ageSec deveria ser > {max_age}: {cache_evt}")
        if "exchange.invalid_rate" in events_d:
            expired_after_invalid += 1
        print(f"       cacheStatus=expired  ageSec={cache_evt['ageSec']}s  maxAgeSec={cache_evt['maxAgeSec']}s", flush=True)

    if expired_after_invalid == 0:
        raise AssertionError("(d) nenhuma compra observou exchange.invalid_rate com cache vencido")

    seats_after = get_seats()
    sales_after = get_sales()
    if seats_after != seats_before:
        raise AssertionError(f"(d) assentos alterados: {seats_before} -> {seats_after}")
    if len(sales_after) != sales_before:
        raise AssertionError(f"(d) /sales alterado: {sales_before} -> {len(sales_after)}")
    assert_all_sales_valid(sales_after)
    print(
        f"  OK (d): 0 assentos consumidos ({seats_before}->{seats_after}), "
        f"0 novas vendas após vencimento do cache",
        flush=True,
    )


def main() -> None:
    try:
        compose("build", "imdtravel")
        scenario_c_invalid_empty_cache()
        scenario_a_and_b_valid_then_invalid_with_fresh_cache()
        scenario_d_invalid_expired_cache()
        print("\nTodos os 4 cenários (a, b, c, d) de câmbio e cache confirmados!", flush=True)
    finally:
        compose("down", "--volumes")


if __name__ == "__main__":
    main()
