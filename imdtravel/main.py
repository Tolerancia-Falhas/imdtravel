import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

import requests
from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from .config import load_settings
from .logging import configure_logging, current_cid, log_event
from .sales import Sale, SalesStore

CENT = Decimal("0.01")

configure_logging()


def _dumps_decimal_json(value: Any) -> str:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        items = ",".join(
            f"{json.dumps(k, ensure_ascii=False)}:{_dumps_decimal_json(v)}"
            for k, v in value.items()
        )
        return "{" + items + "}"
    if isinstance(value, list):
        return "[" + ",".join(_dumps_decimal_json(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False)


class DecimalJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return _dumps_decimal_json(content).encode("utf-8")


class BuyTicketRequest(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, str_min_length=1)

    flight: str
    day: str = Field(json_schema_extra={"format": "date"})
    user: str

    @field_validator("day")
    @classmethod
    def validate_day(cls, value: str) -> str:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError("day deve estar no formato AAAA-MM-DD")
        return value


class BuyTicketResponse(BaseModel):
    transaction_id: str = Field(serialization_alias="transactionId")
    flight: str
    day: str
    user: str
    value_usd: Decimal = Field(serialization_alias="valueUSD")
    value_brl: Decimal = Field(serialization_alias="valueBRL")
    rate: Decimal
    rate_as_of: str = Field(serialization_alias="rateAsOf")
    bonus: int

    @field_serializer("value_usd", "value_brl", "rate", when_used="json")
    def serialize_decimal(self, value: Decimal) -> float:
        return float(value)


class ErrorResponse(BaseModel):
    error: str


class HealthResponse(BaseModel):
    status: Literal["ok", "down"]
    uptimeS: int
    reason: str | None = None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.started_at = monotonic()
    store = SalesStore(app.state.settings.sales_dir / "sales.sqlite3")
    store.initialize()
    app.state.sales_store = store
    yield


app = FastAPI(title="IMDTravel", lifespan=lifespan)
app.state.settings = load_settings()


@app.middleware("http")
async def correlation_and_logging_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    cid = (request.headers.get("X-Correlation-Id") or "").strip() or str(uuid4())
    request.state.correlation_id = cid
    token = current_cid.set(cid)
    started = monotonic()
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    error_name: str | None = None
    error_detail: str | None = None
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Correlation-Id"] = cid
        return response
    except Exception as exc:
        error_name = type(exc).__name__
        error_detail = str(exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": "internal-error"},
            headers={"X-Correlation-Id": cid},
        )
    finally:
        log_event(
            cid=cid,
            event="http.request",
            ms=round((monotonic() - started) * 1000),
            method=request.method,
            path=request.url.path,
            status=status_code,
            error=error_name,
            detail=error_detail,
        )
        current_cid.reset(token)


def call_dependency(
    *,
    cid: str,
    event: str,
    method: str,
    url: str,
    params: dict[str, str] | None = None,
    json_body: dict[str, object] | None = None,
) -> requests.Response:
    started = monotonic()
    status_code: int | None = None
    error_name: str | None = None
    error_detail: str | None = None
    try:
        dep_response = requests.request(
            method,
            url,
            params=params,
            json=json_body,
            headers={"X-Correlation-Id": cid},
        )
        status_code = dep_response.status_code
        return dep_response
    except Exception as exc:
        error_name = type(exc).__name__
        error_detail = str(exc)
        raise
    finally:
        log_event(
            cid=cid,
            event=event,
            ms=round((monotonic() - started) * 1000),
            method=method,
            url=url,
            status=status_code,
            error=error_name,
            detail=error_detail,
        )


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, _error: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"error": "invalid-request"},
    )


