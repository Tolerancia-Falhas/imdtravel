import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import date
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .bonus import DEGRADATION_BONUS_PENDING, BonusDispatcher
from .circuit import BONUS, CONVERT, FLIGHT, SELL, CircuitBreaker, CircuitOpenError, build_circuits
from .config import Settings, load_settings
from .exchange import (
    DEGRADATION_EXCHANGE_CACHE,
    ExchangeQuote,
    ExchangeRateCache,
    InvalidExchangeResponse,
    parse_exchange_json,
    validate_exchange_payload,
)
from .flight import (
    DEGRADATION_FLIGHT_CACHE,
    FlightPriceCache,
    InvalidFlightResponse,
    parse_flight_payload,
)
from .logging import configure_logging, current_cid, log_event
from .sales import PendingBonus, Sale, SalesStore

CENT = Decimal("0.01")
DEGRADATION_SELL_OMISSION = "sell-confirmation-unknown"
SELL_RESPONSE_MARGIN_S = 0.15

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
    degraded: bool
    degradations: list[str]

    @field_serializer("value_usd", "value_brl", "rate", when_used="json")
    def serialize_decimal(self, value: Decimal) -> float:
        return float(value)


class BuyTicketUncertainResponse(BaseModel):
    status: Literal["unknown"] = "unknown"
    flight: str
    day: str
    user: str
    value_usd: Decimal = Field(serialization_alias="valueUSD")
    value_brl: Decimal = Field(serialization_alias="valueBRL")
    rate: Decimal
    rate_as_of: str = Field(serialization_alias="rateAsOf")
    message: str
    degraded: Literal[True] = True
    degradations: list[str]

    @field_serializer("value_usd", "value_brl", "rate", when_used="json")
    def serialize_decimal(self, value: Decimal) -> float:
        return float(value)


class ErrorResponse(BaseModel):
    error: str
    degraded: bool | None = None
    degradations: list[str] | None = None


def _purchase_error_response(
    status_code: int,
    error: str,
    degradations: list[str],
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": error,
            "degraded": bool(degradations),
            "degradations": list(degradations),
        },
    )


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
    app.state.exchange_cache = ExchangeRateCache(
        max_age_sec=app.state.settings.exchange_cache_max_age_sec,
    )
    app.state.flight_cache = FlightPriceCache(
        max_age_sec=app.state.settings.flight_cache_max_age_sec,
    )
    app.state.circuits = build_circuits(
        failure_threshold=app.state.settings.circuit_failure_threshold,
        open_sec=app.state.settings.circuit_open_sec,
    )
    dispatcher = BonusDispatcher(
        store=store,
        fidelity_url=app.state.settings.fidelity_url,
        timeout_sec=app.state.settings.bonus_timeout_ms / 1000,
        retry_interval_sec=app.state.settings.bonus_retry_interval_sec,
        breaker=app.state.circuits[BONUS],
        call=call_dependency,
    )
    app.state.bonus_dispatcher = dispatcher
    async with httpx.AsyncClient() as client:
        app.state.dependency_client = client
        worker = asyncio.create_task(dispatcher.run(lambda: app.state.dependency_client))
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker


app = FastAPI(title="IMDTravel", lifespan=lifespan)
app.state.settings = load_settings()


class RequestMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = monotonic()
        request = Request(scope)
        cid = (request.headers.get("X-Correlation-Id") or "").strip() or str(uuid4())
        request.state.correlation_id = cid
        token = current_cid.set(cid)
        is_purchase = request.method == "POST" and request.url.path.rstrip("/") == "/buyTicket"
        deadline: float | None = None
        if is_purchase:
            settings = request.app.state.settings
            budget = (settings.purchase_timeout_ms - settings.purchase_response_margin_ms) / 1000
            deadline = started + budget
            request.state.purchase_deadline = deadline
            request.state.degradations = []

        response_status: int | None = None
        error_name: str | None = None
        error_detail: str | None = None

        async def send_with_correlation(message: Message) -> None:
            nonlocal response_status
            if message["type"] == "http.response.start":
                response_status = message["status"]
                MutableHeaders(scope=message)["X-Correlation-Id"] = cid
            await send(message)

        try:
            if deadline is None:
                await self.app(scope, receive, send_with_correlation)
            else:
                async with asyncio.timeout(deadline - monotonic()):
                    await self.app(scope, receive, send_with_correlation)
        except Exception as exc:
            error_name = type(exc).__name__
            error_detail = str(exc)
            if response_status is not None:
                raise
            timed_out = is_purchase and isinstance(exc, (TimeoutError, httpx.TimeoutException))
            degradations = list(getattr(request.state, "degradations", []))
            error_payload: dict[str, Any] = {
                "error": "purchase-timeout" if timed_out else "internal-error",
            }
            if is_purchase:
                error_payload["degraded"] = bool(degradations)
                error_payload["degradations"] = degradations
            response = JSONResponse(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT if timed_out else status.HTTP_500_INTERNAL_SERVER_ERROR,
                content=error_payload,
            )
            await response(scope, receive, send_with_correlation)
        finally:
            degradations = getattr(request.state, "degradations", None)
            log_event(
                cid=cid,
                event="http.request",
                ms=round((monotonic() - started) * 1000),
                method=request.method,
                path=request.url.path,
                status=response_status or status.HTTP_500_INTERNAL_SERVER_ERROR,
                degraded=bool(degradations) if is_purchase else None,
                degradations=list(degradations) if is_purchase else None,
                error=error_name,
                detail=error_detail,
            )
            current_cid.reset(token)


app.add_middleware(RequestMiddleware)


async def call_dependency(
    *,
    client: httpx.AsyncClient,
    deadline: float,
    cid: str,
    event: str,
    method: str,
    url: str,
    params: dict[str, str] | None = None,
    json_body: dict[str, object] | None = None,
) -> httpx.Response:
    started = monotonic()
    status_code: int | None = None
    error_name: str | None = None
    error_detail: str | None = None
    try:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Prazo da compra expirado antes da chamada")
        dep_response = await client.request(
            method,
            url,
            params=params,
            json=json_body,
            headers={"X-Correlation-Id": cid},
            timeout=remaining,
        )
        status_code = dep_response.status_code
        return dep_response
    except (Exception, asyncio.CancelledError) as exc:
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


