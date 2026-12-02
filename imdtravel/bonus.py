import asyncio
import math
import sqlite3
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any, Literal

import httpx

from .circuit import CircuitBreaker
from .logging import log_event
from .sales import PendingBonus, SalesStore

DEGRADATION_BONUS_PENDING = "bonus-pending"

NOT_SENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)

DependencyCall = Callable[..., Awaitable[httpx.Response]]
DeliveryResult = Literal["delivered", "failed", "deferred", "rejected"]


class BonusDispatcher:
    def __init__(
        self,
        *,
        store: SalesStore,
        fidelity_url: str,
        timeout_sec: float,
        retry_interval_sec: float,
        breaker: CircuitBreaker,
        call: DependencyCall,
    ) -> None:
        self._store = store
        self._breaker = breaker
        self._url = fidelity_url.rstrip("/")
        self._timeout_sec = timeout_sec
        self._retry_interval_sec = retry_interval_sec
        self._call = call
        self._in_flight: set[str] = set()
        self._checked_clean: set[str] = set()

    def claim(self, transaction_id: str) -> None:
        self._in_flight.add(transaction_id)

    def release(self, transaction_id: str) -> None:
        self._in_flight.discard(transaction_id)

    async def deliver(
        self,
        client: httpx.AsyncClient,
        pending: PendingBonus,
        *,
        deadline: float = math.inf,
        fresh: bool = False,
        source: str,
    ) -> DeliveryResult:
        permit = self._breaker.acquire(pending.correlation_id)
        if permit is None:
            if fresh:
                await self._bookkeep(pending, deadline, delivered=False, uncertain=False, attempted=False)
            return "rejected"
        try:
            result = await self._attempt(client, pending, deadline=deadline, fresh=fresh, source=source)
            if result == "failed":
                permit.failure("bonus-not-delivered")
            else:
                permit.success()
            return result
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            permit.failure(type(exc).__name__)
            raise
        finally:
            permit.release()

    async def _attempt(
        self,
        client: httpx.AsyncClient,
        pending: PendingBonus,
        *,
        deadline: float,
        fresh: bool,
        source: str,
    ) -> DeliveryResult:
        started = monotonic()
        if pending.uncertain and not fresh:
            if await self._already_credited(client, pending, deadline):
                self._checked_clean.discard(pending.transaction_id)
                await self._bookkeep(pending, deadline, delivered=True, uncertain=False, attempted=False)
                log_event(
                    cid=pending.correlation_id,
                    event="bonus.reconciled",
                    ms=round((monotonic() - started) * 1000),
                    transactionId=pending.transaction_id,
                    user=pending.user,
                    bonus=pending.bonus,
                    attempts=pending.attempts,
                    source=source,
                )
                return "delivered"
            if pending.transaction_id not in self._checked_clean:
                self._checked_clean.add(pending.transaction_id)
                log_event(
                    cid=pending.correlation_id,
                    event="bonus.check_deferred",
                    ms=round((monotonic() - started) * 1000),
                    transactionId=pending.transaction_id,
                    user=pending.user,
                    bonus=pending.bonus,
                    source=source,
                )
                return "deferred"
        elif not fresh:
            await asyncio.to_thread(
                self._store.update_bonus,
                pending.transaction_id,
                delivered=False,
                uncertain=True,
                attempted=False,
                timeout=self._store_timeout(deadline),
            )

        outcome = "uncertain"
        reason: str | None = None
        try:
            response = await self._call(
                client=client,
                deadline=self._call_deadline(deadline),
                cid=pending.correlation_id,
                event="fidelity.bonus",
                method="POST",
                url=f"{self._url}/bonus",
                json_body={"user": pending.user, "bonus": pending.bonus},
            )
        except NOT_SENT_ERRORS as exc:
            outcome = "not-sent"
            reason = type(exc).__name__
        except (httpx.HTTPError, TimeoutError) as exc:
            reason = type(exc).__name__
        else:
            if response.is_success:
                outcome = "delivered"
            else:
                reason = f"http-status-{response.status_code}"

        self._checked_clean.discard(pending.transaction_id)
        if outcome != "delivered":
            self._checked_clean.clear()
        await self._bookkeep(
            pending,
            deadline,
            delivered=outcome == "delivered",
            uncertain=outcome == "uncertain",
            attempted=True,
        )
        log_event(
            cid=pending.correlation_id,
            event="bonus.delivered" if outcome == "delivered" else "bonus.attempt_failed",
            ms=round((monotonic() - started) * 1000),
            transactionId=pending.transaction_id,
            user=pending.user,
            bonus=pending.bonus,
            attempts=pending.attempts + 1,
            source=source,
            outcome=outcome,
            reason=reason,
        )
        return "delivered" if outcome == "delivered" else "failed"

    async def deliver_pending(self, client: httpx.AsyncClient) -> int:
        pending_list = await asyncio.to_thread(self._store.pending_bonuses)
        delivered = 0
        for pending in pending_list:
            if pending.transaction_id in self._in_flight:
                continue
            self.claim(pending.transaction_id)
            try:
                result = await self.deliver(client, pending, source="worker")
            except (httpx.HTTPError, TimeoutError, ValueError, sqlite3.Error) as exc:
                result = "failed"
                self._checked_clean.clear()
                log_event(
                    cid=pending.correlation_id,
                    event="bonus.attempt_failed",
                    ms=0,
                    transactionId=pending.transaction_id,
                    user=pending.user,
                    bonus=pending.bonus,
                    source="worker",
                    outcome="not-checked",
                    reason=type(exc).__name__,
                    detail=str(exc),
                )
            finally:
                self.release(pending.transaction_id)
            if result in ("failed", "rejected"):
                break
            if result == "delivered":
                delivered += 1
        return delivered

    async def run(self, client_provider: Callable[[], httpx.AsyncClient]) -> None:
        while True:
            await asyncio.sleep(self._retry_interval_sec)
            try:
                await self.deliver_pending(client_provider())
            except Exception as exc:
                log_event(
                    cid=None,
                    event="bonus.worker_error",
                    ms=0,
                    error=type(exc).__name__,
                    detail=str(exc),
                )

    async def _already_credited(
        self,
        client: httpx.AsyncClient,
        pending: PendingBonus,
        deadline: float,
    ) -> bool:
        response = await self._call(
            client=client,
            deadline=self._call_deadline(deadline),
            cid=pending.correlation_id,
            event="fidelity.points",
            method="GET",
            url=f"{self._url}/points",
            params={"user": pending.user},
        )
        if response.status_code == httpx.codes.NOT_FOUND:
            entries: list[Any] = []
        else:
            response.raise_for_status()
            payload = response.json()
            entries = payload.get("entries") or [] if isinstance(payload, dict) else []
        credited = sum(
            1
            for entry in entries
            if isinstance(entry, dict)
            and entry.get("cid") == pending.correlation_id
            and entry.get("bonus") == pending.bonus
        )
        if credited == 0:
            return False
        delivered = await asyncio.to_thread(
            self._store.count_delivered_bonuses,
            pending.user,
            pending.correlation_id,
            pending.bonus,
        )
        return credited > delivered

    async def _bookkeep(
        self,
        pending: PendingBonus,
        deadline: float,
        *,
        delivered: bool,
        uncertain: bool,
        attempted: bool,
    ) -> None:
        try:
            await asyncio.to_thread(
                self._store.update_bonus,
                pending.transaction_id,
                delivered=delivered,
                uncertain=uncertain,
                attempted=attempted,
                timeout=self._store_timeout(deadline),
            )
        except sqlite3.Error as exc:
            log_event(
                cid=pending.correlation_id,
                event="bonus.bookkeeping_failed",
                ms=0,
                transactionId=pending.transaction_id,
                error=type(exc).__name__,
                detail=str(exc),
            )

    def _call_deadline(self, deadline: float) -> float:
        return min(deadline, monotonic() + self._timeout_sec)

    def _store_timeout(self, deadline: float) -> float:
        return max(0.05, min(5.0, deadline - monotonic()))
