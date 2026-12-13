"""Salva os logs da execução e confirma que as quatro falhas atingiram a carga."""

import argparse
import json
import subprocess
from pathlib import Path

from ambiente import FAULT_PROFILE, VERSIONS
from compras import compose_output


def collect(version: str, purchases_path: Path) -> None:
    with purchases_path.open(encoding="utf-8") as stream:
        metadata = json.loads(stream.readline())
        purchases = [json.loads(line) for line in stream]
    profile = json.loads(FAULT_PROFILE.read_text(encoding="utf-8"))
    if metadata["versao"] != version or metadata["falhas"] != profile:
        raise ValueError("A carga deve usar a tag indicada e o perfil falhas-juntas.json")
    cids = {purchase["cid"] for purchase in purchases}
    if len(purchases) != metadata["compras"] or len(cids) != len(purchases):
        raise ValueError("Arquivo de compras incompleto ou com IDs repetidos")

    logs_path = purchases_path.with_suffix(".logs.txt")
    summary_path = purchases_path.with_suffix(".falhas.json")
    logs = compose_output(version, "logs", "--no-color", "--no-log-prefix")
    with logs_path.open("x", encoding="utf-8") as stream:
        stream.write(logs + "\n")

    events = [
        json.loads(line) for line in logs.splitlines()
        if line.lstrip().startswith("{")
    ]
    matches = {
        "tempo": [], "resposta": [], "omissao": [], "crash": [],
    }
    for event in events:
        if event.get("cid") not in cids:
            continue
        service, name, kind = event.get("svc"), event.get("event"), event.get("tipo")
        if (service, name, kind) == ("airlineshub", "falha.aplicada", "tempo"):
            matches["tempo"].append(event)
        elif (service, name) == ("exchange", "falha.corrupcao"):
            matches["resposta"].append(event)
        elif (service, name, event.get("path")) == ("airlineshub", "resposta.omitida", "/sell"):
            matches["omissao"].append(event)
        elif (service, name, kind) == ("fidelity", "falha.aplicada", "crash"):
            matches["crash"].append(event)

    crash_window_ends = {event["fimJanela"] for event in matches["crash"]}
    crash_windows = sum(
        event.get("svc") == "fidelity" and event.get("event") == "falha.crash.inicio"
        and event.get("fimJanela") in crash_window_ends
        for event in events
    )
    summary = {
        "execucao": metadata,
        "compras_afetadas_por_falha": {
            fault: len({event["cid"] for event in group}) for fault, group in matches.items()
        },
        "janelas_de_crash": crash_windows,
        "amostras": {fault: group[:2] for fault, group in matches.items()},
    }
    with summary_path.open("x", encoding="utf-8") as stream:
        json.dump(summary, stream, ensure_ascii=False, indent=2)
        stream.write("\n")

    counts = summary["compras_afetadas_por_falha"]
    print(f"{version} | {counts} | janelas de crash: {crash_windows}")
    if min(counts[fault] for fault in ("tempo", "resposta", "omissao")) < 2 or crash_windows < 2:
        raise RuntimeError("A execução precisa de pelo menos duas ocorrências de cada falha")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("versao", choices=VERSIONS)
    parser.add_argument("compras", type=Path, help="Arquivo JSONL gerado por compras.py")
    args = parser.parse_args()
    try:
        collect(args.versao, args.compras)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