@app.post(
    "/buyTicket",
    status_code=status.HTTP_201_CREATED,
    response_model=BuyTicketResponse,
    responses={
        400: {"model": ErrorResponse, "description": "Pedido inválido"},
        404: {"model": ErrorResponse, "description": "Voo ou dia não encontrado"},
        409: {"model": ErrorResponse, "description": "Assentos esgotados"},
        500: {"model": ErrorResponse, "description": "Falha em dependência ou erro interno"},
    },
)
def buy_ticket(
    purchase: BuyTicketRequest,
    request: Request,
) -> JSONResponse:
    settings = request.app.state.settings
    correlation_id = request.state.correlation_id

    # 1. GET /flight (AirlinesHub) -> priceUSD e seatsAvailable
    flight_response = call_dependency(
        cid=correlation_id,
        event="airlineshub.flight",
        method="GET",
        url=f"{settings.airlineshub_url.rstrip('/')}/flight",
        params={"flight": purchase.flight, "day": purchase.day},
    )
    if flight_response.status_code == status.HTTP_404_NOT_FOUND:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": "not-found"},
        )
    flight_response.raise_for_status()
    flight_data = flight_response.json(parse_float=Decimal)
    price_usd = Decimal(flight_data["priceUSD"])
    seats_available = int(flight_data["seatsAvailable"])
    if seats_available <= 0:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"error": "sold-out"},
        )

    # 2. GET /convert (Exchange) -> rate e asOf
    exchange_response = call_dependency(
        cid=correlation_id,
        event="exchange.convert",
        method="GET",
        url=f"{settings.exchange_url.rstrip('/')}/convert",
    )
    exchange_response.raise_for_status()
    exchange_data = exchange_response.json(parse_float=Decimal)
    rate = Decimal(exchange_data["rate"])
    rate_as_of = str(exchange_data["asOf"])

    value_usd = price_usd.quantize(CENT, rounding=ROUND_HALF_UP)
    value_brl = (price_usd * rate).quantize(CENT, rounding=ROUND_HALF_UP)
    bonus = int(price_usd.to_integral_value(rounding=ROUND_FLOOR))

    # 3. POST /sell (AirlinesHub) -> consome o assento e obtém transactionId
    sell_response = call_dependency(
        cid=correlation_id,
        event="airlineshub.sell",
        method="POST",
        url=f"{settings.airlineshub_url.rstrip('/')}/sell",
        json_body={"flight": purchase.flight, "day": purchase.day},
    )
    if sell_response.status_code == status.HTTP_409_CONFLICT:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"error": "sold-out"},
        )
    if sell_response.status_code == status.HTTP_404_NOT_FOUND:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": "not-found"},
        )
    sell_response.raise_for_status()
    sell_data = sell_response.json()
    transaction_id = str(sell_data["transactionId"])

    # 4. POST /bonus (Fidelity) -> credita o bônus ao usuário
    bonus_response = call_dependency(
        cid=correlation_id,
        event="fidelity.bonus",
        method="POST",
        url=f"{settings.fidelity_url.rstrip('/')}/bonus",
        json_body={"user": purchase.user, "bonus": bonus},
    )
    bonus_response.raise_for_status()

    # Persiste a venda no SQLite somente após o sucesso de POST /bonus
    sale = Sale(
        correlation_id=correlation_id,
        transaction_id=transaction_id,
        flight=purchase.flight,
        day=date.fromisoformat(purchase.day),
        user=purchase.user,
        value_usd=value_usd,
        value_brl=value_brl,
    )
    record_started = monotonic()
    record_error: str | None = None
    record_detail: str | None = None
    try:
        request.app.state.sales_store.record(sale)
    except Exception as exc:
        record_error = type(exc).__name__
        record_detail = str(exc)
        raise
    finally:
        log_event(
            cid=correlation_id,
            event="sales.record",
            ms=round((monotonic() - record_started) * 1000),
            transactionId=transaction_id,
            flight=purchase.flight,
            day=purchase.day,
            user=purchase.user,
            error=record_error,
            detail=record_detail,
        )

    ticket = BuyTicketResponse(
        transaction_id=transaction_id,
        flight=purchase.flight,
        day=purchase.day,
        user=purchase.user,
        value_usd=value_usd,
        value_brl=value_brl,
        rate=rate,
        rate_as_of=rate_as_of,
        bonus=bonus,
    )
    return DecimalJSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=ticket.model_dump(by_alias=True),
    )


@app.get("/sales", response_model=list[Sale], responses={503: {"model": ErrorResponse}})
def list_sales(request: Request) -> list[Sale] | JSONResponse:
    try:
        return request.app.state.sales_store.list_sales()
    except sqlite3.Error:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"error": "sales-storage-unavailable"},
        )


@app.get(
    "/health",
    response_model_exclude_none=True,
    responses={503: {"model": HealthResponse}},
)
def health(request: Request, response: Response) -> HealthResponse:
    uptime = int(monotonic() - request.app.state.started_at)
    try:
        request.app.state.sales_store.check()
    except sqlite3.Error:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(status="down", uptimeS=uptime, reason="sales-storage-unavailable")
    return HealthResponse(status="ok", uptimeS=uptime)
