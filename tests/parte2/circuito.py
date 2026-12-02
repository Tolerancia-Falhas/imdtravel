import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
LIMIT_S = 5.0
FAST_S = 1.0
PROJECT = f"imdtravel-circuito-{uuid4().hex[:8]}"
FLIGHT = "IMD200"
DAY = "2026-12-05"
OPEN_SEC = 5
OBSERVE_S = 20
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
    "SELL_TIMEOUT_MS": "2500",
    "BONUS_TIMEOUT_MS": "1000",
    "BONUS_RETRY_INTERVAL_SEC": "2",
    "CIRCUIT_FAILURE_THRESHOLD": "3",
    "CIRCUIT_OPEN_SEC": str(OPEN_SEC),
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


def exec_curl(service, url, max_time="5"):
    return compose(
        "exec", "-T", service, "curl", "--silent", "--show-error", "--max-time", max_time, url,
        capture=True,
    )


def buy_ticket(cid, user):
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
        raise AssertionError(f"{cid}: excedeu {LIMIT_S} s ({seconds:.3f} s)")
    return code, seconds, json.loads(body)


def seats():
    return int(json.loads(exec_curl("airlineshub", f"http://127.0.0.1:8080/flight?flight={FLIGHT}&day={DAY}", "20"))["seatsAvailable"])


def uptime():
    return int(json.loads(exec_curl("imdtravel", "http://127.0.0.1:8080/health"))["uptimeS"])


def log_events(service):
    events = []
    for line in compose("logs", "--no-log-prefix", service, capture=True).splitlines():
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return events


def received(service, path):
    return sum(
        1 for e in log_events(service)
        if e.get("event") == "requisicao.recebida" and str(e.get("path", "")).startswith(path)
    )


def imdtravel_events(cid=None, event=None, operation=None):
    return [
        e for e in log_events("imdtravel")
        if (cid is None or e.get("cid") == cid)
        and (event is None or e.get("event") == event)
        and (operation is None or e.get("operation") == operation)
    ]


def circuit_story(operation):
    for e in log_events("imdtravel"):
        if e.get("operation") == operation and e.get("event") in ("circuit.opened", "circuit.half_open", "circuit.closed"):
            extra = "  ".join(f"{k}={e[k]}" for k in ("previous", "failures", "reason", "openSec") if e.get(k) is not None)
            print(f"    {e['ts'][11:23]}  {e['event']}  cid={e.get('cid')}  {extra}", flush=True)


def purchases(prefix, user, count, operation, threshold=3):
    made = []
    for i in range(1, count + 1):
        cid = f"{prefix}-{i}-{uuid4().hex[:6]}"
        made.append((cid, *buy_ticket(cid, user)))
    if operation == "fidelity.bonus":
        rejected_cids = {e.get("cid") for e in imdtravel_events(event="bonus.pending") if e.get("reason") == "circuit-open"}
    else:
        rejected_cids = {e.get("cid") for e in imdtravel_events(event="circuit.rejected", operation=operation)}
    results = []
    for i, (cid, code, seconds, body) in enumerate(made, start=1):
        rejected = cid in rejected_cids
        detail = body.get("status") or body.get("error") or ",".join(body.get("degradations", [])) or "-"
        print(f"  compra {i}: HTTP {code} em {seconds:.3f} s  {detail}{'  [disjuntor recusou]' if rejected else ''}", flush=True)
        results.append((cid, code, seconds, body, rejected))
    flags = [r[4] for r in results]
    first_rejected = flags.index(True) if True in flags else len(flags)
    if operation == "fidelity.bonus":
        skipped = sum(flags)
        print(f"  tentativas da compra ao Fidelity: {len(flags) - skipped}; puladas pelo disjuntor: {skipped}", flush=True)
        if flags[0] or skipped == 0:
            raise AssertionError(f"a primeira compra deveria tentar e alguma depois deveria pular o Fidelity: {flags}")
        return results
    if first_rejected == 0 or not all(flags[first_rejected:]) or first_rejected > threshold:
        raise AssertionError(f"o disjuntor deveria recusar a partir da compra {threshold + 1}: {flags}")
    slow = max(r[2] for r in results[:first_rejected])
    fast = max(r[2] for r in results[first_rejected:])
    print(f"  maior duração antes de abrir: {slow:.3f} s; depois de abrir: {fast:.3f} s", flush=True)
    if fast > FAST_S:
        raise AssertionError(f"com o disjuntor aberto, a resposta deveria levar menos de {FAST_S} s (levou {fast:.3f} s)")
    return results


