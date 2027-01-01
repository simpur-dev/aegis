"""PostgreSQL accounting for bounded assistant selections. All amounts in 1e-9 CNY."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from aegis.integrations.dataset_catalog import digest

MODEL = "deepseek-flash"
ORIGIN = "https://api.deepseek.com"
TARIFF = "deepseek-flash-cny-20261231"
# CNY per million tokens converted to integer nano-CNY per token.
PRICES = {"peak": (40, 2000, 8000), "off_peak": (20, 1000, 4000)}
MAX_INPUT = 4096
MAX_OUTPUT = 64
MAX_CHARGE = MAX_INPUT * 2000 + MAX_OUTPUT * 8000
Domain = Literal["research", "duty", "rain"]
Code = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Pin = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Cap = Annotated[int, Field(strict=True, gt=0, le=10**15)]


class Denied(Exception):
    """Only fixed local reason codes may leave the guard."""


class Grant(BaseModel):
    """Provisioned by an administrator. Never derived from a chat request."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    grant_id: Code
    phase: Literal["acceptance", "pilot", "formal"]
    wallet: Code
    credential_hash: Pin
    batch: Code
    arm: Literal["C"]
    question: Code
    question_hash: Pin
    source_hash: Pin
    domain: Domain
    scope_hash: Pin
    target: Literal["https://api.deepseek.com"]
    model: Literal["deepseek-flash"]
    tariff: Literal["deepseek-flash-cny-20261231"]
    permission: Literal["approved_derived_flags_only"]
    fields: Literal["domain,flags,options"]
    expires_at: AwareDatetime
    tariff_until: AwareDatetime
    question_nano: Cap
    arm_nano: Cap
    batch_nano: Cap
    phase_nano: Cap
    wallet_nano: Cap
    max_calls: Annotated[int, Field(strict=True, ge=1, le=1000000)]
    # Explicit opt-in only. Older authorizations retain exact per-call reconciliation.
    statement_period: Literal["peak", "off_peak"] | None = None

    def policy(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)

    def valid(self) -> bool:
        return datetime.now(UTC) < min(self.expires_at, self.tariff_until)

    def caps(self) -> dict[str, int]:
        stage = f"{self.wallet}/{self.phase}"
        batch = f"{stage}/{self.batch}"
        arm = f"{batch}/{self.arm}"
        return {
            self.wallet: self.wallet_nano,
            stage: self.phase_nano,
            batch: self.batch_nano,
            arm: self.arm_nano,
            f"{arm}/{self.question}": self.question_nano,
        }


class Usage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    hit: int = Field(ge=0, le=MAX_INPUT)
    miss: int = Field(ge=0, le=MAX_INPUT)
    output: int = Field(ge=1, le=MAX_OUTPUT)

    def cost(self, period: str) -> int:
        if period not in PRICES or not 0 < self.hit + self.miss <= MAX_INPUT:
            raise Denied("tariff_or_tokens")
        hit, miss, out = PRICES[period]
        return self.hit * hit + self.miss * miss + self.output * out

    def reconcile(self, delta: int) -> str:
        for period in PRICES:
            if self.cost(period) == delta:
                return period
        raise Denied("balance_mismatch")


