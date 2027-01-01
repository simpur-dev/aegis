"""Separate usage-based accrual, balance consistency and administrator-reviewed provider statements."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from typing import Any
from uuid import UUID

from aegis.integrations.dataset_catalog import digest
from aegis.services.llm.decision_budget import MODEL, TARIFF, Denied, Grant, Usage

CENT = 10_000_000
BEIJING = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Balance:
    nano: int
    unit: int

    def delta(self, after: Balance) -> tuple[int, int]:
        if self.unit != after.unit or self.unit > CENT:
            raise Denied("balance_precision")
        return self.nano - after.nano, self.unit


def compatible(expected: int, delta: int, unit: int) -> bool:
    """A rounded difference is an anomaly check, never proof of payment."""
    return unit in (1, 10, 100, 1000, 10000, 100000, 1000000, CENT) and delta >= 0 and delta % unit == 0 and abs(delta - expected) < unit


def scope(grant: Grant) -> str:
    return f"{grant.wallet}/{grant.phase}/{grant.batch}"


def check_window(period: str, when: datetime) -> None:
    # The authorized tariff supplies the holiday classification. Never apply a peak
    # price outside the published local hours, or pick a price to fit an invoice.
    if period not in ("peak", "off_peak") or not when.tzinfo:
        raise Denied("unknown_period")
    t = when.astimezone(BEIJING)
    if period == "peak" and (t.weekday() >= 5 or t.hour not in (9, 10, 11, 14, 15, 16, 17)):
        raise Denied("tariff_window")


@dataclass(frozen=True)
class Entry:
    provider_id: str
    usage: Usage
    period: str
    expected: int
    delta: int
    unit: int

    def __post_init__(self):
        if not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", self.provider_id) or self.expected != self.usage.cost(self.period):
            raise Denied("receipt_invalid")
        if not compatible(self.expected, self.delta, self.unit):
            raise Denied("balance_mismatch")


def batch_summary(entries: list[Entry]) -> dict[str, Any]:
    if not entries or len({e.provider_id for e in entries}) != len(entries):
        raise Denied("missing_or_duplicate_receipt")
    expected = sum(e.expected for e in entries)
    delta = sum(e.delta for e in entries)
    unit = max(e.unit for e in entries)
    # Shared account activity or drift outside one display increment requires review.
    if not compatible(expected, delta, unit):
        raise Denied("batch_balance_mismatch")
    return {
        "count": len(entries),
        "expected_nano": expected,
        "balance_delta_nano": delta,
        "display_unit_nano": unit,
        "balance_consistent": True,
        "usage": {k: sum(getattr(e.usage, k) for e in entries) for k in ("hit", "miss", "output")},
    }


def match_statement(entries: list[Entry], source: bytes) -> dict[str, Any]:
    """Private normalized invoice lines. Caller verifies export provenance and pins the original separately."""
    summary = batch_summary(entries)
    expected = {e.provider_id: e for e in entries}
    if not 0 < len(source) <= 4_000_000:
        raise Denied("statement_size")
    rows = csv.DictReader(io.StringIO(source.decode("utf-8-sig"), newline=""), strict=True)
    columns = ("request_id", "model", "currency", "cache_hit", "cache_miss", "output", "amount_cny")
    if tuple(rows.fieldnames or []) != columns:
        raise Denied("statement_schema")
    total = 0
    for line in rows:
        if None in line or None in line.values():
            raise Denied("statement_schema")
        e = expected.pop(line["request_id"], None)
        if not e or line["currency"] != "CNY" or line["model"] != MODEL:
            raise Denied("statement_binding")
        if [line[k] for k in columns[3:6]] != [str(e.usage.hit), str(e.usage.miss), str(e.usage.output)]:
            raise Denied("statement_usage")
        if not re.fullmatch(r"0\.[0-9]{1,9}", line["amount_cny"]):
            raise Denied("statement_amount")
        amount = int(Decimal(line["amount_cny"]) * 1_000_000_000)
        if amount != e.expected:
            raise Denied("statement_amount")
        total += amount
    if expected or total != summary["expected_nano"]:
        raise Denied("statement_incomplete")
    return {**summary, "lines_sha256": sha256(source).hexdigest(), "confirmed_nano": total, "tariff": TARIFF}


async def entries_for(conn: Any, wallet: str, batch: str) -> list[Entry]:
    rows = await conn.fetch(
        """SELECT c.provider_id,c.usage,a.period,a.expected_nano,a.balance_delta_nano,a.unit_nano
        FROM assistant_choice_calls c JOIN assistant_choice_accruals a USING(call_id)
        WHERE c.wallet=$1 AND $2=ANY(c.buckets) AND c.state='pending'""",
        wallet,
        batch,
    )
    return [
        Entry(r["provider_id"], Usage.model_validate(r["usage"]), r["period"], r["expected_nano"], r["balance_delta_nano"], r["unit_nano"])
        for r in rows
    ]


async def accrue(budget: Any, grant: Grant, call_id: UUID, provider_id: str, usage: Usage, delta: int, unit: int) -> None:
    """Record an exact usage receipt, leaving the full reservation in force until bill review."""
    period = grant.statement_period
    if not period:
        raise Denied("no_statement_grant")
    e = Entry(provider_id, usage, period, usage.cost(period), delta, unit)
    async with budget.store.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,44))", grant.wallet)
        previous = await entries_for(conn, grant.wallet, scope(grant))
        batch_summary([*previous, e])
        row = await conn.fetchrow(
            """UPDATE assistant_choice_calls SET state='pending',reason='awaiting_statement',updated_at=clock_timestamp()
            WHERE call_id=$1 AND grant_id=$2 AND provider_id=$3 AND usage=$4 AND state='sent'
            AND reserved_nano >= $5 AND policy_hash=$6 RETURNING turn_key""",
            call_id,
            grant.grant_id,
            provider_id,
            usage.model_dump(),
            e.expected,
            digest(grant.policy()),
        )
        if not row:
            raise Denied("accrual_conflict")
        await conn.execute(
            """INSERT INTO assistant_choice_accruals(call_id,period,expected_nano,balance_delta_nano,unit_nano)
                       VALUES($1,$2,$3,$4,$5)""",
            call_id,
            period,
            e.expected,
            delta,
            unit,
        )
        await budget._event(conn, grant.grant_id, row["turn_key"], call_id, "awaiting_statement")


async def post_statement(budget: Any, grant: Grant, original: bytes, lines: bytes, reviewer: str) -> dict[str, Any]:
    """Offline accounting admin only. Verify the issuer/export before supplying reviewed rows."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", reviewer) or not original:
        raise Denied("missing_statement_review")
    batch = scope(grant)
    source_hash = sha256(original).hexdigest()
    async with budget.store.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,44))", grant.wallet)
        if await conn.fetchval(
            "SELECT EXISTS(SELECT FROM assistant_choice_statements WHERE source_hash=$1 OR batch_scope=$2)", source_hash, batch
        ):
            raise Denied("duplicate_statement")
        entries = await entries_for(conn, grant.wallet, batch)
        count = await conn.fetchval(
            """SELECT count(*) FROM assistant_choice_calls
            WHERE wallet=$1 AND $2=ANY(buckets) AND state!='cancelled'""",
            grant.wallet,
            batch,
        )
        if count != len(entries):
            raise Denied("batch_incomplete")
        summary = match_statement(entries, lines)
        await conn.execute(
            """INSERT INTO assistant_choice_statements(source_hash,wallet,batch_scope,reviewed_by,total_nano,details)
           VALUES($1,$2,$3,$4,$5,$6)""",
            source_hash,
            grant.wallet,
            batch,
            reviewer,
            summary["confirmed_nano"],
            summary,
        )
        rows = await conn.fetch(
            """UPDATE assistant_choice_calls c SET state='settled',charged_nano=a.expected_nano,
            reason='statement_confirmed',updated_at=clock_timestamp() FROM assistant_choice_accruals a
            WHERE c.call_id=a.call_id AND c.wallet=$1 AND $2=ANY(c.buckets) AND c.state='pending'
            AND c.reason='awaiting_statement' RETURNING c.call_id,c.turn_key,c.grant_id""",
            grant.wallet,
            batch,
        )
        if len(rows) != len(entries):
            raise Denied("statement_conflict")
        for row in rows:
            await budget._event(conn, row["grant_id"], row["turn_key"], row["call_id"], "statement_confirmed")
        return summary
