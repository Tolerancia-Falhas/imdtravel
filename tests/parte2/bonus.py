import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
LIMIT_S = 5.0
PROJECT = f"imdtravel-bonus-{uuid4().hex[:8]}"
FLIGHT = "IMD200"
DAY = "2026-12-05"
DELIVERY_WAIT_S = 40
SETTLE_S = 6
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
    "BONUS_TIMEOUT_MS": "1000",
    "BONUS_RETRY_INTERVAL_SEC": "2",
    "CATALOG_FLIGHTS": "IMD100,IMD200,IMD300",
    "CATALOG_START_DATE": "2026-12-01",
    "CATALOG_DAYS": "7",
    "CATALOG_SEATS": "20",
    "SELL_MIN_MS": "300",
    "SELL_MAX_MS": "900",
}
CRASH = {"FAULT_BONUS_P": "1", "FAULT_BONUS_TTL_SEC": "60"}


def compose(*args, env_overrides=None, capture=False):
    return subprocess.run(
        ["docker", "compose", "-p", PROJECT, *args],
        cwd=ROOT,
        env={**BASE_ENV, **(env_overrides or {})},
        stdout=subprocess.PIPE if capture else sys.stderr,
        encoding="utf-8",
        check=True,
    ).stdout


def imdtravel_get(path):
    return json.loads(compose(
        "exec", "-T", "imdtravel", "curl", "--silent", "--show-error", "--max-time", "5",
        f"http://127.0.0.1:8080{path}",
        capture=True,
    ))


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
    print(f"  compra {cid}: HTTP {code} em {seconds:.3f} s  body={body}", flush=True)
    if not 0 < seconds <= LIMIT_S:
        raise AssertionError(f"{cid}: excedeu {LIMIT_S} s ({seconds:.3f} s)")
    return code, json.loads(body)


def assert_pending_purchase(cid, user):
    code, body = buy_ticket(cid, user)
    if code != 201 or body.get("degraded") is not True or "bonus-pending" not in body.get("degradations", []):
        raise AssertionError(f"{cid}: esperava 201 com bonus-pending, obtido {code} {body}")
    return body


def credits_by_cid(user):
    raw = subprocess.run(
        ["docker", "compose", "-p", PROJECT, "exec", "-T", "imdtravel", "curl", "--silent",
         "--max-time", "3", f"http://fidelity:8080/points?user={user}"],
        cwd=ROOT, env=BASE_ENV, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
    ).stdout
    try:
        entries = json.loads(raw).get("entries", [])
    except (json.JSONDecodeError, AttributeError):
        return None
    counts = {}
    for entry in entries:
        counts[entry.get("cid")] = counts.get(entry.get("cid"), 0) + 1
    return counts


def pending_in_sqlite():
    return int(compose(
        "exec", "-T", "imdtravel", "python", "-c",
        "import sqlite3;c=sqlite3.connect('file:/data/sales.sqlite3?mode=ro',uri=True);"
        "print(c.execute(\"SELECT COUNT(*) FROM bonuses WHERE status='pending'\").fetchone()[0])",
        capture=True,
    ).strip())


def wait_for_credits(user, cids):
    started = time.monotonic()
    while time.monotonic() - started < DELIVERY_WAIT_S:
        counts = credits_by_cid(user)
        if counts is not None and all(counts.get(cid, 0) >= 1 for cid in cids):
            print(f"  créditos apareceram após {time.monotonic() - started:.1f} s", flush=True)
            break
        time.sleep(1)
    time.sleep(SETTLE_S)
    counts = credits_by_cid(user) or {}
    for cid in cids:
        print(f"  /points {user}: cid={cid} créditos={counts.get(cid, 0)}", flush=True)
        if counts.get(cid, 0) != 1:
            raise AssertionError(f"{cid}: esperava exatamente 1 crédito, obtido {counts.get(cid, 0)}")
    return counts


def bonus_events(cid):
    logs = compose("logs", "--no-log-prefix", "imdtravel", capture=True)
    for line in logs.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event.get("cid") == cid and str(event.get("event", "")).startswith(("bonus.", "fidelity.")):
            details = "  ".join(
                f"{key}={event[key]}"
                for key in ("status", "error", "source", "outcome", "reason", "attempts")
                if event.get(key) is not None
            )
            print(f"    {event['ts'][11:23]}  {event['event']}  {details}", flush=True)


def scenario_fidelity_down_and_restart():
    print("\n== Fidelity fora do ar (crash p=1, 60 s), IMDTravel reiniciado com bônus pendente ==", flush=True)
    compose("up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90", env_overrides=CRASH)
    user = f"bonus-down-{uuid4().hex[:6]}"
    cids = [f"bonus-down-{i}-{uuid4().hex[:6]}" for i in (1, 2)]
    for cid in cids:
        assert_pending_purchase(cid, user)

    sales = [s["correlationId"] for s in imdtravel_get("/sales") if s["user"] == user]
    print(f"  /sales do usuário: {sales}", flush=True)
    if sorted(sales) != sorted(cids):
        raise AssertionError(f"as duas vendas deveriam estar em /sales: {sales}")
    print(f"  bônus pendentes no SQLite antes do reinício: {pending_in_sqlite()}", flush=True)

    compose("restart", "imdtravel", env_overrides=CRASH)
    compose("up", "-d", "--no-deps", "--no-build", "--wait", "imdtravel", env_overrides=CRASH)
    uptime = imdtravel_get("/health")["uptimeS"]
    pending = pending_in_sqlite()
    print(f"  IMDTravel reiniciado (uptimeS={uptime}); bônus pendentes no SQLite: {pending}", flush=True)
    if pending != 2:
        raise AssertionError(f"esperava 2 bônus pendentes após o reinício, obtido {pending}")
    if credits_by_cid(user) not in (None, {}):
        raise AssertionError("nenhum crédito deveria existir com o Fidelity fora do ar")

    compose("up", "-d", "--no-deps", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90", "fidelity")
    print("  Fidelity recriado sem falha", flush=True)
    wait_for_credits(user, cids)
    print(f"  bônus pendentes no SQLite: {pending_in_sqlite()}", flush=True)
    for cid in cids:
        print(f"  eventos de {cid}:", flush=True)
        bonus_events(cid)
    print("  OK: 201 com bonus-pending, vendas em /sales, pendências mantidas no reinício e 1 crédito por compra", flush=True)


def scenario_paused_fidelity():
    print("\n== Fidelity pausado: tentativa de resultado incerto ==", flush=True)
    compose("up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "90")
    user = f"bonus-pausa-{uuid4().hex[:6]}"
    cid = f"bonus-pausa-{uuid4().hex[:6]}"
    compose("pause", "fidelity")
    try:
        assert_pending_purchase(cid, user)
    finally:
        compose("unpause", "fidelity")
    print("  Fidelity retomado", flush=True)
    wait_for_credits(user, [cid])
    print(f"  bônus pendentes no SQLite: {pending_in_sqlite()}", flush=True)
    print(f"  eventos de {cid}:", flush=True)
    bonus_events(cid)
    print("  OK: a tentativa incerta resultou em exatamente 1 crédito", flush=True)


def main():
    try:
        compose("build", "imdtravel")
        scenario_fidelity_down_and_restart()
        scenario_paused_fidelity()
        print("\nP5 confirmada: a falha do Fidelity não derruba a compra e cada bônus entra uma vez.", flush=True)
    finally:
        compose("down", "--volumes")


if __name__ == "__main__":
    main()