async def resolve_flight_price(
    *,
    client: httpx.AsyncClient,
    deadline: float,
    cid: str,
    flight: str,
    day: str,
    settings: Settings,
    cache: FlightPriceCache,
    breaker: CircuitBreaker,
    degradations: list[str],
) -> tuple[Decimal | None, JSONResponse | None]:
    failure_reason: str | None = None
    timed_out = False

    now = monotonic()
    remaining_purchase = deadline - now
    if remaining_purchase <= 0:
        raise TimeoutError("Prazo da compra expirado antes da consulta de voo")

    cache_status = cache.get_usable(flight, day).status
    flight_timeout = settings.flight_timeout_ms / 1000
    if cache_status != "hit":
        flight_timeout = max(flight_timeout, remaining_purchase - settings.flight_reserve_ms / 1000)
    flight_budget = min(remaining_purchase, flight_timeout)
    flight_deadline = now + flight_budget
    call_started = now

    permit = breaker.acquire(cid)
    try:
        if permit is None:
            raise CircuitOpenError(breaker.name)
        async with asyncio.timeout(flight_budget):
            flight_response = await call_dependency(
                client=client,
                deadline=flight_deadline,
                cid=cid,
                event="airlineshub.flight",
                method="GET",
                url=f"{settings.airlineshub_url.rstrip('/')}/flight",
                params={"flight": flight, "day": day},
            )
    except CircuitOpenError:
        failure_reason = "circuit-open"
    except (TimeoutError, httpx.TimeoutException):
        permit.failure("flight-timeout")
        if deadline - monotonic() <= 0:
            raise
        timed_out = True
        failure_reason = "flight-timeout"
        log_event(
            cid=cid,
            event="flight.timeout",
            ms=round((monotonic() - call_started) * 1000),
            flight=flight,
            day=day,
            timeoutMs=round(flight_budget * 1000),
            cacheStatus=cache_status,
            remainingMs=round(max(0.0, (deadline - monotonic()) * 1000)),
        )
    except httpx.HTTPError as exc:
        failure_reason = f"flight-{type(exc).__name__.lower()}"
        permit.failure(failure_reason)
    else:
        if flight_response.status_code == status.HTTP_404_NOT_FOUND:
            permit.success()
            cache.invalidate(flight, day)
            return None, _purchase_error_response(
                status.HTTP_404_NOT_FOUND,
                "not-found",
                degradations,
            )
        if flight_response.status_code != status.HTTP_200_OK:
            failure_reason = f"http-status-{flight_response.status_code}"
            permit.failure(failure_reason)
        else:
            try:
                quote = parse_flight_payload(flight_response.text, flight=flight, day=day)
            except InvalidFlightResponse as exc:
                failure_reason = exc.reason
                permit.failure(failure_reason)
            else:
                permit.success()
                cache.update(flight, day, quote.price_usd)
                if quote.seats_available <= 0:
                    return None, _purchase_error_response(
                        status.HTTP_409_CONFLICT,
                        "sold-out",
                        degradations,
                    )
                return quote.price_usd, None
    finally:
        if permit is not None:
            permit.release()

    if deadline - monotonic() <= 0:
        raise TimeoutError("Prazo da compra expirado antes do fallback de voo")

    lookup_started = monotonic()
    lookup = cache.get_usable(flight, day)
    lookup_ms = round((monotonic() - lookup_started) * 1000)
    if lookup.status == "hit" and lookup.entry is not None:
        degradations.append(DEGRADATION_FLIGHT_CACHE)
        log_event(
            cid=cid,
            event="flight.cache_used",
            ms=lookup_ms,
            flight=flight,
            day=day,
            reason=failure_reason,
            priceUSD=float(lookup.entry.price_usd),
            cachedAt=lookup.entry.cached_at_iso,
            ageSec=lookup.age_sec,
            maxAgeSec=cache.max_age_sec,
            degradation=DEGRADATION_FLIGHT_CACHE,
        )
        return lookup.entry.price_usd, None

    log_event(
        cid=cid,
        event="flight.cache_unavailable",
        ms=lookup_ms,
        flight=flight,
        day=day,
        reason=failure_reason,
        cacheStatus=lookup.status,
        ageSec=lookup.age_sec,
        maxAgeSec=cache.max_age_sec,
        cachedAt=lookup.entry.cached_at_iso if lookup.entry is not None else None,
    )
    if timed_out:
        return None, _purchase_error_response(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "flight-timeout",
            degradations,
        )
    return None, _purchase_error_response(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        "flight-unavailable",
        degradations,
    )


async def resolve_exchange_quote(
    *,
    client: httpx.AsyncClient,
    deadline: float,
    cid: str,
    settings: Settings,
    cache: ExchangeRateCache,
    breaker: CircuitBreaker,
    degradations: list[str],
) -> ExchangeQuote | None:
    failure_reason: str | None = None
    permit = breaker.acquire(cid)
    try:
        if permit is None:
            raise CircuitOpenError(breaker.name)
        exchange_response = await call_dependency(
            client=client,
            deadline=deadline,
            cid=cid,
            event="exchange.convert",
            method="GET",
            url=f"{settings.exchange_url.rstrip('/')}/convert",
        )
    except CircuitOpenError:
        failure_reason = "circuit-open"
    except (TimeoutError, httpx.TimeoutException):
        permit.failure("exchange-timeout")
        raise
    except httpx.HTTPError as exc:
        failure_reason = f"exchange-{type(exc).__name__.lower()}"
        permit.failure(failure_reason)
    else:
        if exchange_response.status_code != status.HTTP_200_OK:
            failure_reason = f"http-status-{exchange_response.status_code}"
            permit.failure(failure_reason)
        else:
            validate_started = monotonic()
            try:
                payload = parse_exchange_json(exchange_response.text)
                quote = validate_exchange_payload(
                    payload,
                    min_rate=settings.exchange_rate_min,
                    max_rate=settings.exchange_rate_max,
                )
            except InvalidExchangeResponse as exc:
                failure_reason = exc.reason
                permit.failure(failure_reason)
                log_event(
                    cid=cid,
                    event="exchange.invalid_rate",
                    ms=round((monotonic() - validate_started) * 1000),
                    reason=exc.reason,
                    detail=exc.detail,
                    rawRate=exc.raw_rate,
                    rawAsOf=exc.raw_as_of,
                    minRate=float(settings.exchange_rate_min),
                    maxRate=float(settings.exchange_rate_max),
                )
            else:
                permit.success()
                cache.update(quote)
                return quote
    finally:
        if permit is not None:
            permit.release()

    if deadline - monotonic() <= 0:
        raise TimeoutError("Prazo da compra expirado antes do fallback de câmbio")

    lookup_started = monotonic()
    lookup = cache.get_usable()
    lookup_ms = round((monotonic() - lookup_started) * 1000)
    if lookup.status == "hit" and lookup.quote is not None:
        degradations.append(DEGRADATION_EXCHANGE_CACHE)
        log_event(
            cid=cid,
            event="exchange.cache_used",
            ms=lookup_ms,
            reason=failure_reason,
            rate=float(lookup.quote.rate),
            asOf=lookup.quote.as_of,
            ageSec=lookup.age_sec,
            maxAgeSec=cache.max_age_sec,
            degradation=DEGRADATION_EXCHANGE_CACHE,
        )
        return lookup.quote

    log_event(
        cid=cid,
        event="exchange.cache_unavailable",
        ms=lookup_ms,
        reason=failure_reason,
        cacheStatus=lookup.status,
        ageSec=lookup.age_sec,
        maxAgeSec=cache.max_age_sec,
        asOf=lookup.quote.as_of if lookup.quote is not None else None,
    )
    return None


