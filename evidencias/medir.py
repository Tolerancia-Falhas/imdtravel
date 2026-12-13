"""Salva o estado final e calcula as métricas de uma execução da Parte 3."""

import argparse
import json
import subprocess
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from math import ceil
from pathlib import Path
from statistics import mean

from ambiente import VERSIONS
from compras import compose_output


CENT = Decimal("0.01")
DEADLINE_MS = 5000


def collect_state(version: str, catalog: dict, purchases: list[dict]) -> dict:
    start = date.fromisoformat(catalog["inicio"])
    pairs = [
        (flight.strip(), (start + timedelta(days=offset)).isoformat())
        for flight in catalog["voos"] for offset in range(catalog["dias"])
    ]
    spec = {"voos": pairs, "usuarios": sorted({row["pedido"]["user"] for row in purchases})}
    source = Path(__file__).with_name("estado.py").read_text(encoding="utf-8")
    output = compose_output(version, "exec", "-T", "imdtravel", "python", "-c", source, data=json.dumps(spec))
    state = json.loads(output)
    for row in state["estoque"]:
        row["inicial"] = catalog["assentos"]
    return state


def sales_outside_rate(sales: list[dict], minimum: Decimal, maximum: Decimal) -> list[str]:
    outliers = []
    for sale in sales:
        usd = Decimal(str(sale["valueUSD"]))
        brl = Decimal(str(sale["valueBRL"]))
        lowest = (usd * minimum).quantize(CENT, rounding=ROUND_HALF_UP)
        highest = (usd * maximum).quantize(CENT, rounding=ROUND_HALF_UP)
        if not lowest <= brl <= highest:
            outliers.append(sale["correlationId"])
    return outliers


def measure(purchases: list[dict], state: dict, logs_path: Path,
            minimum: Decimal, maximum: Decimal) -> dict:
    cids = {row["cid"] for row in purchases}
    with logs_path.open(encoding="utf-8") as stream:
        events = [json.loads(line) for line in stream if line.lstrip().startswith("{")]
    completed_sells = [
        event for event in events
        if event.get("cid") in cids and event.get("svc") == "airlineshub" and event.get("path") == "/sell"
        and (
            (event.get("event") == "resposta.enviada" and event.get("status") == 201)
            or (event.get("event") == "resposta.omitida" and event.get("statusOmitido") == 201)
        )
    ]
    sent_confirmations = sum(event["event"] == "resposta.enviada" for event in completed_sells)
    sales = state["vendas"]
    if any(sale["correlationId"] not in cids for sale in sales):
        raise ValueError("O /sales contém uma venda de fora desta execução")
    consumed = sum(row["inicial"] - row["restantes"] for row in state["estoque"])
    if len(completed_sells) != consumed or len(sales) > consumed:
        raise ValueError(
            f"Estoque, logs e vendas não conciliados: {consumed} baixas, "
            f"{len(completed_sells)} vendas no AirlinesHub, {len(sales)} vendas no IMDTravel"
        )
    credits = [
        entry for person in state["pontos_por_usuario"] for entry in person["entries"]
        if entry.get("cid") in cids
    ]
    durations = sorted(row["duracao_ms"] for row in purchases)
    codes = Counter(str(row["status_http"] or "sem_resposta") for row in purchases)
    invalid_sales = sales_outside_rate(sales, minimum, maximum)
    return {
        "compras_tentadas": len(purchases),
        "compras_concluidas_201": codes["201"],
        "respostas_por_codigo": dict(sorted(codes.items())),
        "tempo_ms": {
            "medio": round(mean(durations), 3),
            "p95": durations[ceil(0.95 * len(durations)) - 1],
            "maximo": durations[-1],
        },
        "acima_de_5000_ms": sum(duration > DEADLINE_MS for duration in durations),
        "assentos_consumidos": consumed,
        "vendas_registradas": len(sales),
        "vendas_invalidas": len(invalid_sales),
        "ids_das_vendas_invalidas": invalid_sales,
        "assentos_consumidos_sem_registro": consumed - len(sales),
        "bonus_devidos_por_assento_consumido": consumed,
        "confirmacoes_201_enviadas_pelo_airlineshub": sent_confirmations,
        "bonus_creditados": len(credits),
        "pontos_creditados": sum(entry["bonus"] for entry in credits),
        "faixa_cambio": [str(minimum), str(maximum)],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("versao", choices=VERSIONS)
    parser.add_argument("compras", type=Path)
    args = parser.parse_args()
    try:
        with args.compras.open(encoding="utf-8") as stream:
            metadata = json.loads(stream.readline())
            purchases = [json.loads(line) for line in stream]
        if metadata["versao"] != args.versao or not purchases or len(purchases) != metadata["compras"]:
            raise ValueError("A tag e a quantidade de compras devem corresponder à execução")

        minimum, maximum = map(Decimal, compose_output(
            args.versao, "exec", "-T", "exchange", "printenv", "EXCHANGE_MIN", "EXCHANGE_MAX",
        ).splitlines())
        state = collect_state(args.versao, metadata["catalogo"], purchases)
        metrics = measure(purchases, state, args.compras.with_suffix(".logs.txt"), minimum, maximum)
        for name, value in (("estado", state), ("metricas", metrics)):
            path = args.compras.with_suffix(f".{name}.json")
            with path.open("x", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