def recover_and_buy(service, prefix, user, operation, start_uptime, started_at):
    compose("up", "-d", "--no-deps", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90", service)
    print(f"  {service} recriado sem falha, IMDTravel não foi reiniciado", flush=True)
    time.sleep(OPEN_SEC + 1)
    cid = f"{prefix}-volta-{uuid4().hex[:6]}"
    code, seconds, body = buy_ticket(cid, user)
    print(f"  compra após a volta: HTTP {code} em {seconds:.3f} s  degraded={body.get('degraded')}  degradations={body.get('degradations')}", flush=True)
    if code != 201:
        raise AssertionError(f"esperava 201 depois da recuperação, obtido {code} {body}")
    closed = [e for e in imdtravel_events(event="circuit.closed", operation=operation)]
    if not closed:
        raise AssertionError(f"faltou circuit.closed para {operation}")
    current = uptime()
    elapsed = time.monotonic() - started_at
    print(f"  uptimeS do IMDTravel: {start_uptime} -> {current} ({elapsed:.0f} s de teste)", flush=True)
    if current < start_uptime + elapsed - 2:
        raise AssertionError("o IMDTravel foi reiniciado durante o teste")
    print(f"  transições do disjuntor {operation}:", flush=True)
    circuit_story(operation)
    return cid


def scenario_sell_omission():
    print("\n== Omissão persistente no POST /sell (p=1, 5 s) ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_SELL_P": "1", "FAULT_SELL_TTL_SEC": "5"},
    )
    started_at, start_uptime = time.monotonic(), uptime()
    user = f"circuito-sell-{uuid4().hex[:6]}"
    seats_before = seats()
    results = purchases("circuito-sell", user, 6, "airlineshub.sell")
    sent = len(imdtravel_events(event="airlineshub.sell"))
    hub_received = received("airlineshub", "/sell")
    consumed = seats_before - seats()
    print(
        f"  POST /sell enviados pelo IMDTravel: {sent}; recebidos pelo AirlinesHub: {hub_received}; "
        f"assentos consumidos: {consumed} (estoque {seats_before} -> {seats_before - consumed})",
        flush=True,
    )
    if sent != 3 or hub_received != 3 or consumed != 3:
        raise AssertionError("depois de 3 omissões nenhuma outra venda deveria chegar ao AirlinesHub")
    if any(r[1] != 500 or r[3].get("error") != "sell-unavailable" for r in results[3:]):
        raise AssertionError("com o disjuntor aberto a compra deveria responder 500 sell-unavailable")
    recover_and_buy("airlineshub", "circuito-sell", user, "airlineshub.sell", start_uptime, started_at)
    print("  OK: 3 omissões, depois respostas rápidas sem consumir assento e volta sozinho", flush=True)


def scenario_convert_wrong():
    print("\n== Resposta errada persistente no GET /convert (p=1), sem taxa em cache ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_CONVERT_P": "1", "FAULT_CONVERT_TTL_SEC": "0"},
    )
    started_at, start_uptime = time.monotonic(), uptime()
    user = f"circuito-cambio-{uuid4().hex[:6]}"
    results = purchases("circuito-cambio", user, 6, "exchange.convert")
    exchange_received = received("exchange", "/convert")
    print(f"  GET /convert recebidos pelo Exchange: {exchange_received} para {len(results)} compras", flush=True)
    if exchange_received != 3:
        raise AssertionError("depois de 3 taxas inválidas o Exchange não deveria receber novas chamadas")
    recover_and_buy("exchange", "circuito-cambio", user, "exchange.convert", start_uptime, started_at)
    print("  OK: o Exchange deixou de ser chamado e a compra voltou sozinha", flush=True)


def scenario_bonus_crash():
    print("\n== Crash persistente no Fidelity (p=1, 60 s) ==", flush=True)
    compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90",
        env_overrides={"FAULT_BONUS_P": "1", "FAULT_BONUS_TTL_SEC": "60"},
    )
    started_at, start_uptime = time.monotonic(), uptime()
    user = f"circuito-bonus-{uuid4().hex[:6]}"
    results = purchases("circuito-bonus", user, 6, "fidelity.bonus")
    if any(r[1] != 201 or "bonus-pending" not in r[3].get("degradations", []) for r in results):
        raise AssertionError("todas as compras deveriam responder 201 com bonus-pending")
    cids = [r[0] for r in results]

    calls_before = len([e for e in log_events("imdtravel") if e.get("event") in ("fidelity.bonus", "fidelity.points")])
    time.sleep(OBSERVE_S)
    calls_after = len([e for e in log_events("imdtravel") if e.get("event") in ("fidelity.bonus", "fidelity.points")])
    worker_calls = calls_after - calls_before
    print(
        f"  chamadas do worker ao Fidelity em {OBSERVE_S} s com 6 bônus pendentes: {worker_calls} "
        f"(sem disjuntor seriam cerca de {OBSERVE_S // 2})",
        flush=True,
    )
    if worker_calls > OBSERVE_S // OPEN_SEC + 1:
        raise AssertionError("o worker deveria tentar no máximo uma vez a cada CIRCUIT_OPEN_SEC")

    recover_and_buy("fidelity", "circuito-bonus", user, "fidelity.bonus", start_uptime, started_at)
    deadline = time.monotonic() + 30
    counts = {}
    while time.monotonic() < deadline:
        entries = json.loads(exec_curl("imdtravel", f"http://fidelity:8080/points?user={user}")).get("entries", [])
        counts = {}
        for entry in entries:
            counts[entry["cid"]] = counts.get(entry["cid"], 0) + 1
        if all(counts.get(cid) for cid in cids):
            break
        time.sleep(1)
    time.sleep(4)
    entries = json.loads(exec_curl("imdtravel", f"http://fidelity:8080/points?user={user}")).get("entries", [])
    counts = {}
    for entry in entries:
        counts[entry["cid"]] = counts.get(entry["cid"], 0) + 1
    print(f"  créditos por compra em /points: {[counts.get(cid, 0) for cid in cids]}", flush=True)
    if any(counts.get(cid, 0) != 1 for cid in cids):
        raise AssertionError("cada compra deveria ter exatamente 1 crédito")
    print("  OK: a carga sobre o Fidelity caiu e os 6 bônus entraram uma vez, sem reiniciar o IMDTravel", flush=True)


def main():
    try:
        compose("build", "imdtravel")
        scenario_sell_omission()
        scenario_convert_wrong()
        scenario_bonus_crash()
        print("\nP7 confirmada: falha rápida durante a falha persistente e volta sozinha.", flush=True)
    finally:
        compose("down", "--volumes")


if __name__ == "__main__":
    main()
