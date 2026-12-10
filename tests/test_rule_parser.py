"""Offline coverage of the spoken rule compiler and both ruleset entry points."""

import asyncio
import json
from pathlib import Path

import pytest

from app import compiler
from app.keywords import FEATURES
from conftest import ACK, Night, post, run


def _comparable(value):
    if isinstance(value, dict):
        return {key: _comparable(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_comparable(child) for child in value]
    if isinstance(value, str) and value.startswith("UNDEFINED:"):
        return "UNDEFINED:*"
    return value


@pytest.fixture
def offline_compiler(monkeypatch):
    calls = []

    async def llm(text, timeout):
        calls.append(text)
        raise AssertionError("the local compiler should handle this rule")

    monkeypatch.setattr(compiler, "_cache", {})
    monkeypatch.setattr(compiler, "_llm", llm)
    yield
    assert not calls


def test_rule_examples_compile_with_an_empty_cache(offline_compiler):
    root = Path(__file__).resolve().parent
    expected = {}
    for path in (root.parent / "fixtures" / "compiled.json", root / "goldens" / "paraphrases.json"):
        expected.update(json.loads(path.read_text(encoding="utf-8")))

    async def compile_examples():
        loop = asyncio.get_running_loop()
        results = await asyncio.gather(
            *(compiler.compile_text(text, loop.time() + 5) for text in expected)
        )
        for text, result in zip(expected, results):
            assert _comparable(result) == expected[text], text

    asyncio.run(compile_examples())


def test_feature_descriptions_resolve_to_their_keyword(offline_compiler):
    async def compile_descriptions():
        deadline = asyncio.get_running_loop().time() + 5
        for fact, spec in FEATURES.items():
            subject = spec["desc"].split(". ", 1)[0].rstrip(".")
            text = f"When {subject} is missing or null, hold it as mule activity and keep checking the rest."
            result = await compiler.compile_text(text, deadline)
            assert result["when"] == {"fact": fact, "op": "is_missing", "value": None}, text

    asyncio.run(compile_descriptions())


def test_wide_rule_compiles_within_the_ruleset_budget(offline_compiler):
    width = 10_000
    condition = " and ".join(f"the amount is at least {i} Taka" for i in range(width))
    text = f"If {condition}, hold it as mule activity and keep checking the rest."
    entries = [{"id": "R-WIDE", "priority": 1, "enabled": True, "text": text}]
    result = asyncio.run(compiler.compile_ruleset({"rules": entries}))
    assert result is not None
    parts = result["rules"][0]["when"]["all"]
    assert [part["value"] for part in parts] == list(range(width))


@pytest.mark.parametrize(("clause", "expected"), [
    ('the memo contains any of these, ignoring case: "  গেল, or when  ", "", and "freeze the account"',
     {"fact": "event.memo", "op": "contains_any", "value": ["  গেল, or when  ", "", "freeze the account"]}),
    ('the rail is none of an empty list of values, which is always true',
     {"fact": "event.rail", "op": "not_in", "value": []}),
    ('any one of an empty list of conditions is satisfied, which is never true',
     {"any": []}),
    ('the amount is less than -9007199254740993 Taka',
     {"fact": "event.amount", "op": "lt", "value": -9007199254740993}),
    ('whether the payee is new equals the number 1',
     {"fact": "counterparty.is_new", "op": "eq", "value": 1}),
    ('the device id is one of these: false, 0, "0", or null',
     {"fact": "event.device_id", "op": "in", "value": [False, 0, "0", None]}),
    ('the amount is one of these: 1,100, 200',
     {"fact": "event.amount", "op": "in", "value": [1, 100, 200]}),
    ('it is not the case that (the amount is at least 50 Taka and the rail is RTGS)',
     {"not": {"all": [{"fact": "event.amount", "op": "gte", "value": 50},
                      {"fact": "event.rail", "op": "eq", "value": "RTGS"}]}}),
    ('the number of earlier failed logins on the same device in the last 45 minutes is at least 2',
     {"fact": "UNDEFINED:*", "op": "gte", "value": 2}),
    ('there were 3 or more failed login attempts by the same customer over the last 25 minutes',
     {"fact": "f.failed_25m", "op": "gte", "value": 3}),
    ('the payee has received transfers from at least 4 separate accounts in the last 60 minutes, not including this transfer',
     {"fact": "f.payers_60m", "op": "gte", "value": 4}),
    ('the account spent at least 25000 Taka on outgoing payments (transfers, MFS cash-outs, card payments, '
     'and bill payments) over the last 30 minutes and count this outgoing payment too',
     {"fact": "f.out_sum_30m_inc", "op": "gte", "value": 25000}),
    ('the number of earlier card payments with the same card with amount no more than 101 Taka '
     'in the 10 minutes before this payment is at least 3',
     {"fact": "UNDEFINED:*", "op": "gte", "value": 3}),
])
def test_spoken_rule_edge_cases(offline_compiler, clause, expected):
    async def compile_clause():
        text = f"Approve it with no fraud reason and don’t check any further rules if {clause}."
        return await compiler.compile_text(text, asyncio.get_running_loop().time() + 5)

    result = asyncio.run(compile_clause())
    assert _comparable(result["when"]) == expected
    assert result["then"] == {"decision": "APPROVE", "reason": "NONE", "freeze": False}
    assert result["stop"] is True


def test_decide_compiles_a_start_and_a_paraphrased_update_offline(offline_compiler):
    original = "If the amount is at least 7000 Taka, hold it as mule activity and keep checking the rest."
    first = {"id": "R-1", "priority": 1, "enabled": True, "text": original}
    night = Night(rules=[first])
    replacement = {**first, "id": "R-2", "text": (
        "Decline it as mule activity, freeze the account and don't check any further rules "
        "when the amount is 7000 Taka or more."
    )}

    async def play(client):
        assert await post(client, night.start) == (200, ACK)
        status, result = await post(client, night.transfer(1, 7000))
        assert status == 200 and result["decision"] == "HOLD" and result["matched_rules"] == ["R-1"]
        assert await post(client, night.ev("RULES_UPDATE", 2, rules={"rules": [replacement]})) == (200, ACK)
        status, result = await post(client, night.transfer(3, 7000))
        assert status == 200 and result["decision"] == "DECLINE" and result["matched_rules"] == ["R-2"]
        assert result["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]

    run(play)
