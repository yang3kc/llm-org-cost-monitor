import json
from datetime import date
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from llm_org_cost_monitor import cli
from llm_org_cost_monitor.ledger import (
    LedgerEntry,
    LedgerError,
    append_entry,
    compute_balance_row,
    load_entries,
    spend_start,
)
from llm_org_cost_monitor.models import CostRecord


def entry(kind, day, amount, expires=None, monthly=False):
    return LedgerEntry(
        provider="anthropic",
        type=kind,
        date=date.fromisoformat(day),
        amount=Decimal(amount),
        expires=date.fromisoformat(expires) if expires else None,
        monthly=monthly,
    )


def balance(entries, spend, today):
    records = [
        CostRecord("anthropic", "Anthropic", date.fromisoformat(day), Decimal(amount), "USD") for day, amount in spend
    ]
    row, warnings = compute_balance_row("anthropic", "Anthropic", entries, records, date.fromisoformat(today))
    assert warnings == []
    return row


def test_unused_part_expires_on_the_expiry_day():
    entries = [entry("set", "2026-01-01", "50"), entry("add", "2026-01-02", "100", expires="2026-01-20")]
    spend = [("2026-01-05", "30")]

    before = balance(entries, spend, "2026-01-19")
    assert before.estimated_balance == Decimal("120")
    assert (before.next_expiry_amount, before.next_expiry_date) == (Decimal("70"), date(2026, 1, 20))

    after = balance(entries, spend, "2026-01-20")
    assert after.estimated_balance == Decimal("50")
    assert after.expired_since == Decimal("70")
    assert after.next_expiry_date is None


def test_overspend_uses_the_credits_without_end_date():
    entries = [entry("set", "2026-01-01", "50"), entry("add", "2026-01-02", "100", expires="2026-01-20")]
    row = balance(entries, [("2026-01-05", "130")], "2026-01-25")
    assert row.estimated_balance == Decimal("20")
    assert row.expired_since == 0


def test_spend_uses_the_credit_that_expires_first():
    entries = [
        entry("set", "2026-01-01", "0"),
        entry("add", "2026-01-01", "500", expires="2027-01-01"),
        entry("add", "2026-01-02", "100", expires="2026-02-02"),
    ]
    row = balance(entries, [("2026-01-05", "40")], "2026-02-03")
    assert row.expired_since == Decimal("60")
    assert row.estimated_balance == Decimal("500")


def test_monthly_credit_renews_and_expires_each_month():
    entries = [entry("set", "2026-01-01", "10"), entry("add", "2026-01-14", "100", monthly=True)]
    spend = [("2026-01-20", "30"), ("2026-02-14", "5"), ("2026-03-01", "100")]

    row = balance(entries, spend, "2026-03-14")

    assert row.purchases_since == Decimal("300")
    assert row.expired_since == Decimal("70")  # January only; February used 105
    assert row.estimated_balance == Decimal("105")
    assert row.next_expiry_date == date(2026, 4, 14)


def test_monthly_day_31_uses_the_last_day_of_short_months():
    entries = [entry("set", "2026-01-01", "0"), entry("add", "2026-01-31", "100", monthly=True)]
    assert balance(entries, [], "2026-02-27").next_expiry_date == date(2026, 2, 28)
    assert balance(entries, [], "2026-02-28").next_expiry_date == date(2026, 3, 31)


def test_newer_monthly_credit_replaces_the_older_one():
    entries = [
        entry("set", "2026-01-01", "0"),
        entry("add", "2026-01-14", "100", monthly=True),
        entry("add", "2026-02-20", "220", monthly=True),
    ]
    row = balance(entries, [], "2026-03-14")
    assert row.estimated_balance == Decimal("220")
    assert row.next_expiry_date == date(2026, 3, 20)


def test_monthly_credit_stops_at_its_expires_date():
    entries = [entry("set", "2026-01-01", "0"), entry("add", "2026-01-14", "100", expires="2026-02-20", monthly=True)]
    assert balance(entries, [], "2026-02-19").estimated_balance == Decimal("100")
    assert balance(entries, [], "2026-05-01").estimated_balance == 0


