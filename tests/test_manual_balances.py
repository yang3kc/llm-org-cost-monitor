import json

import pytest
from typer.testing import CliRunner

from llm_org_cost_monitor import cli

runner = CliRunner()


@pytest.fixture(autouse=True)
def ledger(monkeypatch, tmp_path):
    monkeypatch.setattr("llm_org_cost_monitor.config.load_dotenv", lambda: None)
    monkeypatch.setenv("LLM_ORG_COST_LEDGER", str(tmp_path / "ledger.json"))


def run(*args):
    result = runner.invoke(cli.app, ["balance", *args], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    return result


def balances():
    return [
        (row["label"], float(row["estimated_balance"]), row["as_of"])
        for row in json.loads(run("show", "--format", "json").stdout)["balances"]
    ]


def test_balance_is_dated_by_the_statement():
    run("set", "gemini", "66.02", "--date", "2026-10-31")
    run("set", "gemini", "86.01", "--date", "2026-11-30")
    assert balances() == [("Gemini", 86.01, "2026-11-30")]
    [row] = json.loads(run("show", "--format", "json").stdout)["balances"]
    assert row["spend_since"] is None  # unknown, not $0


def test_top_up_after_the_statement():
    run("set", "gemini", "86.01", "--date", "2026-11-30")
    run("add", "gemini", "100", "--date", "2026-12-05")
    assert balances() == [("Gemini", 186.01, "2026-12-05")]


def test_late_entry_for_an_old_top_up_is_ignored():
    run("set", "gemini", "86.01", "--date", "2026-11-30")
    run("add", "gemini", "100", "--date", "2026-11-10")
    assert balances() == [("Gemini", 86.01, "2026-11-30")]


def test_named_account_and_first_account_together():
    run("set", "gemini", "10", "--date", "2026-11-30")
    run("set", "gemini", "20", "--date", "2026-11-30", "--account", "edu")
    assert balances() == [("Gemini", 10.0, "2026-11-30"), ("Gemini Edu", 20.0, "2026-11-30")]


def test_log_table_and_provider_filter():
    run("set", "gemini", "86.01", "--date", "2026-11-30")
    assert "86.01" in run("log", "--provider", "gemini").stdout
    assert "$86.01" in run("show", "--provider", "gemini").stdout
    result = runner.invoke(cli.app, ["balance", "show", "--provider", "openai"])
    assert "86.01" not in result.output


def test_summary_and_doctor_do_not_include_gemini(monkeypatch):
    for key in ("OPENAI_ADMIN_KEY", "ANTHROPIC_ADMIN_KEY"):
        monkeypatch.delenv(key, raising=False)
    run("set", "gemini", "86.01", "--date", "2026-11-30")
    assert "gemini" not in runner.invoke(cli.app, ["doctor"]).output.lower()
    assert runner.invoke(cli.app, ["summary", "--provider", "gemini"]).exit_code == 2


def test_invoices_and_spending_without_a_known_balance():
    run("set", "perplexity", "0", "--date", "2026-01-01")
    run("add", "perplexity", "50", "--date", "2026-05-06")
    run("add", "perplexity", "150", "--date", "2026-07-06")
    run("adjust", "--date", "2026-12-26", "--", "perplexity", "-147.26")
    run("set", "gemini", "86.01", "--date", "2026-11-30")
    assert balances() == [("Gemini", 86.01, "2026-11-30"), ("Perplexity", 52.74, "2026-12-26")]