async def execute_sell(
    *,
    client: httpx.AsyncClient,
    deadline: float,
    cid: str,
    purchase: BuyTicketRequest,
    value_usd: Decimal,
    value_brl: Decimal,
    rate: Decimal,
    rate_as_of: str,
    settings: Settings,
    breaker: CircuitBreaker,
    degradations: list[str],
) -> tuple[str | None, JSONResponse | None]:
    """Executa POST /sell uma única vez (sem retry — P3).

    Retorna (transaction_id, None) somente quando POST /sell confirma 201.
    Em falha de omissão/timeout/erro pós-envio, retorna (None, resposta 200)
    com degraded=true e DEGRADATION_SELL_OMISSION, sem repetir POST /sell,
    sem chamar POST /bonus e sem gravar venda confirmada em /sales.
    """
    now = monotonic()
    remaining_purchase = deadline - now
    sell_budget = min(settings.sell_timeout_ms / 1000, remaining_purchase - SELL_RESPONSE_MARGIN_S)
    if sell_budget <= 0:
        raise TimeoutError("Prazo da compra expirado antes de enviar POST /sell")

    sell_deadline = now + sell_budget
    sell_started = now
    omission_reason: str | None = None
    omission_detail: str | None = None

    permit = breaker.acquire(cid)
    try:
        if permit is None:
            raise CircuitOpenError(breaker.name)
        async with asyncio.timeout(sell_budget):
            sell_response = await call_dependency(
                client=client,
                deadline=sell_deadline,
                cid=cid,
                event="airlineshub.sell",
                method="POST",
                url=f"{settings.airlineshub_url.rstrip('/')}/sell",
                json_body={"flight": purchase.flight, "day": purchase.day},
            )
    except CircuitOpenError:
        return None, _purchase_error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "sell-unavailable",
            degradations,
        )
    except httpx.ConnectError:
        permit.failure("sell-connecterror")
        return None, _purchase_error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "sell-unavailable",
            degradations,
        )
    except (TimeoutError, httpx.TimeoutException) as exc:
        omission_reason = "sell-timeout"
        omission_detail = str(exc) or f"Sem confirmação de POST /sell em {round(sell_budget * 1000)} ms"
        permit.failure(omission_reason)
    except httpx.HTTPError as exc:
        omission_reason = f"sell-{type(exc).__name__.lower()}"
        omission_detail = str(exc)
        permit.failure(omission_reason)
    else:
        if sell_response.status_code == status.HTTP_409_CONFLICT:
            permit.success()
            return None, _purchase_error_response(
                status.HTTP_409_CONFLICT,
                "sold-out",
                degradations,
            )
        if sell_response.status_code == status.HTTP_404_NOT_FOUND:
            permit.success()
            return None, _purchase_error_response(
                status.HTTP_404_NOT_FOUND,
                "not-found",
                degradations,
            )
        if sell_response.status_code == status.HTTP_201_CREATED:
            try:
                sell_data = sell_response.json()
                tx_id = sell_data.get("transactionId") if isinstance(sell_data, dict) else None
                if not isinstance(tx_id, str) or not tx_id.strip():
                    raise ValueError("transactionId ausente ou inválido na resposta de /sell")
            except Exception as exc:
                omission_reason = "sell-invalid-response"
                omission_detail = str(exc)
                permit.failure(omission_reason)
            else:
                permit.success()
                return tx_id, None
        else:
            omission_reason = f"sell-http-{sell_response.status_code}"
            omission_detail = f"Status inesperado de POST /sell: {sell_response.status_code}"
            permit.failure(omission_reason)
    finally:
        if permit is not None:
            permit.release()

    degradations.append(DEGRADATION_SELL_OMISSION)
    log_event(
        cid=cid,
        event="airlineshub.sell.omission",
        ms=round((monotonic() - sell_started) * 1000),
        flight=purchase.flight,
        day=purchase.day,
        user=purchase.user,
        reason=omission_reason,
        detail=omission_detail,
        degradation=DEGRADATION_SELL_OMISSION,
        degradations=list(degradations),
    )
    uncertain = BuyTicketUncertainResponse(
        flight=purchase.flight,
        day=purchase.day,
        user=purchase.user,
        value_usd=value_usd,
        value_brl=value_brl,
        rate=rate,
        rate_as_of=rate_as_of,
        message=(
            "Não foi possível confirmar se o assento foi vendido no AirlinesHub "
            "(falha de omissão na confirmação). A venda não foi repetida para evitar cobrança dupla."
        ),
        degradations=list(degradations),
    )
    return None, DecimalJSONResponse(
        status_code=status.HTTP_200_OK,
        content=uncertain.model_dump(by_alias=True),
    )


