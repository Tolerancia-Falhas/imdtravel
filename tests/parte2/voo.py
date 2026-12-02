"""Testa cache de preço de voo por (flight, day) e orçamento de tempo (Etapa 5 — P6 e P1)."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
LIMIT_S = 5.0
PROJECT = f"imdtravel-voo-{uuid4().hex[:8]}"
FLIGHT = "IMD200"
DAY_A = "2026-12-05"
DAY_B = "2026-12-06"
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
    "FLIGHT_RESERVE_MS": "1500",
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


def buy_ticket(cid: str, *, flight: str, day: str, user: str) -> tuple[int, float, dict]:
    output = compose(
        "exec", "-T", "imdtravel", "curl", "--silent", "--show-error", "--max-time", "8",
        "--write-out", "\n%{http_code} %{time_total}\n",
        "--header", "Content-Type: application/json",
        "--header", f"X-Correlation-Id: {cid}",
        "--data", json.dumps({"flight": flight, "day": day, "user": user}),
        "http://127.0.0.1:8080/buyTicket",
        capture=True,
    )
    body, metrics = output.rstrip().rsplit("\n", 1)
    raw_status, raw_seconds = metrics.split()
    code, seconds = int(raw_status), float(raw_seconds)
    if not 0 < seconds <= LIMIT_S:
        raise AssertionError(f"{cid}: excedeu limite de {LIMIT_S}s ({seconds:.3f}s)")
    return code, seconds, json.loads(body)


def get_seats(flight: str, day: str) -> int:
    raw = compose(
        "exec", "-T", "airlineshub", "curl", "--silent", "--show-error", "--max-time", "20",
        f"http://127.0.0.1:8080/flight?flight={flight}&day={day}",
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


def scenarios_a_b_and_d() -> None:
    print("\n== Cenários (a), (b) e (d): cache populado, hit sob Tempo e recusa em outra data ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_FLIGHT_P": "0", "FLIGHT_TIMEOUT_MS": "1500", "FLIGHT_CACHE_MAX_AGE_SEC": "300"},
    )

    # (a) Consulta saudável popula cache de (IMD200, 2026-12-05)
    cid_a = f"voo-a-{uuid4().hex[:6]}"
    code_a, sec_a, body_a = buy_ticket(cid_a, flight=FLIGHT, day=DAY_A, user="user-a")
    print(f"  (a) saudável: HTTP {code_a} em {sec_a:.3f}s  valueUSD={body_a.get('valueUSD')}", flush=True)
    if code_a != 201:
        raise AssertionError(f"(a) esperava 201, obtido {code_a} {body_a}")
    events_a = {e.get("event"): e for e in get_logs_for_cid(cid_a) if e.get("svc") == "imdtravel"}
    if "flight.cache_used" in events_a:
        raise AssertionError("(a) não deveria usar cache com AirlinesHub saudável")
    print(f"  OK (a): cache populado para ({FLIGHT}, {DAY_A}) com priceUSD={body_a['valueUSD']}", flush=True)

    # Liga falha de Tempo de 15s no AirlinesHub SEM reiniciar IMDTravel (preserva cache em memória)
    compose(
        "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "90", "airlineshub",
        env_overrides={"FAULT_FLIGHT_P": "1", "FAULT_FLIGHT_TTL_SEC": "15"},
    )

    # (b) Compra concluída em < 5s usando preço em cache para o mesmo par (IMD200, 2026-12-05)
    sales_before_b = len(get_sales())
    for i in range(1, 3):
        cid_b = f"voo-b-{i}-{uuid4().hex[:6]}"
        code_b, sec_b, body_b = buy_ticket(cid_b, flight=FLIGHT, day=DAY_A, user=f"user-b-{i}")
        print(f"  (b) compra {i}: HTTP {code_b} em {sec_b:.3f}s  valueUSD={body_b.get('valueUSD')}", flush=True)
        if code_b != 201:
            raise AssertionError(f"(b) esperava 201 via cache de voo, obtido {code_b} {body_b}")
        if body_b["valueUSD"] != body_a["valueUSD"]:
            raise AssertionError(f"(b) priceUSD diverge do cache: {body_b} vs {body_a}")
        events_b = {e.get("event"): e for e in get_logs_for_cid(cid_b) if e.get("svc") == "imdtravel"}
        if "flight.timeout" not in events_b:
            raise AssertionError(f"(b) faltou evento flight.timeout em {cid_b}: {events_b}")
        cache_evt = events_b.get("flight.cache_used")
        if not cache_evt or cache_evt.get("ageSec") is None:
            raise AssertionError(f"(b) faltou evento flight.cache_used com ageSec em {cid_b}: {events_b}")
        req_evt = events_b.get("http.request", {})
        if req_evt.get("degradations") != ["flight-price-cached"]:
            raise AssertionError(f"(b) degradação interna ausente no log http.request: {req_evt}")
        print(
            f"       timeoutMs={events_b['flight.timeout']['ms']}ms  ageSec={cache_evt['ageSec']}s  "
            f"degradations={req_evt['degradations']}",
            flush=True,
        )

    sales_after_b = len(get_sales())
    if sales_after_b != sales_before_b + 2:
        raise AssertionError(f"(b) /sales esperado {sales_before_b + 2}, obtido {sales_after_b}")
    print(f"  OK (b): 2 compras concluídas em < 5s usando cache sob falha Tempo de 15s", flush=True)

    # (d) Outra data do mesmo voo (IMD200, 2026-12-06) -> recusa sem chamar POST /sell
    cid_d = f"voo-d-{uuid4().hex[:6]}"
    code_d, sec_d, body_d = buy_ticket(cid_d, flight=FLIGHT, day=DAY_B, user="user-d")
    print(f"  (d) outra data ({DAY_B}): HTTP {code_d} em {sec_d:.3f}s  body={body_d}", flush=True)
    if code_d != 504 or body_d.get("error") != "flight-timeout":
        raise AssertionError(f"(d) esperava 504 flight-timeout, obtido {code_d} {body_d}")
    events_d = {e.get("event"): e for e in get_logs_for_cid(cid_d) if e.get("svc") == "imdtravel"}
    if "flight.timeout" not in events_d:
        raise AssertionError(f"(d) faltou flight.timeout em {cid_d}")
    miss_evt = events_d.get("flight.cache_unavailable")
    if not miss_evt or miss_evt.get("cacheStatus") != "miss":
        raise AssertionError(f"(d) faltou flight.cache_unavailable(miss) em {cid_d}: {events_d}")
    if "airlineshub.sell" in events_d:
        raise AssertionError(f"(d) não deveria chamar POST /sell: {events_d}")
    if len(get_sales()) != sales_after_b:
        raise AssertionError("(d) /sales não deveria aumentar na recusa")

    seats_a = get_seats(FLIGHT, DAY_A)
    seats_b = get_seats(FLIGHT, DAY_B)
    if seats_a != 18 or seats_b != 20:
        raise AssertionError(f"(b/d) estoque inesperado: {DAY_A}={seats_a} (esp 18), {DAY_B}={seats_b} (esp 20)")
    print(f"  OK (d): recusa para ({FLIGHT}, {DAY_B}) — estoque {DAY_B} intacto ({seats_b}/20), {DAY_A}={seats_a}/20", flush=True)


def scenario_c_expired_cache() -> None:
    print("\n== Cenário (c): recusa quando o cache de voo está vencido ==", flush=True)
    max_age = 2
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={
            "FAULT_FLIGHT_P": "0",
            "FLIGHT_TIMEOUT_MS": "1500",
            "FLIGHT_CACHE_MAX_AGE_SEC": str(max_age),
        },
    )

    cid_seed = f"voo-c-seed-{uuid4().hex[:6]}"
    code_seed, sec_seed, body_seed = buy_ticket(cid_seed, flight=FLIGHT, day=DAY_A, user="user-c-seed")
    if code_seed != 201:
        raise AssertionError(f"(c) seed esperava 201, obtido {code_seed} {body_seed}")
    print(f"  seed válido: HTTP {code_seed} em {sec_seed:.3f}s  valueUSD={body_seed['valueUSD']}", flush=True)

    time.sleep(max_age + 1)
    compose(
        "up", "-d", "--no-deps", "--force-recreate", "--wait", "--wait-timeout", "90", "airlineshub",
        env_overrides={"FAULT_FLIGHT_P": "1", "FAULT_FLIGHT_TTL_SEC": "10"},
    )

    sales_before = len(get_sales())
    cid_c = f"voo-c-{uuid4().hex[:6]}"
    code_c, sec_c, body_c = buy_ticket(cid_c, flight=FLIGHT, day=DAY_A, user="user-c")
    print(f"  (c) cache vencido: HTTP {code_c} em {sec_c:.3f}s  body={body_c}", flush=True)
    if code_c != 504 or body_c.get("error") != "flight-timeout":
        raise AssertionError(f"(c) esperava 504 flight-timeout, obtido {code_c} {body_c}")
    events_c = {e.get("event"): e for e in get_logs_for_cid(cid_c) if e.get("svc") == "imdtravel"}
    if "flight.timeout" not in events_c:
        raise AssertionError(f"(c) faltou flight.timeout em {cid_c}")
    exp_evt = events_c.get("flight.cache_unavailable")
    if not exp_evt or exp_evt.get("cacheStatus") != "expired":
        raise AssertionError(f"(c) faltou flight.cache_unavailable(expired) em {cid_c}: {events_c}")
    if not (isinstance(exp_evt.get("ageSec"), (int, float)) and exp_evt["ageSec"] > max_age):
        raise AssertionError(f"(c) ageSec deveria ser > {max_age}: {exp_evt}")
    if "airlineshub.sell" in events_c:
        raise AssertionError(f"(c) não deveria chamar POST /sell com cache vencido: {events_c}")
    if len(get_sales()) != sales_before:
        raise AssertionError("(c) /sales não deveria aumentar com cache vencido")

    seats_after = get_seats(FLIGHT, DAY_A)
    if seats_after != 20:
        raise AssertionError(f"(c) nenhum assento deveria ser consumido (esp 20, obtido {seats_after})")
    print(
        f"  OK (c): cacheStatus=expired ageSec={exp_evt['ageSec']}s maxAgeSec={exp_evt['maxAgeSec']}s, "
        f"estoque intacto ({seats_after}/20), 0 novas vendas",
        flush=True,
    )


def scenario_e_waits_without_cache() -> None:
    print("\n== Cenário (e): sem preço em cache, a compra espera o /flight lento dentro do prazo ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_FLIGHT_P": "1", "FAULT_FLIGHT_TTL_SEC": "3"},
    )

    sales_before = len(get_sales())
    cid_e = f"voo-e-{uuid4().hex[:6]}"
    code_e, sec_e, body_e = buy_ticket(cid_e, flight=FLIGHT, day=DAY_A, user="user-e")
    print(f"  (e) sem cache: HTTP {code_e} em {sec_e:.3f}s  degraded={body_e.get('degraded')}", flush=True)
    if code_e != 201 or body_e.get("degraded") is not False:
        raise AssertionError(f"(e) esperava 201 sem degradação, obtido {code_e} {body_e}")
    events_e = {e.get("event"): e for e in get_logs_for_cid(cid_e) if e.get("svc") == "imdtravel"}
    if "flight.timeout" in events_e or "flight.cache_used" in events_e:
        raise AssertionError(f"(e) não deveria haver timeout nem uso de cache: {events_e}")
    flight_evt = events_e.get("airlineshub.flight", {})
    if flight_evt.get("status") != 200 or flight_evt.get("ms", 0) <= 1500:
        raise AssertionError(f"(e) o /flight deveria responder 200 depois de FLIGHT_TIMEOUT_MS: {flight_evt}")
    if len(get_sales()) != sales_before + 1:
        raise AssertionError("(e) a venda deveria aparecer em /sales")
    print(
        f"  OK (e): /flight respondeu em {flight_evt['ms']} ms, acima de FLIGHT_TIMEOUT_MS=1500, "
        f"e a compra terminou em {sec_e:.3f}s sem degradação",
        flush=True,
    )


def main() -> None:
    try:
        compose("build", "imdtravel")
        scenarios_a_b_and_d()
        scenario_c_expired_cache()
        scenario_e_waits_without_cache()
        print("\nTodos os 5 cenários (a, b, c, d, e) de cache de voo confirmados!", flush=True)
    finally:
        compose("down", "--volumes")


if __name__ == "__main__":
    main()
