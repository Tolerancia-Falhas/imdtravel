import math
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    airlineshub_url: str
    exchange_url: str
    fidelity_url: str
    sales_dir: Path
    purchase_timeout_ms: int = 5000
    purchase_response_margin_ms: int = 250
    exchange_rate_min: Decimal = Decimal("5.0")
    exchange_rate_max: Decimal = Decimal("6.0")
    exchange_cache_max_age_sec: float = 60.0
    flight_timeout_ms: int = 1500
    flight_cache_max_age_sec: float = 300.0
    flight_reserve_ms: int = 1500
    sell_timeout_ms: int = 2500
    bonus_timeout_ms: int = 1000
    bonus_retry_interval_sec: float = 2.0
    circuit_failure_threshold: int = 3
    circuit_open_sec: float = 5.0


def _parse_decimal_env(name: str, default: str) -> Decimal:
    raw = os.getenv(name, default)
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"Configuração inválida: {name}={raw!r} não é um decimal válido") from exc
    if not value.is_finite():
        raise ValueError(f"Configuração inválida: {name} deve ser finito")
    return value


def load_settings() -> Settings:
    purchase_timeout_ms = int(os.getenv("PURCHASE_TIMEOUT_MS", "5000"))
    purchase_response_margin_ms = int(os.getenv("PURCHASE_RESPONSE_MARGIN_MS", "250"))
    if not 0 < purchase_response_margin_ms < purchase_timeout_ms <= 5000:
        raise ValueError(
            "Configuração inválida: 0 < PURCHASE_RESPONSE_MARGIN_MS < PURCHASE_TIMEOUT_MS <= 5000"
        )

    exchange_rate_min = _parse_decimal_env("EXCHANGE_RATE_MIN", "5.0")
    exchange_rate_max = _parse_decimal_env("EXCHANGE_RATE_MAX", "6.0")
    if not (Decimal("0") < exchange_rate_min <= exchange_rate_max):
        raise ValueError(
            "Configuração inválida: 0 < EXCHANGE_RATE_MIN <= EXCHANGE_RATE_MAX"
        )

    exchange_cache_max_age_sec = float(os.getenv("EXCHANGE_CACHE_MAX_AGE_SEC", "60"))
    if not (math.isfinite(exchange_cache_max_age_sec) and exchange_cache_max_age_sec > 0):
        raise ValueError(
            "Configuração inválida: EXCHANGE_CACHE_MAX_AGE_SEC deve ser finito e maior que 0"
        )

    effective_budget_ms = purchase_timeout_ms - purchase_response_margin_ms
    flight_timeout_ms = int(os.getenv("FLIGHT_TIMEOUT_MS", "1500"))
    if not 0 < flight_timeout_ms <= effective_budget_ms:
        raise ValueError(
            "Configuração inválida: 0 < FLIGHT_TIMEOUT_MS <= PURCHASE_TIMEOUT_MS - PURCHASE_RESPONSE_MARGIN_MS"
        )

    flight_cache_max_age_sec = float(os.getenv("FLIGHT_CACHE_MAX_AGE_SEC", "300"))
    if not (math.isfinite(flight_cache_max_age_sec) and flight_cache_max_age_sec > 0):
        raise ValueError(
            "Configuração inválida: FLIGHT_CACHE_MAX_AGE_SEC deve ser finito e maior que 0"
        )

    flight_reserve_ms = int(os.getenv("FLIGHT_RESERVE_MS", "1500"))
    if not 0 < flight_reserve_ms < effective_budget_ms:
        raise ValueError(
            "Configuração inválida: 0 < FLIGHT_RESERVE_MS < PURCHASE_TIMEOUT_MS - PURCHASE_RESPONSE_MARGIN_MS"
        )

    sell_timeout_ms = int(os.getenv("SELL_TIMEOUT_MS", "2500"))
    if not 0 < sell_timeout_ms <= effective_budget_ms:
        raise ValueError(
            "Configuração inválida: 0 < SELL_TIMEOUT_MS <= PURCHASE_TIMEOUT_MS - PURCHASE_RESPONSE_MARGIN_MS"
        )

    bonus_timeout_ms = int(os.getenv("BONUS_TIMEOUT_MS", "1000"))
    if not 0 < bonus_timeout_ms <= effective_budget_ms:
        raise ValueError(
            "Configuração inválida: 0 < BONUS_TIMEOUT_MS <= PURCHASE_TIMEOUT_MS - PURCHASE_RESPONSE_MARGIN_MS"
        )

    bonus_retry_interval_sec = float(os.getenv("BONUS_RETRY_INTERVAL_SEC", "2"))
    if not (math.isfinite(bonus_retry_interval_sec) and bonus_retry_interval_sec > 0):
        raise ValueError(
            "Configuração inválida: BONUS_RETRY_INTERVAL_SEC deve ser finito e maior que 0"
        )

    circuit_failure_threshold = int(os.getenv("CIRCUIT_FAILURE_THRESHOLD", "3"))
    if circuit_failure_threshold < 1:
        raise ValueError("Configuração inválida: CIRCUIT_FAILURE_THRESHOLD deve ser pelo menos 1")

    circuit_open_sec = float(os.getenv("CIRCUIT_OPEN_SEC", "5"))
    if not (math.isfinite(circuit_open_sec) and circuit_open_sec > 0):
        raise ValueError(
            "Configuração inválida: CIRCUIT_OPEN_SEC deve ser finito e maior que 0"
        )

    return Settings(
        airlineshub_url=os.getenv("AIRLINESHUB_URL", "http://airlineshub:8080"),
        exchange_url=os.getenv("EXCHANGE_URL", "http://exchange:8080"),
        fidelity_url=os.getenv("FIDELITY_URL", "http://fidelity:8080"),
        sales_dir=Path(os.getenv("SALES_DIR", "data")),
        purchase_timeout_ms=purchase_timeout_ms,
        purchase_response_margin_ms=purchase_response_margin_ms,
        exchange_rate_min=exchange_rate_min,
        exchange_rate_max=exchange_rate_max,
        exchange_cache_max_age_sec=exchange_cache_max_age_sec,
        flight_timeout_ms=flight_timeout_ms,
        flight_cache_max_age_sec=flight_cache_max_age_sec,
        flight_reserve_ms=flight_reserve_ms,
        sell_timeout_ms=sell_timeout_ms,
        bonus_timeout_ms=bonus_timeout_ms,
        bonus_retry_interval_sec=bonus_retry_interval_sec,
        circuit_failure_threshold=circuit_failure_threshold,
        circuit_open_sec=circuit_open_sec,
    )