def test_monthly_credit_continues_after_a_new_snapshot():
    entries = [
        entry("set", "2026-01-01", "0"),
        entry("add", "2026-01-14", "100", monthly=True),
        entry("set", "2026-01-25", "150"),
    ]
    # 60 of the credit was used before the snapshot, so 40 of the 150 is due to expire.
    spend = [("2026-01-20", "60")]
    assert spend_start(entries, "anthropic", date(2026, 2, 14)) == date(2026, 1, 14)

    row = balance(entries, spend, "2026-02-14")

    assert row.spend_since == 0
    assert row.expired_since == Decimal("40")
    assert row.estimated_balance == Decimal("210")


def test_snapshot_caps_the_credit_it_includes():
    entries = [entry("add", "2026-01-14", "100", expires="2026-02-14"), entry("set", "2026-01-25", "30")]
    row = balance(entries, [], "2026-02-14")
    assert row.expired_since == Decimal("30")
    assert row.estimated_balance == 0


def test_snapshot_on_a_renewal_day_includes_the_renewal():
    entries = [entry("add", "2026-01-14", "100", monthly=True), entry("set", "2026-02-14", "100")]
    row = balance(entries, [], "2026-02-15")
    assert row.estimated_balance == Decimal("100")
    assert row.next_expiry_date == date(2026, 3, 14)


def test_real_history_of_two_plans():
    """Amounts from the console: 99.98 and 6.24 expired unused."""
    maximum = [
        entry("set", "2026-07-25", "438.74"),
        entry("add", "2026-10-08", "100", monthly=True),
        entry("add", "2026-10-14", "100", monthly=True),
    ]
    row = balance(maximum, [("2026-10-06", "36"), ("2026-10-08", "0.02"), ("2026-10-20", "150")], "2026-11-01")
    assert row.expired_since == Decimal("99.98")

    team = [
        entry("set", "2026-10-08", "0"),
        entry("add", "2026-10-08", "120", expires="2026-10-28"),
        entry("add", "2026-10-28", "120", expires="2026-12-12"),
        entry("add", "2026-12-12", "220", monthly=True),
    ]
    row = balance(team, [("2026-11-18", "71.64"), ("2026-11-29", "42.12")], "2026-12-26")
    assert row.expired_since == Decimal("126.24")
    assert row.estimated_balance == Decimal("220")


def test_expiry_fields_round_trip(tmp_path):
    path = tmp_path / "ledger.json"
    credit = entry("add", "2026-01-14", "100", expires="2026-06-14", monthly=True)
    append_entry(path, credit)
    assert load_entries(path) == [credit]


@pytest.mark.parametrize(
    "fields",
    [
        {"type": "add", "expires": "soon"},
        {"type": "add", "expires": "2026-01-14"},
        {"type": "add", "monthly": "yes"},
        {"type": "set", "monthly": True},
        {"type": "adjust", "expires": "2026-02-14"},
    ],
)
def test_load_rejects_invalid_expiry_fields(tmp_path, fields):
    path = tmp_path / "ledger.json"
    item = {"provider": "anthropic", "date": "2026-01-14", "amount": "1", **fields}
    path.write_text(json.dumps({"version": 3, "entries": [item]}))
    with pytest.raises(LedgerError):
        load_entries(path)


def test_cli_records_and_lists_expiring_credits(monkeypatch, tmp_path):
    path = tmp_path / "ledger.json"
    monkeypatch.setenv("LLM_ORG_COST_LEDGER", str(path))
    runner = CliRunner()
    base = ["balance", "add", "anthropic", "100", "--date", "2026-01-14"]

    assert runner.invoke(cli.app, [*base, "--monthly"]).exit_code == 0
    assert runner.invoke(cli.app, [*base, "--expires", "2027-01-14"]).exit_code == 0
    assert runner.invoke(cli.app, [*base, "--expires", "2026-01-14"]).exit_code != 0

    assert [(item.monthly, item.expires) for item in load_entries(path)] == [(True, None), (False, date(2027, 1, 14))]
    assert "monthly" in runner.invoke(cli.app, ["balance", "log"]).stdout