class DecisionBudget:
    def __init__(self, store: Any):
        self.store = store

    async def provision(self, grant: Grant) -> None:
        """Offline administrative operation, never exposed as an assistant action."""
        if not grant.valid():
            raise Denied("expired")
        async with self.store.acquire() as conn:
            await conn.execute("INSERT INTO assistant_choice_grants(grant_id,policy) VALUES($1,$2)", grant.grant_id, grant.policy())

    async def lookup(self, profile: str, question_hash: str, scope_hash: str, domain: Domain) -> Grant:
        async with self.store.acquire() as conn:
            rows = await conn.fetch(
                """SELECT policy FROM assistant_choice_grants WHERE enabled AND policy->>'batch'=$1
                   AND policy->>'question_hash'=$2 AND policy->>'scope_hash'=$3 AND policy->>'domain'=$4 LIMIT 2""",
                profile,
                question_hash,
                scope_hash,
                domain,
            )
        if len(rows) != 1:
            raise Denied("no_grant")
        try:
            grant = Grant.model_validate(rows[0]["policy"])
        except ValueError:
            raise Denied("unknown_limits") from None
        if not grant.valid():
            raise Denied("expired")
        return grant

    async def _lock(self, conn: Any, grant: Grant) -> None:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,44))", grant.wallet)
        active = await conn.fetchval(
            """SELECT enabled AND policy=$2 AND clock_timestamp()<LEAST(
                   (policy->>'expires_at')::timestamptz,(policy->>'tariff_until')::timestamptz)
                   FROM assistant_choice_grants WHERE grant_id=$1 FOR UPDATE""",
            grant.grant_id,
            grant.policy(),
        )
        if not active or not grant.valid():
            raise Denied("grant_changed")

    async def check(self, grant: Grant) -> None:
        async with self.store.acquire() as conn, conn.transaction():
            await self._lock(conn, grant)

    async def reserve(self, grant: Grant, turn: str, parent: str, payload: str) -> UUID:
        if grant.source_hash != parent:
            raise Denied("stale_parent")
        call_id = uuid4()
        async with self.store.acquire() as conn, conn.transaction():
            await self._lock(conn, grant)
            await conn.execute(
                "INSERT INTO assistant_choice_wallets VALUES($1,$2) ON CONFLICT DO NOTHING", grant.credential_hash, grant.wallet
            )
            wallet = await conn.fetchval("SELECT wallet FROM assistant_choice_wallets WHERE credential_hash=$1", grant.credential_hash)
            if wallet != grant.wallet:
                raise Denied("wallet_changed")
            if await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM assistant_choice_calls WHERE wallet=$1 AND turn_key=$2)", grant.wallet, turn
            ):
                raise Denied("duplicate_turn")
            if (
                await conn.fetchval(
                    """SELECT count(*) FROM assistant_choice_calls
                    WHERE grant_id=$1 AND state!='cancelled'""",
                    grant.grant_id,
                )
                >= grant.max_calls
            ):
                raise Denied("call_limit")
            caps = grant.caps()
            for bucket, cap in caps.items():
                await conn.execute("INSERT INTO assistant_choice_caps VALUES($1,$2) ON CONFLICT DO NOTHING", bucket, cap)
                if await conn.fetchval("SELECT ceiling FROM assistant_choice_caps WHERE bucket=$1", bucket) != cap:
                    raise Denied("cap_changed")
            totals = await conn.fetch(
                """SELECT bucket,sum(coalesce(charged_nano,reserved_nano)) AS total
                      FROM assistant_choice_calls CROSS JOIN LATERAL unnest(buckets) AS bucket
                      WHERE wallet=$1 AND state!='cancelled' GROUP BY bucket""",
                grant.wallet,
            )
            used = {r["bucket"]: int(r["total"]) for r in totals}
            if any(used.get(k, 0) + MAX_CHARGE > limit for k, limit in caps.items()):
                raise Denied("budget_exhausted")
            # Only individually receipted accruals with a compatible balance check
            # may coexist, inside ONE authorized billing batch. Still reserve in full.
            batch_scope = f"{grant.wallet}/{grant.phase}/{grant.batch}"
            if await conn.fetchval("SELECT EXISTS(SELECT FROM assistant_choice_statements WHERE batch_scope=$1)", batch_scope):
                raise Denied("batch_closed")
            if await conn.fetchval(
                """SELECT EXISTS(SELECT FROM assistant_choice_calls c
                    JOIN assistant_choice_grants g USING(grant_id)
                    LEFT JOIN assistant_choice_accruals a USING(call_id)
                    WHERE c.wallet=$1 AND c.state IN ('reserved','sent','pending') AND NOT (
                        $2::boolean AND c.state='pending' AND c.reason='awaiting_statement'
                        AND a.call_id IS NOT NULL AND $3=ANY(c.buckets)
                        AND (g.policy->>'credential_hash') IS NOT DISTINCT FROM $4::text
                        AND (g.policy->>'tariff') IS NOT DISTINCT FROM $5::text
                    ))""",
                grant.wallet,
                grant.statement_period is not None,
                batch_scope,
                grant.credential_hash,
                grant.tariff,
            ):
                raise Denied("wallet_open")
            await conn.execute(
                """INSERT INTO assistant_choice_calls
                (call_id,grant_id,wallet,buckets,turn_key,parent_hash,payload_hash,policy_hash,domain,state,reserved_nano,reason)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,'reserved',$10,'reserved')""",
                call_id,
                grant.grant_id,
                grant.wallet,
                list(caps),
                turn,
                parent,
                payload,
                digest(grant.policy()),
                grant.domain,
                MAX_CHARGE,
            )
            await self._event(conn, grant.grant_id, turn, call_id, "reserved")
        return call_id

    @staticmethod
    async def _event(conn: Any, grant: str, turn: str, call: UUID | None, reason: str) -> None:
        await conn.execute(
            "INSERT INTO assistant_choice_audit(grant_id,turn_key,call_id,reason) VALUES($1,$2,$3,$4)", grant, turn, call, reason
        )

    async def audit(self, grant_id: str, turn: str, reason: str, call_id: UUID | None = None) -> None:
        async with self.store.acquire() as conn:
            await self._event(conn, grant_id, turn, call_id, reason)

    async def sent(self, grant: Grant, call_id: UUID) -> None:
        async with self.store.acquire() as conn, conn.transaction():
            await self._lock(conn, grant)
            row = await conn.fetchrow(
                """UPDATE assistant_choice_calls SET state='sent',reason='sent',updated_at=clock_timestamp()
                WHERE call_id=$1 AND grant_id=$2 AND state='reserved' RETURNING turn_key""",
                call_id,
                grant.grant_id,
            )
            if not row:
                raise Denied("stale_reservation")
            await self._event(conn, grant.grant_id, row["turn_key"], call_id, "sent")

    async def interrupt(self, call_id: UUID, reason: str) -> None:
        async with self.store.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """UPDATE assistant_choice_calls SET
                    state=CASE WHEN state='reserved' THEN 'cancelled' ELSE 'pending' END,
                    reason=$2, updated_at=clock_timestamp()
                    WHERE call_id=$1 AND state IN ('reserved','sent') RETURNING grant_id,turn_key""",
                call_id,
                reason,
            )
            if row:
                await self._event(conn, row["grant_id"], row["turn_key"], call_id, reason)

    async def attach(self, call_id: UUID, provider_id: str, usage: Usage) -> None:
        """Persist a received provider invoice before the second balance read can fail."""
        async with self.store.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """UPDATE assistant_choice_calls SET provider_id=$2,usage=$3,updated_at=clock_timestamp()
                WHERE call_id=$1 AND state='sent' AND provider_id IS NULL RETURNING grant_id,turn_key""",
                call_id,
                provider_id,
                usage.model_dump(),
            )
            if not row:
                raise Denied("receipt_conflict")
            await self._event(conn, row["grant_id"], row["turn_key"], call_id, "receipt_received")

    async def settle(self, call_id: UUID, provider_id: str, usage: Usage, delta: int) -> None:
        """Both immediate settlement and audited manual settlement require an exact charge."""
        period = usage.reconcile(delta)
        if not provider_id or len(provider_id) > 128 or type(delta) is not int:
            raise Denied("receipt_invalid")
        async with self.store.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """UPDATE assistant_choice_calls SET state='settled',reason='settled',
                charged_nano=$2,usage=$3,provider_id=$4,updated_at=clock_timestamp()
                WHERE call_id=$1 AND state IN ('sent','pending') AND $2<=reserved_nano
                  AND NOT EXISTS(SELECT FROM assistant_choice_accruals WHERE call_id=$1)
                  AND NOT EXISTS(SELECT FROM assistant_choice_grants g WHERE g.grant_id=assistant_choice_calls.grant_id
                      AND g.policy->>'statement_period' IS NOT NULL)
                  AND (provider_id IS NULL OR (provider_id=$4 AND usage=$5)) RETURNING grant_id,turn_key""",
                call_id,
                delta,
                {**usage.model_dump(), "period": period},
                provider_id,
                usage.model_dump(),
            )
            if not row:
                raise Denied("settlement_conflict")
            await self._event(conn, row["grant_id"], row["turn_key"], call_id, "settled")

    async def finish(self, grant: Grant, call_id: UUID, selected: str, result_hash: str) -> None:
        async with self.store.acquire() as conn, conn.transaction():
            await self._lock(conn, grant)
            row = await conn.fetchrow(
                """UPDATE assistant_choice_calls SET selected=$3,result_hash=$4,
                 reason=CASE WHEN state='settled' THEN 'verified' ELSE reason END,updated_at=clock_timestamp()
                 WHERE call_id=$1 AND grant_id=$2 AND selected IS NULL AND (state='settled'
                 OR ($5::boolean AND state='pending' AND reason='awaiting_statement'
                 AND EXISTS(SELECT FROM assistant_choice_accruals WHERE call_id=$1))) RETURNING turn_key""",
                call_id,
                grant.grant_id,
                selected,
                result_hash,
                grant.statement_period is not None,
            )
            if not row:
                raise Denied("already_used")
            await self._event(conn, grant.grant_id, row["turn_key"], call_id, "verified")
