import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from time import monotonic

from pydantic import AwareDatetime, BaseModel, Field, field_serializer


class Sale(BaseModel):
    correlation_id: str = Field(serialization_alias="correlationId")
    transaction_id: str = Field(serialization_alias="transactionId")
    flight: str
    day: date
    user: str
    value_usd: Decimal = Field(ge=0, decimal_places=2, serialization_alias="valueUSD")
    value_brl: Decimal = Field(ge=0, decimal_places=2, serialization_alias="valueBRL")
    ts: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_serializer("value_usd", "value_brl", when_used="json")
    def serialize_currency(self, value: Decimal) -> float:
        return float(value)


class SalesStore:
    def __init__(self, path: Path) -> None:
        self.path = path.resolve()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS sales (
                    id INTEGER PRIMARY KEY,
                    correlation_id TEXT NOT NULL,
                    transaction_id TEXT NOT NULL,
                    flight TEXT NOT NULL,
                    day TEXT NOT NULL,
                    user TEXT NOT NULL,
                    value_usd_cents INTEGER NOT NULL,
                    value_brl_cents INTEGER NOT NULL,
                    ts TEXT NOT NULL
                )
                """
            )

    def record(self, sale: Sale, *, deadline: float) -> None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Prazo da compra expirado antes da gravação")
        with closing(self._connect("rw", timeout=remaining)) as connection, connection:
            connection.execute(
                """
                INSERT INTO sales (
                    correlation_id, transaction_id, flight, day, user,
                    value_usd_cents, value_brl_cents, ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sale.correlation_id, sale.transaction_id, sale.flight,
                    sale.day.isoformat(), sale.user, int(sale.value_usd * 100),
                    int(sale.value_brl * 100), sale.ts.isoformat(),
                ),
            )
            if monotonic() >= deadline:
                raise TimeoutError("Prazo da compra expirado antes do commit")

    def list_sales(self) -> list[Sale]:
        with closing(self._connect("ro")) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                """
                SELECT correlation_id, transaction_id, flight, day, user,
                       value_usd_cents, value_brl_cents, ts
                FROM sales
                ORDER BY id
                """
            ).fetchall()

        sales = []
        for row in rows:
            fields = dict(row)
            fields["value_usd"] = Decimal(fields.pop("value_usd_cents")).scaleb(-2)
            fields["value_brl"] = Decimal(fields.pop("value_brl_cents")).scaleb(-2)
            sales.append(Sale.model_validate(fields))
        return sales

    def check(self) -> None:
        with closing(self._connect("ro")) as connection:
            connection.execute("SELECT id FROM sales LIMIT 1").fetchone()

    def _connect(self, mode: str, *, timeout: float = 5.0) -> sqlite3.Connection:
        return sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True, timeout=timeout)
