"""Sobe as versões entregues do IMDTravel nas mesmas condições."""

import argparse
import json
import os
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ("BASELINE", "FAULT-TOLERANT")
FAULT_OPERATIONS = {
    "airlineshub": ("FLIGHT", "SELL"),
    "exchange": ("CONVERT",),
    "fidelity": ("BONUS",),
}
FAULT_VARIABLES = {
    service: tuple(f"FAULT_{operation}_{setting}"
                   for operation in operations for setting in ("P", "TTL_SEC"))
    for service, operations in FAULT_OPERATIONS.items()
}
FAULTS_OFF = {
    variable: "0" for variables in FAULT_VARIABLES.values() for variable in variables
}
FAULT_PROFILE = Path(__file__).with_name("falhas-juntas.json")


def project_name(version: str) -> str:
    return f"imdtravel-parte3-{version.lower()}"


def compose_command(directory: Path, project: str) -> list[str]:
    return [
        "docker", "compose", "--project-name", project,
        "--file", str(directory / "compose.yml"),
        "--file", str(directory / "compose.local.json"),
    ]


def check_initial_state(compose, base_url: str, *, faults_enabled: bool) -> None:
    with urlopen(f"{base_url}/health", timeout=5) as response:
        health = json.load(response)["status"]
    with urlopen(f"{base_url}/sales", timeout=5) as response:
        sales = json.load(response)
    if health != "ok" or sales != []:
        raise RuntimeError(f"Estado inicial inesperado: health={health!r}, /sales={sales!r}")

    if faults_enabled:
        print("GET /health: ok | GET /sales: [] | estoque inicial no AirlinesHub recém-criado")
        return

    flights = compose("exec", "-T", "airlineshub", "printenv", "CATALOG_FLIGHTS", capture=True)
    day = compose("exec", "-T", "airlineshub", "printenv", "CATALOG_START_DATE", capture=True)
    seats = int(compose("exec", "-T", "airlineshub", "printenv", "CATALOG_SEATS", capture=True))
    flight = flights.split(",")[0]
    query = urlencode({"flight": flight, "day": day})
    stock = compose("exec", "-T", "airlineshub", "curl", "-fsS", "--max-time", "5",
                    f"http://127.0.0.1:8080/flight?{query}", capture=True)
    available = json.loads(stock)["seatsAvailable"]
    if available != seats:
        raise RuntimeError(f"Estoque inesperado em {flight}/{day}: {available} de {seats}")
    print(f"GET /health: {health} | GET /sales: [] | {flight}/{day}: {available}/{seats} assentos")


def run(action: str, version: str, directory: Path, *, faults_enabled: bool) -> None:
    project = project_name(version)
    shared_compose = subprocess.check_output(
        ["git", "show", "FAULT-TOLERANT:docker-compose.yml"], cwd=ROOT,
    )
    (directory / "compose.yml").write_bytes(shared_compose)

    source = directory / "src"
    build = {"context": str(source)}
    override = {"services": {"imdtravel": {"build": build}}}
    if certificate := os.getenv("IMDTRAVEL_PIP_CA"):
        build["secrets"] = ["pip_ca"]
        override["secrets"] = {"pip_ca": {"file": str(Path(certificate).resolve())}}
    (directory / "compose.local.json").write_text(json.dumps(override), encoding="utf-8")

    faults = FAULTS_OFF
    if faults_enabled and action == "subir":
        faults = json.loads(FAULT_PROFILE.read_text(encoding="utf-8"))
        if not isinstance(faults, dict) or faults.keys() != FAULTS_OFF.keys() or any(
            not 0 < float(value) <= 1 for key, value in faults.items() if key.endswith("_P")
        ):
            raise ValueError("falhas-juntas.json precisa definir as oito variáveis e ligar as quatro falhas")
    environment = {
        **os.environ, **{key: str(value) for key, value in faults.items()},
        "IMAGE_TAG": "parte2", "IMDTRAVEL_HOST_PORT": "0",
    }
    command = compose_command(directory, project)

    def compose(*args: str, capture: bool = False) -> str:
        result = subprocess.run(
            [*command, *args], cwd=directory, env=environment, check=True,
            stdout=subprocess.PIPE if capture else None, text=True, encoding="utf-8",
        )
        return result.stdout.strip() if capture else ""

    if action == "parar":
        compose("down", "--volumes")
        return

    containers = compose("ps", "--all", "--quiet", capture=True)
    volumes = subprocess.check_output(
        ["docker", "volume", "ls", "--quiet", "--filter", f"label=com.docker.compose.project={project}"],
        text=True,
    ).strip()
    if containers or volumes:
        raise RuntimeError(f"O projeto {project} já tem recursos. Use 'parar {version}' para limpar o teste.")

    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", f"refs/tags/{version}^{{commit}}"], cwd=ROOT, text=True,
    ).strip()
    archive = directory / "fonte.tar"
    subprocess.run(
        ["git", "archive", "--format=tar", "-o", str(archive), commit,
         "Dockerfile", ".dockerignore", "requirements.txt", "imdtravel"],
        cwd=ROOT, check=True,
    )
    with tarfile.open(archive) as bundle:
        bundle.extractall(source, filter="data")

    compose("up", "-d", "--build", "--wait", "--wait-timeout", "90")
    address = compose("port", "imdtravel", "8080", capture=True)
    base_url = f"http://{address}"
    check_initial_state(compose, base_url, faults_enabled=faults_enabled)
    print(f"{version} ({commit}) | projeto {project} | {base_url}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("acao", choices=("subir", "parar"))
    parser.add_argument("versao", choices=VERSIONS)
    parser.add_argument("--falhas", action="store_true", help="Liga as quatro falhas ao subir o ambiente")
    args = parser.parse_args()
    try:
        with TemporaryDirectory(prefix="imdtravel-parte3-") as temporary:
            run(args.acao, args.versao, Path(temporary), faults_enabled=args.falhas)
    except (OSError, subprocess.CalledProcessError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
