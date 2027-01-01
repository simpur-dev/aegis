"""Three-domain S4.4 acceptance in a disposable clone. Offline unless explicitly approved.

Provide the pinned seed and the previous private offline report directory.
The paid pass is one-shot per report. Never retry it with a fresh directory.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from uuid import uuid4

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import assistant_s41 as replay
from scripts import assistant_s42 as harness
from scripts.assistant_s41_checks import ledger
from scripts.assistant_s44 import RAIN, RESEARCH, SUFFIX

BATCH = "s44_acceptance"
LIMIT = 100_000_000  # 0.10 CNY in nano-CNY
DOMAINS = ("research", "duty", "rain")
HOST = "api.deepseek.com"


def configure(out, live):
    """No configured services or model keys in the application, even in the paid pass."""
    for key in list(os.environ):
        if key.startswith(("AEGIS_", "OPENAI_", "DEEPSEEK_", "LANGCHAIN_", "LANGSMITH_", "POSTGRES_", "OTEL_")):
            del os.environ[key]
    out.mkdir()
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        HF_HUB_OFFLINE="1",
        OTEL_SDK_DISABLED="true",
        AEGIS_RECEIPT_DIR=str(out / "receipts"),
        AEGIS_HAZARD_RUNS_DB=str(out / "runs.sqlite"),
        AEGIS_HAZARD_REVIEW_DB=str(out / "reviews.sqlite"),
        AEGIS_HAZARD_CHECKPOINT_DB=str(out / "checkpoints.sqlite"),
        AEGIS_HAZARD_FEEDBACK_MEMORY=str(out / "memory.json"),
    )
    for feature in (
        "HAZARD_LLM",
        "WEATHER_MAP",
        "WEATHER_LIVE",
        "PRECIP_LIVE",
        "AMAP_GEOCODE",
        "SATELLITE",
        "TERRAIN",
        "LANDCOVER",
        "ZONES",
        "LITERATURE",
    ):
        os.environ[f"AEGIS_{feature}_ENABLED"] = "0"
    if not live:
        sys.addaudithook(harness.duty.offline)
        return

    addresses = {r[4][0] for r in socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)}

    def allow_provider(event, args):
        if event == "socket.getaddrinfo" and args[0] in (HOST, HOST.encode()) and str(args[1]) == "443":
            return
        if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] in addresses and args[1][1] == 443:
            return
        harness.duty.offline(event, args)

    sys.addaudithook(allow_provider)


def load_channel(folder, plans, *, live):
    from dotenv import dotenv_values

    from aegis.services.llm.decision_budget import MAX_CHARGE, MODEL
    from aegis.services.llm.decision_channel import DecisionChannel

    class AuditedChannel(DecisionChannel):
        domain = ""
        sent = 1  # research was already dispatched
        readings = 0
        before = None
        delta = None
        failure = None

        async def _request(self, menu=None):
            if menu is not None:
                assert menu.domain == self.domain == DOMAINS[self.sent]
                bound = plans[self.domain][0]
                assert menu.options == bound.options and menu.flags == bound.flags
                assert self.readings == 1 and (self.sent + 1) * MAX_CHARGE <= LIMIT
                # Exclusive create before dispatch. A crash never grants a second attempt.
                replay.save(
                    folder / f"{self.domain}-dispatch.json",
                    {
                        "at": datetime.now(UTC).isoformat(),
                        "domain": self.domain,
                        "model": MODEL,
                        "options": list(menu.options),
                        "max_nano": MAX_CHARGE,
                    },
                )
                self.sent += 1
            try:
                data = await super()._request(menu)
            except BaseException as exc:
                self.failure = type(exc).__name__
                raise
            if menu is not None:
                # Only capture allowlisted billing field names. Never store generated free text.
                # Do not store any generated free text, authorization headers or account balances.
                usage = data.get("usage") or {}
                replay.save(
                    folder / f"{self.domain}-invoice.json",
                    {
                        "at": datetime.now(UTC).isoformat(),
                        "id": data.get("id"),
                        "model": data.get("model"),
                        "possible_cost_fields": [k for k in ("cost", "total_cost", "amount", "fee") if k in usage],
                        "usage": {
                            k: usage.get(k)
                            for k in (
                                "prompt_cache_hit_tokens",
                                "prompt_cache_miss_tokens",
                                "completion_tokens",
                                "prompt_tokens",
                                "total_tokens",
                            )
                        },
                    },
                )
            return data

        async def balance_sample(self):
            assert self.readings < 2
            self.readings += 1
            value = await super().balance_sample()
            if self.readings == 1:
                self.before = value
            else:
                self.delta, unit = self.before.delta(value)
                replay.save(
                    folder / f"{self.domain}-balance.json",
                    {"delta_nano": self.delta, "unit_nano": unit, "at": datetime.now(UTC).isoformat()},
                )
            return value

    if not live:
        import httpx

        from aegis.services.llm.decision_budget import ORIGIN
        from scripts.assistant_s44 import Fixture

        simulated = Fixture()
        simulated.mode = "coarse"
        return AuditedChannel("fixture", ORIGIN, transport=httpx.MockTransport(simulated))
    settings = dotenv_values(replay.ROOT / "backend" / ".env", interpolate=False)
    return AuditedChannel(settings.get("AEGIS_LLM_API_KEY") or "", settings.get("AEGIS_LLM_BASE_URL") or "")


def previous_receipt(folder, bound):
    """Read the original immutable record. Never fabricate a missing research choice."""
    from aegis.services.llm.decision_accounts import Entry
    from aegis.services.llm.decision_budget import MAX_CHARGE, MODEL, TARIFF, Usage

    def read(name):
        return json.loads((folder / name).read_bytes())

    assessment = read("assessment.json")
    for name, checksum in assessment["sha256"].items():
        assert Path(name).name == name and replay.digest(folder / name) == checksum
    limits = read("limits.json")
    assert limits["wallet_nano"] == LIMIT and limits["model"] == MODEL and limits["tariff"] == TARIFF
    assert limits["max_calls_per_question"] == 1 and tuple(limits["domains"]) == DOMAINS
    previous = read("research-audit.json")
    [row] = previous["calls"]
    receipt = read("research-invoice.json")
    raw = receipt["usage"]
    usage = Usage(hit=raw["prompt_cache_hit_tokens"], miss=raw["prompt_cache_miss_tokens"], output=raw["completion_tokens"])
    assert usage.miss + usage.hit == raw["prompt_tokens"] == raw["total_tokens"] - usage.output
    assert usage.model_dump() == row["usage"] and receipt["id"] == row["provider_id"] and receipt["model"] == MODEL
    assert row["parent_hash"] == bound.fingerprint and row["reserved_nano"] == MAX_CHARGE and row["state"] == "pending"
    assert row["charged_nano"] is None and row["selected"] is None and previous["ledger_unchanged"]
    assert row["reason"] == "balance_mismatch" and row["domain"] == "research" and assessment["actual_calls"] == 1
    assert previous["balance_delta_nano"] == read("research-balance.json")["delta_nano"] == 0
    assert read("balance-precision.json")["decimal_places_returned"]["total_balance"] == 2
    entry = Entry(row["provider_id"], usage, assessment["rate_window"], assessment["estimated_nano"], 0, 10_000_000)
    return entry, row, datetime.fromisoformat(limits["expires"])


async def restore_research(budget, grant, row, entry, *, fixture):
    """Import only a validated historical reservation with its original disabled grant."""
    from uuid import UUID

    from aegis.integrations.dataset_catalog import digest

    if not fixture and digest(grant.policy()) != row["policy_hash"]:
        raise RuntimeError("Cannot match original key/scope and policy; no request sent")
    assert list(grant.caps()) == row["buckets"] and row["grant_id"] == grant.grant_id
    async with budget.store.acquire() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO assistant_choice_grants(grant_id,policy,enabled) VALUES($1,$2,false)", grant.grant_id, grant.policy()
        )
        await conn.execute("INSERT INTO assistant_choice_wallets VALUES($1,$2)", grant.credential_hash, grant.wallet)
        for bucket, amount in grant.caps().items():
            await conn.execute("INSERT INTO assistant_choice_caps VALUES($1,$2)", bucket, amount)
        call = UUID(row["call_id"])
        await conn.execute(
            """INSERT INTO assistant_choice_calls
              (call_id,grant_id,wallet,buckets,turn_key,parent_hash,payload_hash,policy_hash,domain,state,
               reserved_nano,provider_id,usage,reason,created_at)
              VALUES($1,$2,$3,$4,$5,$6,$7,$8,'research','pending',$9,$10,$11,'awaiting_statement',$12)""",
            call,
            grant.grant_id,
            grant.wallet,
            row["buckets"],
            row["turn_key"],
            row["parent_hash"],
            row["payload_hash"],
            row["policy_hash"],
            row["reserved_nano"],
            entry.provider_id,
            entry.usage.model_dump(),
            datetime.fromisoformat(row["created_at"]),
        )
        await conn.execute(
            """INSERT INTO assistant_choice_accruals (call_id,period,expected_nano,balance_delta_nano,unit_nano)
              VALUES($1,$2,$3,$4,$5)""",
            call,
            entry.period,
            entry.expected,
            entry.delta,
            entry.unit,
        )
        await budget._event(conn, grant.grant_id, row["turn_key"], call, "historical_receipt_imported")


async def verify(ctn, client, store, seed, report, reference, live, out):
    from aegis.api.access import select
    from aegis.integrations.dataset_catalog import digest
    from aegis.services.assistant.selector import Evidence
    from aegis.services.llm.decision_accounts import batch_summary, entries_for, scope
    from aegis.services.llm.decision_budget import MAX_CHARGE, MODEL, ORIGIN, TARIFF, Grant

    db = ctn.bundle.durability
    selector = ctn.assistant._selector
    assert selector and not ctn.assistant.llm_available and selector.profile == BATCH
    assert MODEL == "deepseek-flash" and ORIGIN == "https://api.deepseek.com" and 0 < MAX_CHARGE * 3 <= LIMIT
    async with db.acquire() as conn:
        for table in ("assistant_choice_calls", "assistant_choice_grants", "assistant_choice_wallets"):
            assert not await conn.fetchval(f"SELECT count(*) FROM {table}")
    initial = await ledger(ctn, store)
    profile = (await client.get("/api/v1/access/me")).raise_for_status().json()
    warning = json.loads((seed / "exercise-5039.json").read_bytes())["answer"]["warning_id"]
    questions = {"research": RESEARCH, "duty": "值班查证 " + warning, "rain": RAIN}
    plans = {}
    for domain in DOMAINS:
        question = questions[domain]
        project = "paper" if domain == "research" else None
        actor = select(profile, project)
        assert actor
        frames = await harness.chat(client, project, question, idempotency_key=uuid4().hex)
        assert not any(f["type"] in ("error", "proposal") for f in frames)
        [answer] = [f for f in frames if f["type"] == "answer"]
        raw = [f for f in frames if f["type"] == "result"]
        bound = Evidence.bind(raw, answer["verification"]["state"])
        assert bound and bound.domain == domain and len(bound.options) >= 2
        assert bound.fingerprint == reference[domain]["evidence"]
        for option in bound.options:
            assert bound.project(option)
        plans[domain] = (bound, project, digest(actor.scope_id), question + SUFFIX)
        print("verified local evidence", domain, bound.options, flush=True)
    assert initial == await ledger(ctn, store)
    original = report / "live"
    first, row, old_expiry = previous_receipt(original, plans["research"][0])
    folder = (original / "remaining") if live else out
    if live and folder.exists():
        raise RuntimeError("Existing continuation. Do not replay.")
    channel = load_channel(folder, plans, live=live)
    expiry = datetime.now(UTC) + timedelta(minutes=5)

    def grant_for(domain, deadline):
        bound, _, scope_hash, question = plans[domain]
        return Grant(
            grant_id=f"check-{domain}",
            phase="acceptance",
            wallet="acceptance",
            batch=BATCH,
            arm="C",
            credential_hash=channel.credential_hash,
            question=domain,
            question_hash=digest(question),
            domain=domain,
            scope_hash=scope_hash,
            source_hash=bound.fingerprint,
            target=ORIGIN,
            model=MODEL,
            tariff=TARIFF,
            permission="approved_derived_flags_only",
            fields="domain,flags,options",
            expires_at=deadline,
            tariff_until=deadline,
            question_nano=MAX_CHARGE,
            arm_nano=LIMIT,
            batch_nano=LIMIT,
            phase_nano=LIMIT,
            wallet_nano=LIMIT,
            max_calls=1,
            statement_period=None if domain == "research" else "off_peak",
        )

    await restore_research(selector.budget, grant_for("research", old_expiry), row, first, fixture=not live)
    if live:
        local = datetime.now(UTC) + timedelta(hours=8)
        if local.weekday() < 5 and (local.hour in (9, 10, 11, 14, 15, 16, 17) or (local.hour in (8, 13) and local.minute >= 55)):
            raise RuntimeError("Off-peak acceptance window required")
        folder.mkdir()
    replay.save(
        folder / "authorization.json",
        {
            "provider": "deepseek-flash",
            "historical_calls": 1,
            "allow": ["duty", "rain"],
            "tariff": TARIFF,
            "limit_nano": LIMIT,
            "real_model": live,
            "expires": expiry.isoformat(),
            "previous_sha": replay.digest(original / "assessment.json"),
        },
    )
    selector.gateway.decision_channel = lambda: channel
    processed = 1
    for domain in DOMAINS[1:]:
        bound, project, _, question = plans[domain]
        channel.domain = domain
        channel.before = channel.delta = channel.failure = None
        channel.readings = 0
        grant = grant_for(domain, expiry)
        await selector.budget.provision(grant)
        assert (processed + 1) * MAX_CHARGE <= LIMIT
        start = monotonic()
        focus = {}
        try:
            frames = await harness.chat(client, project, question, idempotency_key=uuid4().hex)
            assert not any(f["type"] in ("proposal", "error") for f in frames)
            [answer] = [f for f in frames if f["type"] == "answer"]
            focus = answer["focus"]
        finally:
            elapsed_ms = round((monotonic() - start) * 1000)
            # A reply could have failed schema checks after a billable request.
            if channel.sent > processed and channel.readings == 1:
                with contextlib.suppress(Exception):
                    await channel.balance_sample()
            async with db.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM assistant_choice_calls WHERE grant_id=$1", grant.grant_id)
                events = await conn.fetch(
                    "SELECT reason,created_at FROM assistant_choice_audit WHERE grant_id=$1 ORDER BY id", grant.grant_id
                )
                pending = await entries_for(conn, grant.wallet, scope(grant))
            record = json.loads(json.dumps({"calls": [dict(r) for r in rows], "events": [dict(r) for r in events]}, default=str))
            record.update(
                domain=domain,
                elapsed_ms=elapsed_ms,
                balance_delta_nano=channel.delta,
                reason=focus.get("reason"),
                fault=channel.failure,
                selected=focus.get("check"),
                mode=focus.get("mode"),
                ledger_unchanged=initial == await ledger(ctn, store),
                candidate_checks=list(bound.options),
                batch=batch_summary(pending),
            )
            replay.save(folder / f"{domain}-audit.json", record)
            print("result", domain, focus.get("reason"), focus.get("check"), channel.failure, channel.delta, elapsed_ms, flush=True)
        [row] = rows
        if row["state"] != "pending" or row["reason"] != "awaiting_statement" or focus["reason"] != "verified":
            raise RuntimeError("Stopped at first unverified receipt or anomalous charge")
        assert record["ledger_unchanged"] and focus["mode"] == "model" and channel.sent == processed + 1
        assert row["charged_nano"] is None and row["parent_hash"] == bound.fingerprint
        assert row["selected"] == focus["check"] and row["result_hash"] == digest(bound.project(row["selected"])) == digest(focus["text"])
        assert record["batch"]["count"] == processed + 1
        processed += 1
    assert processed == channel.sent == 3 and processed * MAX_CHARGE <= LIMIT
    replay.save(
        folder / "batch.json",
        {
            **record["batch"],
            "statement_status": "outstanding",
            "confirmed_nano": None,
            "reserved_nano": processed * MAX_CHARGE,
            "real_continuation": live,
            "executed": ["duty", "rain"],
            "original_research_choice_verified": False,
            "promoted": False,
        },
    )
    print("validated", processed, "receipts including archived research; awaiting statement", "live" if live else "fixture")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument(
        "--approved-remaining-two-cny-010", action="store_true", help="Requires separate authorization for the two outstanding reads."
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions must be enabled")
    live = args.approved_remaining_two_cny_010
    seed = replay.private(args.seed)
    report = args.report.resolve()
    if report.parent != replay.ROOT / "reports" or not re.fullmatch("assistant-s44-[0-9]{8}", report.name):
        parser.error("Use the original offline report")
    offline = report / "candidate/selection.json"
    manifest = json.loads((report / "comparison.json").read_bytes())
    assert not manifest["differences"] and manifest["candidate_sha"] == replay.digest(offline)
    reference = json.loads(offline.read_bytes())
    assert reference["ledger_unchanged"] and not reference["paid_calls"] and len(reference["controls"]) >= 20
    if live and (report / "live" / "remaining").exists():
        parser.error("Existing attempt, inspect prior receipts")
    image = subprocess.check_output(["docker", "image", "inspect", replay.IMAGE, "--format", "{{.Id}}"], text=True).strip()
    assert re.fullmatch("sha256:[a-f0-9]{64}", image) and replay.digest(replay.LOCK) == replay.LOCK_DIGEST
    replay.verify_seed(seed, manifest["seed_sha256"], image, harness.REFERENCE)
    tag = secrets.token_hex(4)
    out = replay.private(replay.WORK / f"duty-{tag}")
    print("isolated", out.name, flush=True)
    with replay.postgres(tag, image, restore=True) as (cid, db, env):
        with (seed / "postgres.dump").open("rb") as src:
            subprocess.run(
                ["docker", "exec", "-i", cid, "pg_restore", "-U", "s0", "-d", db, "--no-owner", "--no-privileges", "--exit-on-error"],
                stdin=src,
                check=True,
            )
        configure(out, live)
        sys.path.insert(0, str(replay.ROOT / "backend/src"))

        async def run(ctn, client, store):
            await verify(ctn, client, store, seed, report, reference, live, out)

        asyncio.run(harness.in_clone(env["S2_DUTY_DSN"], seed, db, run, batch=BATCH))
    replay.verify_seed(seed, manifest["seed_sha256"], image, harness.REFERENCE)


if __name__ == "__main__":
    main()