async def deliver_bonus_inline(
    *,
    client: httpx.AsyncClient,
    dispatcher: BonusDispatcher,
    deadline: float,
    settings: Settings,
    pending: PendingBonus,
) -> str:
    budget = min(settings.bonus_timeout_ms / 1000, deadline - monotonic() - SELL_RESPONSE_MARGIN_S)
    if budget <= 0:
        return "no-time"
    call_budget = budget - min(0.1, budget / 5)
    try:
        async with asyncio.timeout(budget):
            result = await dispatcher.deliver(
                client,
                pending,
                deadline=monotonic() + call_budget,
                fresh=True,
                source="purchase",
            )
    except TimeoutError:
        return "timeout"
    except (httpx.HTTPError, sqlite3.Error, ValueError) as exc:
        return type(exc).__name__
    return "circuit-open" if result == "rejected" else result


async def finalize_confirmed_sale(
    *,
    client: httpx.AsyncClient,
    sales_store: SalesStore,
    dispatcher: BonusDispatcher,
    deadline: float,
    cid: str,
    settings: Settings,
    purchase: BuyTicketRequest,
    transaction_id: str,
    value_usd: Decimal,
    value_brl: Decimal,
    bonus: int,
    degradations: list[str],
) -> None:
    sale = Sale(
        correlation_id=cid,
        transaction_id=transaction_id,
        flight=purchase.flight,
        day=date.fromisoformat(purchase.day),
        user=purchase.user,
        value_usd=value_usd,
        value_brl=value_brl,
    )
    pending = PendingBonus(
        transaction_id=transaction_id,
        correlation_id=cid,
        user=purchase.user,
        bonus=bonus,
        uncertain=True,
        attempts=0,
    )
    dispatcher.claim(transaction_id)
    try:
        record_started = monotonic()
        record_error: str | None = None
        record_detail: str | None = None
        try:
            await asyncio.to_thread(sales_store.record, sale, bonus=bonus, deadline=deadline)
        except (Exception, asyncio.CancelledError) as exc:
            record_error = type(exc).__name__
            record_detail = str(exc)
            raise
        finally:
            log_event(
                cid=cid,
                event="sales.record",
                ms=round((monotonic() - record_started) * 1000),
                transactionId=transaction_id,
                flight=purchase.flight,
                day=purchase.day,
                user=purchase.user,
                bonus=bonus,
                error=record_error,
                detail=record_detail,
            )

        outcome = await deliver_bonus_inline(
            client=client,
            dispatcher=dispatcher,
            deadline=deadline,
            settings=settings,
            pending=pending,
        )
    finally:
        dispatcher.release(transaction_id)

    if outcome != "delivered":
        degradations.append(DEGRADATION_BONUS_PENDING)
        log_event(
            cid=cid,
            event="bonus.pending",
            ms=0,
            transactionId=transaction_id,
            user=purchase.user,
            bonus=bonus,
            reason=outcome,
            degradation=DEGRADATION_BONUS_PENDING,
        )


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, _error: RequestValidationError) -> JSONResponse:
    if request.method == "POST" and request.url.path.rstrip("/") == "/buyTicket":
        return _purchase_error_response(status.HTTP_400_BAD_REQUEST, "invalid-request", [])
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"error": "invalid-request"},
    )


