from datetime import date

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import load_settings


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


app = FastAPI(title="IMDTravel")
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
