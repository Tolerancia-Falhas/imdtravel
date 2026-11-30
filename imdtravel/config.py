import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    airlineshub_url: str
    exchange_url: str
    fidelity_url: str
    sales_dir: Path
    purchase_timeout_ms: int = 5000
    purchase_response_margin_ms: int = 250


def load_settings() -> Settings:
    purchase_timeout_ms = int(os.getenv("PURCHASE_TIMEOUT_MS", "5000"))
    purchase_response_margin_ms = int(os.getenv("PURCHASE_RESPONSE_MARGIN_MS", "250"))
    if not 0 < purchase_response_margin_ms < purchase_timeout_ms <= 5000:
        raise ValueError(
            "Configuração inválida: 0 < PURCHASE_RESPONSE_MARGIN_MS < PURCHASE_TIMEOUT_MS <= 5000"
        )
    return Settings(
        airlineshub_url=os.getenv("AIRLINESHUB_URL", "http://airlineshub:8080"),
        exchange_url=os.getenv("EXCHANGE_URL", "http://exchange:8080"),
        fidelity_url=os.getenv("FIDELITY_URL", "http://fidelity:8080"),
        sales_dir=Path(os.getenv("SALES_DIR", "data")),
        purchase_timeout_ms=purchase_timeout_ms,
        purchase_response_margin_ms=purchase_response_margin_ms,
    )