@app.post(
    "/buyTicket",
    status_code=status.HTTP_201_CREATED,
    response_model=BuyTicketResponse,
    responses={
        200: {"model": BuyTicketUncertainResponse, "description": "Resultado da venda desconhecido (omissão em /sell)"},
        400: {"model": ErrorResponse, "description": "Pedido inválido"},
        404: {"model": ErrorResponse, "description": "Voo ou dia não encontrado"},
        409: {"model": ErrorResponse, "description": "Assentos esgotados"},
        500: {"model": ErrorResponse, "description": "Falha em dependência ou erro interno"},
        504: {"model": ErrorResponse, "description": "Prazo da compra esgotado"},
    },
)
async def buy_ticket(
    purchase: BuyTicketRequest,
    request: Request,
) -> JSONResponse:
    settings = request.app.state.settings
    correlation_id = request.state.correlation_id
    client = request.app.state.dependency_client
    deadline = request.state.purchase_deadline
    degradations: list[str] = request.state.degradations

    # 1. GET /flight (AirlinesHub) -> preço por (flight, day) com timeout dedicado e fallback em cache
    price_usd, flight_error_response = await resolve_flight_price(
        client=client,
        deadline=deadline,
        cid=correlation_id,
        flight=purchase.flight,
        day=purchase.day,
        settings=settings,
        cache=request.app.state.flight_cache,
        breaker=request.app.state.circuits[FLIGHT],
        degradations=degradations,
    )
    if flight_error_response is not None or price_usd is None:
        return flight_error_response or _purchase_error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "flight-unavailable",
            degradations,
        )

    # 2. GET /convert (Exchange) -> validação rigorosa e fallback controlado em cache
    quote = await resolve_exchange_quote(
        client=client,
        deadline=deadline,
        cid=correlation_id,
        settings=settings,
        cache=request.app.state.exchange_cache,
        breaker=request.app.state.circuits[CONVERT],
        degradations=degradations,
    )
    if quote is None:
        return _purchase_error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "exchange-rate-unavailable",
            degradations,
        )
    rate = quote.rate
    rate_as_of = quote.as_of

    value_usd = price_usd.quantize(CENT, rounding=ROUND_HALF_UP)
    value_brl = (price_usd * rate).quantize(CENT, rounding=ROUND_HALF_UP)
    bonus = int(price_usd.to_integral_value(rounding=ROUND_FLOOR))

    # 3. POST /sell (AirlinesHub) -> tentativa única (sem retry — P3)
    transaction_id, sell_early_response = await execute_sell(
        client=client,
        deadline=deadline,
        cid=correlation_id,
        purchase=purchase,
        value_usd=value_usd,
        value_brl=value_brl,
        rate=rate,
        rate_as_of=rate_as_of,
        settings=settings,
        breaker=request.app.state.circuits[SELL],
        degradations=degradations,
    )
    if sell_early_response is not None or transaction_id is None:
        return sell_early_response or _purchase_error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "sell-unavailable",
            degradations,
        )

    await finalize_confirmed_sale(
        client=client,
        sales_store=request.app.state.sales_store,
        dispatcher=request.app.state.bonus_dispatcher,
        deadline=deadline,
        cid=correlation_id,
        settings=settings,
        purchase=purchase,
        transaction_id=transaction_id,
        value_usd=value_usd,
        value_brl=value_brl,
        bonus=bonus,
        degradations=degradations,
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
        degraded=bool(degradations),
        degradations=list(degradations),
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
