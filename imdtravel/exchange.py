import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from threading import Lock
from typing import Any, Literal

DEGRADATION_EXCHANGE_CACHE = "exchange-rate-cached"


@dataclass(frozen=True)
class ExchangeQuote:
    rate: Decimal
    as_of: str
    as_of_dt: datetime


@dataclass(frozen=True)
class CacheLookupResult:
    status: Literal["hit", "empty", "expired"]
    quote: ExchangeQuote | None
    age_sec: float | None


class InvalidExchangeResponse(ValueError):
    def __init__(
        self,
        reason: str,
        detail: str,
        *,
        raw_rate: str | None = None,
        raw_as_of: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.raw_rate = raw_rate
        self.raw_as_of = raw_as_of


def _summarize(value: Any, limit: int = 80) -> str:
    text = repr(value)
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _reject_json_constant(constant: str) -> Any:
    raise InvalidExchangeResponse(
        "rate-not-finite",
        f"Constante JSON não finita recebida do Exchange: {constant}",
        raw_rate=constant,
    )


def parse_exchange_json(text: str) -> Any:
    try:
        return json.loads(
            text,
            parse_float=Decimal,
            parse_constant=_reject_json_constant,
        )
    except InvalidExchangeResponse:
        raise
    except (ValueError, TypeError) as exc:
        raise InvalidExchangeResponse(
            "invalid-json",
            f"JSON inválido recebido do Exchange: {exc}",
        ) from exc


def validate_exchange_payload(
    payload: Any,
    *,
    min_rate: Decimal,
    max_rate: Decimal,
) -> ExchangeQuote:
    if not isinstance(payload, dict):
        raise InvalidExchangeResponse(
            "invalid-payload",
            f"Corpo de /convert deve ser um objeto JSON, recebido {type(payload).__name__}",
        )

    raw_rate = payload.get("rate")
    raw_as_of = payload.get("asOf")
    raw_rate_summary = _summarize(raw_rate) if "rate" in payload else None
    raw_as_of_summary = _summarize(raw_as_of) if "asOf" in payload else None

    if "rate" not in payload:
        raise InvalidExchangeResponse(
            "rate-missing",
            "Campo rate ausente na resposta de /convert",
            raw_as_of=raw_as_of_summary,
        )

    if isinstance(raw_rate, bool) or not isinstance(raw_rate, (int, float, Decimal)):
        raise InvalidExchangeResponse(
            "rate-not-numeric",
            f"Taxa inválida (não numérica): {raw_rate_summary}",
            raw_rate=raw_rate_summary,
            raw_as_of=raw_as_of_summary,
        )

    if isinstance(raw_rate, float):
        if not math.isfinite(raw_rate):
            raise InvalidExchangeResponse(
                "rate-not-finite",
                f"Taxa não finita: {raw_rate_summary}",
                raw_rate=raw_rate_summary,
                raw_as_of=raw_as_of_summary,
            )
        rate = Decimal(str(raw_rate))
    else:
        rate = Decimal(raw_rate)

    if not rate.is_finite():
        raise InvalidExchangeResponse(
            "rate-not-finite",
            f"Taxa não finita: {raw_rate_summary}",
            raw_rate=raw_rate_summary,
            raw_as_of=raw_as_of_summary,
        )

    if rate < min_rate or rate > max_rate:
        raise InvalidExchangeResponse(
            "rate-out-of-range",
            f"Taxa {rate} fora do intervalo permitido [{min_rate}, {max_rate}]",
            raw_rate=raw_rate_summary,
            raw_as_of=raw_as_of_summary,
        )

    if not isinstance(raw_as_of, str) or not raw_as_of or raw_as_of != raw_as_of.strip():
        raise InvalidExchangeResponse(
            "asof-invalid",
            f"Campo asOf inválido: {raw_as_of_summary}",
            raw_rate=raw_rate_summary,
            raw_as_of=raw_as_of_summary,
        )

    if "T" not in raw_as_of and "t" not in raw_as_of:
        raise InvalidExchangeResponse(
            "asof-invalid",
            f"Campo asOf deve conter data e hora em ISO-8601: {raw_as_of_summary}",
            raw_rate=raw_rate_summary,
            raw_as_of=raw_as_of_summary,
        )

    try:
        as_of_dt = datetime.fromisoformat(raw_as_of)
    except ValueError as exc:
        raise InvalidExchangeResponse(
            "asof-invalid",
            f"Campo asOf não é um ISO-8601 válido: {raw_as_of_summary}",
            raw_rate=raw_rate_summary,
            raw_as_of=raw_as_of_summary,
        ) from exc

    if as_of_dt.tzinfo is None or as_of_dt.utcoffset() is None:
        raise InvalidExchangeResponse(
            "asof-invalid",
            f"Campo asOf deve incluir fuso horário ISO-8601: {raw_as_of_summary}",
            raw_rate=raw_rate_summary,
            raw_as_of=raw_as_of_summary,
        )

    return ExchangeQuote(
        rate=rate,
        as_of=raw_as_of,
        as_of_dt=as_of_dt.astimezone(UTC),
    )


class ExchangeRateCache:
    """Cache em memória da última taxa de câmbio válida, seguro sob concorrência."""

    def __init__(
        self,
        max_age_sec: float,
        *,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if not (math.isfinite(max_age_sec) and max_age_sec > 0):
            raise ValueError("max_age_sec deve ser finito e maior que zero")
        self._max_age_sec = float(max_age_sec)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._lock = Lock()
        self._entry: ExchangeQuote | None = None

    @property
    def max_age_sec(self) -> float:
        return self._max_age_sec

    def update(self, quote: ExchangeQuote) -> None:
        with self._lock:
            if self._entry is None or quote.as_of_dt >= self._entry.as_of_dt:
                self._entry = quote

    def get_usable(self, *, now: datetime | None = None) -> CacheLookupResult:
        current_time = now or self._now_fn()
        with self._lock:
            entry = self._entry

        if entry is None:
            return CacheLookupResult(status="empty", quote=None, age_sec=None)

        age_sec = (current_time - entry.as_of_dt).total_seconds()
        if age_sec <= self._max_age_sec:
            return CacheLookupResult(
                status="hit",
                quote=entry,
                age_sec=round(max(0.0, age_sec), 3),
            )
        return CacheLookupResult(
            status="expired",
            quote=entry,
            age_sec=round(age_sec, 3),
        )
