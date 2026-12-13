"""Executa compras simultâneas contra uma tag preparada com ambiente.py."""

import argparse
import json
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from http.client import HTTPConnection, HTTPException
from math import isfinite
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from ambiente import FAULT_VARIABLES, ROOT, VERSIONS, project_name


def compose_output(version: str, *args: str, data: str | None = None) -> str:
    command = [
        "docker", "compose", "--project-name", project_name(version),
        "--file", str(ROOT / "docker-compose.yml"), *args,
    ]
    return subprocess.check_output(command, cwd=ROOT, encoding="utf-8", input=data).strip()


def buy(port: int, number: int, payload: dict[str, str], cid: str,
        timeout: float, run_started: float) -> dict:
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-Correlation-Id": cid}
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    status = None
    response_cid = None
    response_body = None
    error = None
    started = perf_counter()
    try:
        connection.request("POST", "/buyTicket", body=body, headers=headers)
        with connection.getresponse() as response:
            status = response.status
            response_cid = response.getheader("X-Correlation-Id")
            response_body = response.read().decode("utf-8", errors="replace")
    except (OSError, HTTPException) as exc:
        error = {"tipo": type(exc).__name__, "mensagem": str(exc)}
    finally:
        duration = perf_counter() - started
        connection.close()

    return {
        "tipo": "compra",
        "numero": number,
        "pedido": payload,
        "cid": cid,
        "cid_resposta": response_cid,
        "inicio_ms": round((started - run_started) * 1000, 3),
        "duracao_ms": round(duration * 1000, 3),
        "status_http": status,
        "corpo": response_body,
        "erro": error,
    }


def run(version: str, count: int, workers: int, timeout: float, output: Path) -> None:
    address = compose_output(version, "port", "imdtravel", "8080")
    port = int(address.rsplit(":", 1)[1])
    flights, start_day, days, seats = compose_output(
        version, "exec", "-T", "airlineshub", "printenv",
        "CATALOG_FLIGHTS", "CATALOG_START_DATE", "CATALOG_DAYS", "CATALOG_SEATS",
    ).splitlines()
    first_day = date.fromisoformat(start_day)
    pairs = [
        (flight.strip(), (first_day + timedelta(days=offset)).isoformat())
        for offset in range(int(days))
        for flight in flights.split(",")
    ]
    run_id = uuid4().hex[:12]
    faults = {}
    for service, variables in FAULT_VARIABLES.items():
        values = compose_output(version, "exec", "-T", service, "printenv", *variables)
        faults.update(zip(variables, values.splitlines(), strict=True))
    metadata = {
        "tipo": "execucao",
        "id": run_id,
        "versao": version,
        "url": f"http://127.0.0.1:{port}",
        "compras": count,
        "concorrencia": workers,
        "timeout_s": timeout,
        "catalogo": {"voos": flights.split(","), "inicio": start_day, "dias": int(days), "assentos": int(seats)},
        "falhas": faults,
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    totals = Counter()
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        print(json.dumps(metadata, ensure_ascii=False), file=stream, flush=True)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            run_started = perf_counter()
            futures = []
            for number in range(1, count + 1):
                flight, day = pairs[(number - 1) % len(pairs)]
                payload = {"flight": flight, "day": day, "user": f"parte3-{number:04d}"}
                cid = f"parte3-{run_id}-{number:04d}"
                futures.append(pool.submit(buy, port, number, payload, cid, timeout, run_started))
            for future in as_completed(futures):
                result = future.result()
                print(json.dumps(result, ensure_ascii=False), file=stream, flush=True)
                totals[result["status_http"] or "sem resposta"] += 1

    summary = ", ".join(f"{code}: {total}" for code, total in sorted(totals.items(), key=lambda item: str(item[0])))
    print(f"{version} | {count} compras | concorrência {workers} | {summary} | {output}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("versao", choices=VERSIONS)
    parser.add_argument("--compras", type=int, default=120)
    parser.add_argument("--concorrencia", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=30, help="Espera do cliente em segundos")
    parser.add_argument("--saida", type=Path, required=True, help="Novo arquivo JSONL para a execução")
    args = parser.parse_args()
    if not 1 <= args.concorrencia <= args.compras:
        parser.error("use 1 <= concorrência <= compras")
    if not isfinite(args.timeout) or args.timeout <= 0:
        parser.error("o timeout deve ser finito e positivo")
    try:
        run(args.versao, args.compras, args.concorrencia, args.timeout, args.saida)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
