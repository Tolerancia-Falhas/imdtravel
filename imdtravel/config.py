import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    airlineshub_url: str
    exchange_url: str
    fidelity_url: str
    sales_dir: Path


def load_settings() -> Settings:
    return Settings(
        airlineshub_url=os.getenv("AIRLINESHUB_URL", "http://airlineshub:8080"),
        exchange_url=os.getenv("EXCHANGE_URL", "http://exchange:8080"),
        fidelity_url=os.getenv("FIDELITY_URL", "http://fidelity:8080"),
        sales_dir=Path(os.getenv("SALES_DIR", "data")),
    )
