import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from time import monotonic
from typing import Literal
from uuid import uuid4

import requests
from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from .config import load_settings
from .sales import Sale, SalesStore

CENT = Decimal("0.01")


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
        "default": {"description": "Outro erro HTTP"},
    },
)
def buy_ticket(
    purchase: BuyTicketRequest,
    request: Request,
    response: Response,
) -> BuyTicketResponse | JSONResponse:
    settings = request.app.state.settings
    correlation_id = (request.headers.get("X-Correlation-Id") or "").strip() or str(uuid4())
    headers = {"X-Correlation-Id": correlation_id}

    # 1. GET /flight (AirlinesHub) -> priceUSD e seatsAvailable
    flight_response = requests.get(
        f"{settings.airlineshub_url.rstrip('/')}/flight",
        params={"flight": purchase.flight, "day": purchase.day},
        headers=headers,
    )
    if flight_response.status_code == status.HTTP_404_NOT_FOUND:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": "not-found"},
            headers=headers,
        )
    flight_response.raise_for_status()
    flight_data = flight_response.json(parse_float=Decimal)
    price_usd = Decimal(flight_data["priceUSD"])
    seats_available = int(flight_data["seatsAvailable"])
    if seats_available <= 0:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"error": "sold-out"},
            headers=headers,
        )

    # 2. GET /convert (Exchange) -> rate e asOf
    exchange_response = requests.get(
        f"{settings.exchange_url.rstrip('/')}/convert",
        headers=headers,
    )
    exchange_response.raise_for_status()
    exchange_data = exchange_response.json(parse_float=Decimal)
    rate = Decimal(exchange_data["rate"])
    rate_as_of = str(exchange_data["asOf"])

    value_usd = price_usd.quantize(CENT, rounding=ROUND_HALF_UP)
    value_brl = (price_usd * rate).quantize(CENT, rounding=ROUND_HALF_UP)
    bonus = int(price_usd.to_integral_value(rounding=ROUND_FLOOR))

    # 3. POST /sell (AirlinesHub) -> consome o assento e obtém transactionId
    sell_response = requests.post(
        f"{settings.airlineshub_url.rstrip('/')}/sell",
        json={"flight": purchase.flight, "day": purchase.day},
        headers=headers,
    )
    if sell_response.status_code == status.HTTP_409_CONFLICT:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"error": "sold-out"},
            headers=headers,
        )
    if sell_response.status_code == status.HTTP_404_NOT_FOUND:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": "not-found"},
            headers=headers,
        )
    sell_response.raise_for_status()
    sell_data = sell_response.json()
    transaction_id = str(sell_data["transactionId"])

    # 4. POST /bonus (Fidelity) -> credita o bônus ao usuário
    bonus_response = requests.post(
        f"{settings.fidelity_url.rstrip('/')}/bonus",
        json={"user": purchase.user, "bonus": bonus},
        headers=headers,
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
    request.app.state.sales_store.record(sale)

    response.headers["X-Correlation-Id"] = correlation_id
    return BuyTicketResponse(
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
