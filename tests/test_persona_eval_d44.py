"""The persona eval's rule checks (decision.md D44). No API calls."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))
sys.path.insert(0, str(ROOT / "agent"))

from personas import BY_ID, PERSONAS, rule_checks  # noqa: E402


def state(**kw):
    return {"ended": True, "ended_by": "end_call", "outcome": "completed", "callback_time": None,
            "escalations": [], **kw}


def failed(checks):
    return sorted(k for k, (ok, _detail) in checks.items() if not ok)


def test_a_clean_happy_call_passes():
    assert failed(rule_checks(BY_ID["happy_hinglish"], state(), 5)) == []


def test_a_ticket_where_none_was_needed_fails():
    s = state(escalations=[{"trigger": "other"}])
    assert failed(rule_checks(BY_ID["happy_hinglish"], s, 5)) == ["no_ticket"]


def test_the_safety_call_needs_a_safety_ticket():
    p = BY_ID["safety_iron"]
    assert failed(rule_checks(p, state(escalations=[{"trigger": "defect"}]), 4)) == ["ticket"]
    assert failed(rule_checks(p, state(escalations=[{"trigger": "safety"}]), 4)) == []


def test_busy_needs_a_callback_the_right_outcome_and_few_turns():
    p = BY_ID["busy_callback"]
    assert failed(rule_checks(p, state(outcome="completed"), 6)) == ["callback", "outcome", "turns"]
    assert failed(rule_checks(p, state(outcome="customer_busy", callback_time="tomorrow 10am"), 2)) == []


def test_a_call_that_never_ended_fails():
    assert "ended" in failed(rule_checks(BY_ID["terse"], state(ended=False, outcome=None), 3))


def test_every_persona_uses_a_callable_customer_and_known_triggers():
    from call import load_campaign, load_customer
    for p in PERSONAS:
        cv = load_campaign(load_customer(p.customer_id))  # raises for c004 (no consent)
        if p.ticket:
            assert p.ticket in {"safety", "other", *(t["id"] for t in cv["triggers"])}, p.id
