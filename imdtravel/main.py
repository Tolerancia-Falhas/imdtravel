import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from time import monotonic
from typing import Literal

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import load_settings
from .sales import Sale, SalesStore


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
    status_code=status.HTTP_501_NOT_IMPLEMENTED,
    responses={
        400: {"model": ErrorResponse, "description": "Pedido inválido"},
        "default": {"description": "Outro erro HTTP"},
    },
)
def buy_ticket(_purchase: BuyTicketRequest) -> ErrorResponse:
    return ErrorResponse(error="not-implemented")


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
