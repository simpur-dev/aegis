"""Three-domain S4.4 acceptance in a disposable clone. Offline unless explicitly approved.

Provide the pinned seed and the previous private offline report directory.
The paid pass is one-shot per report. Never retry it with a fresh directory.
"""

from __future__ import annotations

import argparse
import asyncio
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

import contextlib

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


def load_channel(folder, plans):
    from dotenv import dotenv_values

    from aegis.services.llm.decision_budget import MAX_CHARGE, MODEL
    from aegis.services.llm.decision_channel import DecisionChannel

    class AuditedChannel(DecisionChannel):
        domain = ""
        sent = 0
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
                # Do not store any generated free text, authorization headers or account balances.
                usage = data.get("usage") or {}
                replay.save(
                    folder / f"{self.domain}-invoice.json",
                    {
                        "at": datetime.now(UTC).isoformat(),
                        "id": data.get("id"),
                        "model": data.get("model"),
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

        async def balance(self):
            assert self.readings < 2
            self.readings += 1
            value = await super().balance()
            if self.readings == 1:
                self.before = value
            else:
                self.delta = self.before - value
                replay.save(folder / f"{self.domain}-balance.json", {"delta_nano": self.delta, "at": datetime.now(UTC).isoformat()})
            return value

    settings = dotenv_values(replay.ROOT / "backend" / ".env", interpolate=False)
    return AuditedChannel(settings.get("AEGIS_LLM_API_KEY") or "", settings.get("AEGIS_LLM_BASE_URL") or "")


async def verify(ctn, client, store, seed, report, reference, live):
    from aegis.api.access import select
    from aegis.integrations.dataset_catalog import digest
    from aegis.services.assistant.selector import Evidence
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
    if not live:
        print("offline preflight passed; no key read")
        return

    folder = report / "live"
    if folder.exists():
        raise RuntimeError("Existing acceptance pass. Do not replay.")
    channel = load_channel(folder, plans)
    folder.mkdir()
    expiry = datetime.now(UTC) + timedelta(minutes=5)
    replay.save(
        folder / "limits.json",
        {
            "model": MODEL,
            "domains": list(DOMAINS),
            "phase": "acceptance",
            "wallet_nano": LIMIT,
            "max_calls_per_question": 1,
            "tariff": TARIFF,
            "expires": expiry.isoformat(),
        },
    )
    # The generic gateway contains no real credential. Only supply a credential to its selection channel.
    selector.gateway.decision_channel = lambda: channel
    charges = 0
    passed = 0
    for domain in DOMAINS:
        bound, project, scope, question = plans[domain]
        channel.domain = domain
        channel.before = channel.delta = channel.failure = None
        channel.readings = 0
        grant = Grant(
            grant_id=f"check-{domain}",
            phase="acceptance",
            wallet="acceptance",
            batch=BATCH,
            arm="C",
            credential_hash=channel.credential_hash,
            question=domain,
            question_hash=digest(question),
            domain=domain,
            scope_hash=scope,
            source_hash=bound.fingerprint,
            target=ORIGIN,
            model=MODEL,
            tariff=TARIFF,
            permission="approved_derived_flags_only",
            fields="domain,flags,options",
            expires_at=expiry,
            tariff_until=expiry,
            question_nano=MAX_CHARGE,
            arm_nano=LIMIT,
            batch_nano=LIMIT,
            phase_nano=LIMIT,
            wallet_nano=LIMIT,
            max_calls=1,
        )
        await selector.budget.provision(grant)
        assert charges + MAX_CHARGE <= LIMIT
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
            if channel.sent > passed and channel.readings == 1:
                with contextlib.suppress(Exception):
                    await channel.balance()
            async with db.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM assistant_choice_calls WHERE grant_id=$1", grant.grant_id)
                events = await conn.fetch(
                    "SELECT reason,created_at FROM assistant_choice_audit WHERE grant_id=$1 ORDER BY id", grant.grant_id
                )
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
            )
            replay.save(folder / f"{domain}-audit.json", record)
            print("result", domain, focus.get("reason"), focus.get("check"), channel.failure, channel.delta, elapsed_ms, flush=True)
        [row] = rows
        if row["state"] != "settled" or focus["reason"] != "verified":
            raise RuntimeError("Stopped at first unreconciled or rejected selection")
        assert record["ledger_unchanged"] and focus["mode"] == "model" and channel.sent == passed + 1
        assert row["charged_nano"] == channel.delta and row["parent_hash"] == bound.fingerprint
        assert row["selected"] == focus["check"] and row["result_hash"] == digest(bound.project(row["selected"])) == digest(focus["text"])
        charges += channel.delta
        passed += 1
    assert passed == channel.sent == 3 and charges <= LIMIT
    replay.save(folder / "verified.json", {"verified": passed, "charged_nano": charges, "unresolved": 0, "ledger_unchanged": True})
    print("confirmed", passed, "total nano-CNY", charges)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument(
        "--approved-three-reads-cny-010", action="store_true", help="Requires separate authorization for these three reads."
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions must be enabled")
    live = args.approved_three_reads_cny_010
    seed = replay.private(args.seed)
    report = args.report.resolve()
    if report.parent != replay.ROOT / "reports" or not re.fullmatch("assistant-s44-[0-9]{8}", report.name):
        parser.error("Use the original offline report")
    offline = report / "candidate/selection.json"
    manifest = json.loads((report / "comparison.json").read_bytes())
    assert not manifest["differences"] and manifest["candidate_sha"] == replay.digest(offline)
    reference = json.loads(offline.read_bytes())
    assert reference["ledger_unchanged"] and not reference["paid_calls"] and len(reference["controls"]) >= 20
    if live and (report / "live").exists():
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
            await verify(ctn, client, store, seed, report, reference, live)

        asyncio.run(harness.in_clone(env["S2_DUTY_DSN"], seed, db, run, batch=BATCH))
    replay.verify_seed(seed, manifest["seed_sha256"], image, harness.REFERENCE)


if __name__ == "__main__":
    main()
