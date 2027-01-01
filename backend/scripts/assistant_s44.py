"""S4.4. Real pinned business records, PostgreSQL and browser. Provider explicitly simulated."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import assistant_s42 as harness
from scripts.assistant_s41_checks import ledger

SUFFIX = "，优先核对关键证据"
RAIN = "降水查证 八宿县 2022-09-01 日累计"
RESEARCH = "科研查证 波密县最近两次泥石流历史研究"


class Fixture:
    """Intercept only the network boundary. Never fabricate a scientific value."""

    def __init__(self):
        self.calls = 0
        self.balance = 1000000000
        self.mode = "ok"
        self.wires = []
        self.hook = None

    async def __call__(self, request):
        assert request.url.host == "api.deepseek.com" and request.url.scheme == "https"
        if request.url.path == "/user/balance":
            amount = Decimal(self.balance) / 1000000000
            places = 2 if self.mode == "coarse" else 9
            return httpx.Response(
                200, json={"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": f"{amount:.{places}f}"}]}
            )
        assert request.url.path == "/chat/completions"
        data = json.loads(request.content)
        assert data["model"] == "deepseek-flash" and data["stream"] is False
        brief = json.loads(data["messages"][1]["content"])
        assert set(brief) == {"domain", "flags", "options"} and all(type(v) is bool for v in brief["flags"].values())
        assert all(set(p) == {"alias", "check"} for p in brief["options"])
        # Ignore random hex aliases when looking for numeric identifiers and years.
        sanitized = request.content.decode()
        for option in brief["options"]:
            sanitized = sanitized.replace(option["alias"], "<alias>")
        assert not any(
            s in sanitized
            for s in ["波密", "八宿", "NASA", "wrn_", "stu_", "run_", "trc_", "evt_", "nasa-glc", "PR-", "540321", "2022", "csv", "sqlite"]
        )
        self.wires.append(brief["domain"])
        self.calls += 1
        if self.mode == "timeout":
            raise TimeoutError
        if self.hook:
            await self.hook()
        alias = brief["options"][-1]["alias"] if self.mode != "forged" else "cffffffffffff"
        self.balance -= 280000
        result = {
            "model": data["model"],
            "id": str(uuid4()),
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "prompt_cache_hit_tokens": 0,
                "prompt_cache_miss_tokens": 100,
                "total_tokens": 110,
            },
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"choice": alias})}}],
        }
        if self.mode == "no_usage":
            del result["usage"]
        if self.mode == "mismatch":
            self.balance -= 1
        return httpx.Response(200, json=result)


async def evaluate_selection(ctn, client, store, out, folder, dist):
    from aegis.api.access import select
    from aegis.integrations.dataset_catalog import digest
    from aegis.persistence.postgres import apply_migrations
    from aegis.services.assistant.selector import Evidence
    from aegis.services.llm.decision_budget import MAX_CHARGE, MODEL, ORIGIN, TARIFF, Denied, Grant, Usage
    from aegis.services.llm.decision_channel import DecisionChannel

    db = ctn.bundle.durability
    async with db.acquire() as conn:
        assert (await conn.fetchval("SELECT current_database()")).replace("_", "-") == out.name
        assert await conn.fetchval("SELECT EXISTS(SELECT FROM schema_migrations WHERE name='022_assistant_decisions.sql')")
        assert not await conn.fetchval("SELECT COUNT(*) FROM assistant_choice_grants")
        assert not await apply_migrations(conn)
    initial = await ledger(ctn, store)
    selector = ctn.assistant._selector
    assert selector and not ctn.assistant.llm_available
    budget = selector.budget
    secret = "local-fixture"
    fixture = Fixture()
    port = DecisionChannel(secret, ORIGIN, transport=httpx.MockTransport(fixture))
    profile = (await client.get("/api/v1/access/me")).raise_for_status().json()
    duty_id = json.loads((folder / "exercise-5039.json").read_bytes())["answer"]["warning_id"]
    questions = {"duty": "值班查证 " + duty_id, "rain": RAIN, "research": RESEARCH}
    grants = {}
    results = {}

    async def ask(text, project=None, key=None):
        frames = await harness.chat(client, project, text, idempotency_key=key or uuid4().hex)
        assert all(f["type"] not in ("proposal", "error") for f in frames)
        [answer] = [f for f in frames if f["type"] == "answer"]
        return [f for f in frames if f["type"] == "result"], answer

    def grant_for(name, domain, scope, question, source, **kwargs):
        expiry = datetime.now(UTC) + timedelta(hours=1)
        fields = {
            "grant_id": name,
            "phase": "acceptance",
            "wallet": "offline",
            "credential_hash": digest(secret),
            "batch": "offline44",
            "arm": "C",
            "question": name,
            "question_hash": digest(question),
            "domain": domain,
            "scope_hash": scope,
            "source_hash": source,
            "target": ORIGIN,
            "model": MODEL,
            "tariff": TARIFF,
            "permission": "approved_derived_flags_only",
            "fields": "domain,flags,options",
            "expires_at": expiry,
            "tariff_until": expiry,
            "question_nano": 100000000,
            "arm_nano": 100000000,
            "batch_nano": 100000000,
            "phase_nano": 100000000,
            "wallet_nano": 100000000,
            "max_calls": 20,
        }
        return Grant.model_validate({**fields, **kwargs})

    with patch.object(selector.gateway, "decision_channel", return_value=port):
        for domain, text in questions.items():
            project = "paper" if domain == "research" else None
            actor = select(profile, project)
            assert actor
            raw, answer = await ask(text, project)
            assert "focus" not in answer
            bound = Evidence.bind(raw, answer["verification"]["state"])
            assert bound and len(bound.options) >= 2, (domain, answer.get("verification"))
            q = text + SUFFIX
            prior = fixture.calls
            _, denied = await ask(q, project)
            assert denied["focus"]["reason"] == "no_grant" and fixture.calls == prior, (domain, denied)
            grant = grant_for(domain, domain, digest(actor.scope_id), q, bound.fingerprint)
            await budget.provision(grant)
            grants[domain] = grant
            key = "check-44-" + domain
            _, choice = await ask(q, project, key)
            focus = choice["focus"]
            assert (
                focus["reason"] == "verified" and focus["check"] == bound.options[-1] and focus["text"] == bound.project(bound.options[-1])
            ), focus
            _, retry = await ask(q, project, key)
            assert retry["focus"]["reason"] == "duplicate_turn" and fixture.calls == prior + 1
            results[domain] = {"fixed": bound.options[0], "selected": focus["check"], "verified": True, "evidence": bound.fingerprint}
            print(domain, results[domain], flush=True)

        question = RAIN + SUFFIX
        before = fixture.calls
        no_key = await harness.chat(client, None, question)
        assert any(f.get("focus", {}).get("reason") == "missing_turn_key" for f in no_key) and fixture.calls == before
        _, denied = await ask(question, "alpha")
        assert denied["verification"]["state"] == "denied" and fixture.calls == before
        _, other = await ask(RAIN.replace("09-01", "09-02") + SUFFIX)
        assert other["focus"]["reason"] == "no_grant" and fixture.calls == before
        await ask("查询最近两条预警")
        await ask("查询最近两条预警，并查询最近 4 条处置链路")
        assert before == fixture.calls
        fixture.balance = MAX_CHARGE - 1
        _, answer = await ask(question)
        assert answer["focus"]["reason"] == "balance_insufficient" and fixture.calls == before
        fixture.balance = 1000000000
        fixture.mode = "coarse"
        _, answer = await ask(question)
        assert answer["focus"]["reason"] == "balance_precision" and fixture.calls == before
        async with db.acquire() as conn:
            assert (
                await conn.fetchval("SELECT count(*) FROM assistant_choice_calls WHERE reason='balance_precision' AND state='cancelled'")
                == 1
            )
        fixture.mode = "forged"
        _, answer = await ask(question)
        assert answer["focus"]["reason"] == "invalid_choice" and answer["focus"]["mode"] == "fixed"
        fixture.mode = "ok"

        async def revoke():
            async with db.acquire() as conn:
                await conn.execute("UPDATE assistant_choice_grants SET enabled=false WHERE grant_id='duty'")

        fixture.hook = revoke
        revoked = await harness.chat(client, None, questions["duty"] + SUFFIX, idempotency_key=uuid4().hex)
        assert any(f.get("code") == "E_ACCESS_CHANGED" for f in revoked) and not any(f.get("focus") for f in revoked)
        fixture.hook = None
        if dist:
            await harness.browser(ctn, client, out, dist, operations={"question": question}, selector=True)
        results["controls"] = [
            "unapproved",
            "project",
            "unapproved_question",
            "missing_turn_key",
            "duplicate",
            "ordinary_query",
            "low_balance",
            "coarse_balance",
            "forged",
            "revoked",
        ]
        fixture.mode = "timeout"
        before = fixture.calls
        _, answer = await ask(question)
        assert answer["focus"]["reason"] == "timeout" and fixture.calls == before + 1
        _, answer = await ask(question)
        assert answer["focus"]["reason"] == "wallet_open" and fixture.calls == before + 1
        async with db.acquire() as conn:
            pending = await conn.fetchval("SELECT call_id FROM assistant_choice_calls WHERE state='pending'")
            assert pending
        # An explicit fixture invoice. Never use this mechanism to guess a real charge.
        invoice = Usage(hit=0, miss=100, output=10)
        await budget.settle(pending, "fixture-" + str(pending), invoice, invoice.cost("peak"))
        for mode in ("no_usage", "mismatch"):
            fixture.mode = mode
            _, answer = await ask(question)
            assert answer["focus"]["mode"] == "fixed"
            async with db.acquire() as conn:
                pending = await conn.fetchval("SELECT call_id FROM assistant_choice_calls WHERE state='pending'")
                assert pending
                existing = await conn.fetchval("SELECT provider_id FROM assistant_choice_calls WHERE call_id=$1", pending)
            if mode == "mismatch":
                assert existing
                try:
                    await budget.settle(pending, "different-invoice", invoice, invoice.cost("peak"))
                except Denied as denied:
                    assert str(denied) == "settlement_conflict"
                else:
                    raise AssertionError("invoice substitution")
            await budget.settle(pending, existing or "fixture-" + str(pending), invoice, invoice.cost("peak"))
        results["controls"] += ["timeout", "pending_hold", "missing_usage", "balance_mismatch"]

    async def reserve(g, i):
        try:
            return await budget.reserve(g, digest(i), g.source_hash, digest("request"))
        except Denied as exc:
            return str(exc)

    g = grants["rain"]

    def limit_grant(name, **extra):
        extra.setdefault("credential_hash", digest(extra["wallet"]))
        return grant_for(name, g.domain, g.scope_hash, name, g.source_hash, **extra)

    moved = limit_grant("moved", wallet="other", credential_hash=g.credential_hash)
    await budget.provision(moved)
    assert await reserve(moved, 100) == "wallet_changed"
    results["controls"] += ["invoice_binding", "wallet_binding"]

    one = limit_grant("one", wallet="cap", wallet_nano=MAX_CHARGE)
    two = limit_grant("two", wallet="cap", wallet_nano=MAX_CHARGE, batch="other")
    for grant in [one, two]:
        await budget.provision(grant)
    race = await asyncio.gather(*(reserve(one if i % 2 else two, i) for i in range(16)))
    [win] = [x for x in race if not isinstance(x, str)]
    assert race.count("budget_exhausted") == 15
    await budget.interrupt(win, "unused")
    results["parallel"] = {"attempts": 16, "winners": 1, "other_batch_blocked": True}
    for cap in ("question_nano", "arm_nano", "batch_nano", "phase_nano", "wallet_nano"):
        under = limit_grant(cap, wallet=cap, **{cap: MAX_CHARGE - 1})
        await budget.provision(under)
        assert await reserve(under, 1) == "budget_exhausted"
        results["controls"].append(cap)
    async with db.acquire() as conn:
        assert not await conn.fetchval("SELECT count(*) FROM assistant_choice_calls WHERE state NOT IN ('settled','cancelled')")
        receipts = await conn.fetch(
            "SELECT domain,selected,result_hash,charged_nano,usage FROM assistant_choice_calls WHERE state='settled'"
        )
        assert len(receipts) == fixture.calls
        results["mock_receipts"] = [dict(r) for r in receipts]
    # Exercise the statement path separately. All billing inputs here are synthetic.
    from aegis.services.llm.decision_accounts import accrue, post_statement

    batch = limit_grant("batchtest", wallet="checkStatement", statement_period="off_peak", wallet_nano=2 * MAX_CHARGE)
    await budget.provision(batch)
    bill = b"request_id,model,currency,cache_hit,cache_miss,output,amount_cny\n"
    for index in range(2):
        current = await reserve(batch, 200 + index)
        assert not isinstance(current, str)
        await budget.sent(batch, current)
        provider = f"verify-{index}"
        await budget.attach(current, provider, invoice)
        await accrue(budget, batch, current, provider, invoice, 0, 10000000)
        bill += f"{provider},deepseek-flash,CNY,0,100,10,0.000140\n".encode()
        try:
            await budget.settle(current, provider, invoice, invoice.cost("off_peak"))
        except Denied as exc:
            assert str(exc) == "settlement_conflict"
        else:
            raise AssertionError("Accrual settled without statement")
        if index == 0:
            cross = batch.model_copy(update={"batch": "unrelated", "grant_id": "unrelated"})
            await budget.provision(cross)
            assert await reserve(cross, 301) == "wallet_open"
    assert await reserve(batch, 302) == "budget_exhausted"
    for invalid in (bill.replace(b"140", b"141"), bill.split(b"verify-1")[0], bill.replace(b"verify-1", b"verify-0")):
        try:
            await post_statement(budget, batch, invalid, invalid, "fixture")
        except Denied:
            pass
        else:
            raise AssertionError("Bad statement accepted")
    async with db.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM assistant_choice_calls WHERE state='pending' AND charged_nano IS NULL") == 2
    matched = await post_statement(budget, batch, bill, bill, "fixture")
    assert matched["confirmed_nano"] == 280000
    assert await reserve(batch, 303) == "batch_closed"
    try:
        await post_statement(budget, batch, bill, bill, "fixture")
    except Denied as exc:
        assert str(exc) == "duplicate_statement"
    else:
        raise AssertionError("Duplicate billing")
    results["controls"] += [
        "accrual",
        "same_batch_only",
        "pending_reserve",
        "no_bypass",
        "reject_wrong_cost",
        "reject_partial_bill",
        "reject_duplicate_line",
        "post_bill",
        "seal_batch",
        "reject_duplicate_bill",
    ]
    assert initial == await ledger(ctn, store)
    results.update(provider="httpx.MockTransport", paid_calls=0, ledger_unchanged=True)
    harness.replay.save(out / "selection.json", results)
    print("isolated controls and real business evidence verified", flush=True)


if __name__ == "__main__":
    harness.main(selector=True)
