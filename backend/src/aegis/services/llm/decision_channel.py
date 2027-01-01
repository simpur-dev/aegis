"""A closed wire format for evidence choice. No arbitrary text, tools, fallback or SDK retries."""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from aegis.integrations.dataset_catalog import digest
from aegis.services.llm.decision_accounts import CENT, Balance
from aegis.services.llm.decision_budget import MAX_OUTPUT, MODEL, ORIGIN, PRICES, Denied, Domain, Usage

Check = Literal["inputs", "citations", "stages", "tasks", "batch", "quality"]
_ALLOWED = {"research": {"inputs", "citations", "stages"}, "duty": {"tasks", "stages", "batch"}, "rain": {"quality", "batch"}}
_PROMPT = (
    'Select ONE available next read-only evidence check. Return only JSON {"choice":"<alias>"}. '
    "Prioritize primary evidence: quoted passages when citations differ, input receipts when files differ, "
    "open responsibilities in drills, data quality for a measurement gap. Never infer causes or issue actions."
)


class Facts(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    citation_diff: bool = False
    input_diff: bool = False
    result_diff: bool = False
    has_open_tasks: bool = False
    has_gap: bool = False
    zero: bool = False


@dataclass(frozen=True)
class Menu:
    domain: Domain
    flags: Facts
    options: tuple[Check, ...]
    aliases: tuple[str, ...]

    @classmethod
    def build(cls, domain: Domain, flags: Facts, options: tuple[Check, ...]) -> Menu:
        return cls(domain, flags, options, tuple("c" + secrets.token_hex(6) for _ in options))

    def payload(self) -> dict:
        if (
            self.domain not in _ALLOWED
            or len(self.options) < 2
            or len(set(self.options)) != len(self.options)
            or not set(self.options) <= _ALLOWED[self.domain]
            or len(self.options) != len(self.aliases)
            or len(set(self.aliases)) != len(self.options)
            or not all(re.fullmatch("c[a-f0-9]{12}", a) for a in self.aliases)
        ):
            raise Denied("invalid_menu")
        flags = Facts.model_validate(self.flags.model_dump()).model_dump()
        fields = {
            "domain": self.domain,
            "flags": flags,
            "options": [{"alias": a, "check": k} for a, k in zip(self.aliases, self.options, strict=True)],
        }
        body = {
            "model": MODEL,
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "max_tokens": MAX_OUTPUT,
            "stream": False,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": _PROMPT},
                {"role": "user", "content": json.dumps(fields, sort_keys=True, separators=(",", ":"))},
            ],
        }
        if len(json.dumps(body).encode()) > 2048:
            raise Denied("request_too_large")
        return body

    def resolve(self, content: object) -> Check:
        if not isinstance(content, str) or len(content) > 128:
            raise Denied("invalid_choice")
        # Require exactly one member, including at the lexical level (no duplicate JSON keys).
        match = re.fullmatch(r'\s*\{\s*"choice"\s*:\s*"(c[a-f0-9]{12})"\s*\}\s*', content, re.ASCII)
        if not match or match[1] not in self.aliases:
            raise Denied("invalid_choice")
        return self.options[self.aliases.index(match[1])]


@dataclass(frozen=True)
class Receipt:
    provider_id: str
    usage: Usage
    content: object

    @classmethod
    def parse(cls, answer: dict) -> Receipt:
        u = answer["usage"]
        usage = Usage(hit=u["prompt_cache_hit_tokens"], miss=u["prompt_cache_miss_tokens"], output=u["completion_tokens"])
        if (
            answer["model"] != MODEL
            or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", answer["id"])
            or type(u["prompt_tokens"]) is not int
            or u["prompt_tokens"] != usage.hit + usage.miss
            or type(u["total_tokens"]) is not int
            or u["total_tokens"] != u["prompt_tokens"] + usage.output
        ):
            raise Denied("receipt_invalid")
        usage.cost("peak")
        choices = answer.get("choices")
        content = None
        if isinstance(choices, list) and len(choices) == 1 and choices[0].get("finish_reason") == "stop":
            content = choices[0].get("message", {}).get("content")
        return cls(answer["id"], usage, content)


class DecisionChannel:
    """Fixed provider + HTTPS origin. Receives a bounded menu, never a conversation."""

    def __init__(self, key: str, origin: str, *, transport: httpx.AsyncBaseTransport | None = None):
        if not key or origin.rstrip("/") not in {ORIGIN, ORIGIN + "/v1"}:
            raise Denied("endpoint_not_authorized")
        self.credential_hash = digest(key)
        self._key = key
        self._transport = transport

    async def _request(self, menu: Menu | None = None) -> dict:
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=4, transport=self._transport, headers={"Authorization": "Bearer " + self._key}
        ) as client:
            response = (
                await client.post(ORIGIN + "/chat/completions", json=menu.payload()) if menu else await client.get(ORIGIN + "/user/balance")
            )
            if response.status_code != 200 or len(response.content) > 65536:
                raise Denied("provider_error")
            data = response.json()
            if not isinstance(data, dict):
                raise Denied("bad_envelope")
            return data

    async def balance_sample(self) -> Balance:
        result = await self._request()
        [entry] = [r for r in result["balance_infos"] if r["currency"] == "CNY"]
        raw = entry["total_balance"]
        if result.get("is_available") is not True or not isinstance(raw, str) or not re.fullmatch(r"\d{1,12}(?:\.\d{1,9})?", raw):
            raise Denied("balance_unknown")
        # An account balance rounded to cents cannot reconcile a sub-cent call.
        # Require the reported unit to represent each permitted token price exactly,
        # both before dispatch and after it. Never infer a zero charge from rounding.
        unit_nano = 10 ** (9 - len(raw.partition(".")[2]))
        if unit_nano > CENT:
            raise Denied("balance_precision")
        return Balance(int(Decimal(raw) * 1000000000), unit_nano)

    async def balance(self) -> int:
        sample = await self.balance_sample()
        if any(price % sample.unit for rates in PRICES.values() for price in rates):
            raise Denied("balance_precision")
        return sample.nano

    async def choose(self, menu: Menu) -> Receipt:
        return Receipt.parse(await self._request(menu))
