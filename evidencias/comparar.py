"""Gera a tabela de comparação a partir das duas execuções oficiais."""

import json
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def read_run(folder: str, version: str) -> tuple[dict, list[dict], dict]:
    directory = ROOT / folder
    with (directory / "compras.jsonl").open(encoding="utf-8") as stream:
        metadata = json.loads(stream.readline())
        purchases = sorted((json.loads(line) for line in stream), key=lambda row: row["numero"])
    metrics = json.loads((directory / "compras.metricas.json").read_text(encoding="utf-8"))
    count = metadata["compras"]
    if metadata["versao"] != version or [row["numero"] for row in purchases] != list(range(1, count + 1)):
        raise ValueError(f"Dados de compras incompletos ou duplicados para {version}")
    codes = Counter(str(row["status_http"] or "sem_resposta") for row in purchases)
    if metrics["compras_tentadas"] != count or codes != metrics["respostas_por_codigo"]:
        raise ValueError(f"Métricas incompatíveis com as respostas de {version}")
    return metadata, purchases, metrics


def milliseconds(value: float) -> str:
    return f"{value:,.3f}".translate(str.maketrans(",.", ".,")) + " ms"


def table() -> str:
    before, before_rows, baseline = read_run("baseline", "BASELINE")
    after, after_rows, tolerant = read_run("fault-tolerant", "FAULT-TOLERANT")
    for parameter in ("compras", "concorrencia", "timeout_s", "catalogo", "falhas"):
        if before[parameter] != after[parameter]:
            raise ValueError(f"As execuções têm valores diferentes para {parameter}")
    if [row["pedido"] for row in before_rows] != [row["pedido"] for row in after_rows]:
        raise ValueError("As execuções têm sequências de compras diferentes")

    rows = [
        "| Métrica | BASELINE | FAULT-TOLERANT |",
        "|---|---:|---:|",
        f"| Compras tentadas | {baseline['compras_tentadas']} | {tolerant['compras_tentadas']} |",
    ]
    baseline_codes = baseline["respostas_por_codigo"]
    tolerant_codes = tolerant["respostas_por_codigo"]
    codes = ({"200", "201", "409", "500", "502", "503", "504"} | baseline_codes.keys() | tolerant_codes.keys())
    for code in sorted(codes - {"sem_resposta"}):
        label = "Compras confirmadas" if code == "201" else "Respostas"
        rows.append(f"| {label} `{code}` | {baseline_codes.get(code, 0)} | {tolerant_codes.get(code, 0)} |")
    rows.append(
        f"| Tentativas sem resposta | {baseline_codes.get('sem_resposta', 0)} | {tolerant_codes.get('sem_resposta', 0)} |"
    )
    for key, label in (("medio", "Tempo médio"), ("p95", "p95"), ("maximo", "Tempo máximo")):
        rows.append(
            f"| {label} no cliente | {milliseconds(baseline['tempo_ms'][key])} "
            f"| {milliseconds(tolerant['tempo_ms'][key])} |"
        )
    for key, label in (
        ("acima_de_5000_ms", "Compras acima de 5 s"),
        ("assentos_consumidos", "Assentos consumidos"),
        ("vendas_registradas", "Vendas em `/sales`"),
        ("vendas_invalidas", "Vendas em `/sales` com valor inválido"),
        ("assentos_consumidos_sem_registro", "Assentos consumidos sem registro em `/sales`"),
        ("confirmacoes_201_enviadas_pelo_airlineshub", "Confirmações `201` enviadas pelo AirlinesHub"),
        ("bonus_devidos_por_assento_consumido", "Bônus devidos por assento consumido"),
        ("bonus_creditados", "Bônus creditados em `/points`"),
        ("pontos_creditados", "Total de pontos creditados"),
    ):
        rows.append(f"| {label} | {baseline[key]} | {tolerant[key]} |")
    return "\n".join(rows)


if __name__ == "__main__":
    try:
        print(table())
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
