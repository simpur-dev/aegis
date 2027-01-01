"""Prioritise one unresolved evidence question. The model can only choose a local projection."""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from aegis.integrations.dataset_catalog import digest
from aegis.services.access import Access, current_access
from aegis.services.llm.decision_accounts import accrue, check_window
from aegis.services.llm.decision_budget import MAX_CHARGE, DecisionBudget, Denied, Domain
from aegis.services.llm.decision_channel import Check, Facts, Menu
from aegis.services.llm.llm_gateway import LlmGateway

_PRIORITY = re.compile(r"[，,。？?\s]*(?:请)?(?:优先核对关键证据|先查哪项依据|哪项证据最值得先查)[。？?\s]*$")


def split_priority(body: str) -> tuple[str, bool]:
    text, count = _PRIORITY.subn("", body)
    return text, bool(count)


@dataclass(frozen=True)
class Evidence:
    domain: Domain
    options: tuple[Check, ...]
    flags: Facts
    parent: dict

    @property
    def fingerprint(self) -> str:
        return digest({"domain": self.domain, "result": self.parent})

    @classmethod
    def bind(cls, results: list[dict], state: str) -> Evidence | None:
        if state not in {"verified", "partial"} or not results:
            return None
        # Project a bounded set of flags. Never serialize context, user text or business identifiers.
        first = results[0]
        options: list[Check] = []
        if first["action"] == "research.query" and (diff := first.get("comparison")) and diff["state"] == "verified":
            if len(diff["changes"]) != diff["change_count"] or len(diff["metrics"]) != diff["metric_count"]:
                return None
            citation = any("citation" in c["fields"] and c.get("citations") for c in diff["changes"])
            inputs = any(c["fields"] != ["citation"] for c in diff["changes"]) or diff["runs"][0]["version"] != diff["runs"][1]["version"]
            stages = any(row["changed"] for row in diff["stages"])
            if citation:
                options.append("citations")
            if inputs:
                options.append("inputs")
            if stages:
                options.append("stages")
            return cls("research", tuple(options), Facts(citation_diff=citation, input_diff=inputs, result_diff=stages), diff)
        if first["action"] == "warning.explain" and first.get("scope") == "drill" and first.get("duty_check", {}).get("state") == "ready":
            check = first["duty_check"]
            [link] = first["lineage"]["links"]
            if not link.get("drill_source") or link["warning_id"] != first["warning_id"]:
                return None
            if check["open"]:
                options.append("tasks")
            if all(s["recorded"] and s["ok"] for s in link["stages"]):
                options.append("stages")
            options.append("batch")
            return cls("duty", tuple(options), Facts(has_open_tasks=bool(check["open"])), {"link": link, "check": check})
        if first["action"] == "station.list" and (rain := first.get("rain")) and rain["state"] in {"missing", "gap", "ok"}:
            gap = rain["state"] != "ok"
            return cls("rain", ("quality", "batch") if gap else ("batch", "quality"), Facts(has_gap=gap, zero=rain["value"] == 0), rain)
        return None

    def project(self, check: Check) -> str:
        """Actually perform the chosen inspection. No provider-authored conclusions."""
        if check not in self.options:
            raise Denied("invalid_choice")
        p = self.parent
        if self.domain == "research":
            if check == "citations":
                change = next(c for c in p["changes"] if "citation" in c["fields"] and c.get("citations"))
                pages = [group[0]["page"] for group in change["citations"]]
                return f"先核对引用原文。两次研究分别取自第 {pages[0]}、{pages[1]} 页。"
            if check == "inputs":
                a, b = p["runs"]
                return f"先比对历史输入。两次登记版本为 {a['version'][:10]} 和 {b['version'][:10]}，请核实原文件与处理步骤。"
            changed = [s["agent"] for s in p["stages"] if s["changed"]]
            return f"先检查阶段产物。{len(changed)} 个环节的摘要不同，不能据此断定风险变化。"
        if self.domain == "duty":
            if check == "tasks":
                tasks = p["check"]["tasks"]
                return f"先核查未结任务。已定位 {len(tasks)} 项，首项编号为 {tasks[0]['task_unit_id']}。"
            if check == "batch":
                src = p["link"]["drill_source"]
                return f"先核对演练原件。查看 CSV 第 {src['csv_record']} 条及清洗批次 {src['batch_id'][:8]}。"
            linked = sum(1 for stage in p["link"]["stages"] if "linked" in stage["outcomes"])
            return f"先核查五段回执。{linked} 个阶段包含仅关联记录，不能把关联当作明确引用。"
        if check == "quality":
            return f"先看质量标记。有效 {p['valid']} 条，缺测 {p['missing']} 条，无记录 {p['absent']} 个时段。"
        return f"先核对原始批次 {p['batch_id'][:8]}，按 {p['aggregation']} 口径检查 {len(p['samples'])} 条原始样本。"


