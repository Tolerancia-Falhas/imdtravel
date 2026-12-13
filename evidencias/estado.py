"""Consulta o estado final pela rede interna do Docker Compose."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen


def get(service: str, path: str, *, empty_on_not_found: bool = False):
    url = f"http://{service}:8080{path}"
    for attempt in range(3):
        try:
            with urlopen(url, timeout=7) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 404 and empty_on_not_found:
                return {"entries": []}
            raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            sleep(1)


def points(user: str) -> dict:
    result = get("fidelity", "/points?" + urlencode({"user": user}), empty_on_not_found=True)
    return {"user": user, "entries": result["entries"]}


def stock(pair: tuple[str, str]) -> dict:
    flight, day = pair
    query = urlencode({"flight": flight, "day": day})
    result = get("airlineshub", "/flight?" + query)
    return {"flight": flight, "day": day, "restantes": result["seatsAvailable"]}


if __name__ == "__main__":
    spec = json.load(sys.stdin)
    started = datetime.now(UTC).isoformat()
    sales = get("127.0.0.1", "/sales")
    with ThreadPoolExecutor(max_workers=8) as pool:
        credits = list(pool.map(points, spec["usuarios"]))
        inventory = list(pool.map(stock, spec["voos"]))
    print(json.dumps({
        "inicio_coleta_utc": started,
        "fim_coleta_utc": datetime.now(UTC).isoformat(),
        "vendas": sales,
        "pontos_por_usuario": credits,
        "estoque": inventory,
    }))
