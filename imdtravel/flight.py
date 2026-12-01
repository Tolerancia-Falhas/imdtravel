import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from threading import Lock
from time import monotonic
from typing import Any, Literal

DEGRADATION_FLIGHT_CACHE = "flight-price-cached"


@dataclass(frozen=True)
class FlightQuote:
    flight: str
    day: str
    price_usd: Decimal
    seats_available: int


@dataclass(frozen=True)
class FlightPriceEntry:
    flight: str
    day: str
    price_usd: Decimal
    cached_at: float
    cached_at_iso: str


@dataclass(frozen=True)
class FlightCacheLookupResult:
    status: Literal["hit", "miss", "expired"]
    entry: FlightPriceEntry | None
    age_sec: float | None


class InvalidFlightResponse(ValueError):
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def _reject_json_constant(constant: str) -> Any:
    raise InvalidFlightResponse(
        "price-not-finite",
        f"Constante JSON não finita recebida do AirlinesHub: {constant}",
    )


def parse_flight_payload(text: str, *, flight: str, day: str) -> FlightQuote:
    try:
        payload = json.loads(
            text,
            parse_float=Decimal,
            parse_constant=_reject_json_constant,
        )
    except InvalidFlightResponse:
        raise
    except (ValueError, TypeError) as exc:
        raise InvalidFlightResponse(
            "invalid-json",
            f"JSON inválido recebido do AirlinesHub: {exc}",
        ) from exc

    if not isinstance(payload, dict):
        raise InvalidFlightResponse(
            "invalid-payload",
            f"Corpo de /flight deve ser um objeto JSON, recebido {type(payload).__name__}",
        )

    raw_price = payload.get("priceUSD")
    if isinstance(raw_price, bool) or not isinstance(raw_price, (int, float, Decimal)):
        raise InvalidFlightResponse("price-invalid", f"Campo priceUSD inválido: {raw_price!r}")
    price_usd = Decimal(str(raw_price)) if isinstance(raw_price, float) else Decimal(raw_price)
    if not price_usd.is_finite() or price_usd <= 0:
        raise InvalidFlightResponse("price-invalid", f"Campo priceUSD fora do esperado: {price_usd}")

    raw_seats = payload.get("seatsAvailable")
    if isinstance(raw_seats, bool) or not isinstance(raw_seats, int) or raw_seats < 0:
        raise InvalidFlightResponse("seats-invalid", f"Campo seatsAvailable inválido: {raw_seats!r}")

    return FlightQuote(
        flight=flight,
        day=day,
        price_usd=price_usd,
        seats_available=raw_seats,
    )


class FlightPriceCache:
    """Cache em memória de priceUSD indexado estritamente pelo par (flight, day)."""

    def __init__(
        self,
        max_age_sec: float,
        *,
        clock_fn: Callable[[], float] | None = None,
        now_iso_fn: Callable[[], str] | None = None,
    ) -> None:
        if not (math.isfinite(max_age_sec) and max_age_sec > 0):
            raise ValueError("max_age_sec deve ser finito e maior que zero")
        self._max_age_sec = float(max_age_sec)
        self._clock_fn = clock_fn or monotonic
        self._now_iso_fn = now_iso_fn or (
            lambda: datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        )
        self._lock = Lock()
        self._entries: dict[tuple[str, str], FlightPriceEntry] = {}

    @property
    def max_age_sec(self) -> float:
        return self._max_age_sec

    def update(self, flight: str, day: str, price_usd: Decimal) -> FlightPriceEntry:
        entry = FlightPriceEntry(
            flight=flight,
            day=day,
            price_usd=price_usd,
            cached_at=self._clock_fn(),
            cached_at_iso=self._now_iso_fn(),
        )
        with self._lock:
            self._entries[(flight, day)] = entry
        return entry

    def invalidate(self, flight: str, day: str) -> None:
        with self._lock:
            self._entries.pop((flight, day), None)

    def get_usable(self, flight: str, day: str) -> FlightCacheLookupResult:
        now = self._clock_fn()
        with self._lock:
            entry = self._entries.get((flight, day))

        if entry is None:
            return FlightCacheLookupResult(status="miss", entry=None, age_sec=None)

        age_sec = now - entry.cached_at
        if age_sec <= self._max_age_sec:
            return FlightCacheLookupResult(
                status="hit",
                entry=entry,
                age_sec=round(max(0.0, age_sec), 3),
            )
        return FlightCacheLookupResult(
            status="expired",
            entry=entry,
            age_sec=round(age_sec, 3),
        )