@dataclass(frozen=True)
class Focus:
    check: Check
    text: str
    reason: str

    def public(self) -> dict:
        return {"check": self.check, "mode": "model" if self.reason == "verified" else "fixed", "reason": self.reason, "text": self.text}


class Selector:
    """Bound once to the server configuration. No application endpoint can mint grants."""

    def __init__(self, profile: str, budget: DecisionBudget, gateway: LlmGateway):
        self.profile = profile
        self.budget = budget
        self.gateway = gateway

    async def choose(
        self, evidence: Evidence, actor: Access, identity: str, question: str, key: str | None, *, timeout: float = 6
    ) -> Focus:
        baseline = evidence.options[0]
        if len(evidence.options) == 1:
            return Focus(baseline, evidence.project(baseline), "single")
        scope = digest(actor.scope_id)
        question_hash = digest(question)
        turn = digest([scope, key])
        parent = evidence.fingerprint
        grant_id = "none"
        call_id: UUID | None = None
        failure = "unavailable"

        async def authorize() -> None:
            action = {"duty": "warning.explain", "research": "research.query", "rain": "station.list"}[evidence.domain]
            if (
                identity != "key"
                or not self.profile
                or current_access() is not actor
                or not actor.allows(action)
                or digest(actor.scope_id) != scope
                or not await actor.valid()
            ):
                raise Denied("identity_changed")
            if evidence.fingerprint != parent:
                raise Denied("stale_parent")

        async def abort() -> None:
            with suppress(Exception):
                if call_id:
                    await self.budget.interrupt(call_id, failure)
                await self.budget.audit(grant_id, turn, failure, call_id)

        try:
            async with asyncio.timeout(timeout):
                await authorize()
                # A retry without a stable turn cannot be distinguished from a new paid read.
                if not key or not key.strip():
                    raise Denied("missing_turn_key")
                grant = await self.budget.lookup(self.profile, question_hash, scope, evidence.domain)
                grant_id = grant.grant_id
                if grant.source_hash != parent:
                    raise Denied("stale_parent")
                channel = self.gateway.decision_channel()
                if channel.credential_hash != grant.credential_hash:
                    raise Denied("credential_changed")
                menu = Menu.build(evidence.domain, evidence.flags, evidence.options)
                call_id = await self.budget.reserve(grant, turn, parent, digest(menu.payload()))
                await authorize()
                await self.budget.check(grant)
                sample = None
                if grant.statement_period:
                    check_window(grant.statement_period, datetime.now(UTC))
                    sample = await channel.balance_sample()
                    # Reserve a rounding margin as well as the maximum cost.
                    before = sample.nano - sample.unit
                else:
                    before = await channel.balance()
                if before < MAX_CHARGE:
                    raise Denied("balance_insufficient")
                await authorize()
                await self.budget.sent(grant, call_id)
                started = time.monotonic()
                response = await channel.choose(menu)
                # Settlement happens even if the user is revoked mid-call. Only the provider
                # balance is read; no more business fields are transmitted.
                valid = False
                try:
                    await self.budget.attach(call_id, response.provider_id, response.usage)
                    if sample:
                        delta, unit = sample.delta(await channel.balance_sample())
                        await accrue(self.budget, grant, call_id, response.provider_id, response.usage, delta, unit)
                    else:
                        after = await channel.balance()
                        await self.budget.settle(call_id, response.provider_id, response.usage, before - after)
                    selected = menu.resolve(response.content)
                    valid = True
                finally:
                    self.gateway.record_decision(response, started, str(call_id), valid)
                await authorize()
                text = evidence.project(selected)
                await self.budget.finish(grant, call_id, selected, digest(text))
                return Focus(selected, text, "verified")
        except Denied as exc:
            failure = str(exc)
        except TimeoutError:
            failure = "timeout"
        except asyncio.CancelledError:
            failure = "cancelled"
            await asyncio.shield(abort())
            raise
        except Exception:
            # Network/library exceptions may contain headers or response bodies.
            failure = "provider_or_store_failure"
        await abort()
        if failure in {"identity_changed", "stale_parent", "grant_changed"} or evidence.fingerprint != parent:
            raise Denied("scope_or_evidence_changed")
        return Focus(baseline, evidence.project(baseline), failure)
