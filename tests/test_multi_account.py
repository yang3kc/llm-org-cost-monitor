"""CLI behavior with a second Anthropic organization."""

import json
from datetime import date
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from llm_org_cost_monitor import cli
from llm_org_cost_monitor.models import CostRecord
from llm_org_cost_monitor.providers import ProviderAPIError

runner = CliRunner()


@pytest.fixture
def spend(monkeypatch, tmp_path):
    """Map each key to the amount it reports; None means no records."""
    amounts = {"key-openai": "1.00", "key-main": "2.00", "key-edu": "3.00"}
    warnings = {}
    failing = set()

    class FakeClient:
        provider = "anthropic"

        def __init__(self, key, label):
            self.key, self.label = key, label

        def fetch_costs(self, date_range):
            if self.key in failing:
                raise ProviderAPIError(self.provider, 401, "invalid key")
            if amounts[self.key] is None:
                return [], warnings.get(self.key, [])
            record = CostRecord(
                provider=self.provider,
                account_label=self.label,
                date=date(2026, 7, 1),
                amount=Decimal(amounts[self.key]),
                currency="USD",
            )
            return [record], []

    class FakeOpenAI(FakeClient):
        provider = "openai"

    monkeypatch.setattr(cli, "OpenAICostClient", FakeOpenAI)
    monkeypatch.setattr(cli, "AnthropicCostClient", FakeClient)
    monkeypatch.setenv("OPENAI_ADMIN_KEY", "key-openai")
    monkeypatch.setenv("ANTHROPIC_ADMIN_KEY", "key-main")
    monkeypatch.setenv("ANTHROPIC_ADMIN_KEY_EDU", "key-edu")
    monkeypatch.setenv("OPENAI_ACCOUNT_LABEL", "OpenAI")
    monkeypatch.setenv("ANTHROPIC_ACCOUNT_LABEL", "Anthropic")
    monkeypatch.setenv("LLM_ORG_COST_LEDGER", str(tmp_path / "ledger.json"))
    FakeClient.amounts, FakeClient.warnings, FakeClient.failing = amounts, warnings, failing
    return FakeClient


def summary(*args):
    result = runner.invoke(cli.app, ["summary", *args, "--format", "json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)["summary"]
    return {(row["account"], row["group"]): row["amount"] for row in rows}, result


def test_provider_group_shows_each_account(spend):
    rows, _ = summary()
    assert rows == {
        ("OpenAI", "OpenAI"): "1.00",
        ("Anthropic", "Anthropic"): "2.00",
        ("Anthropic Edu", "Anthropic Edu"): "3.00",
    }


def test_same_workspace_name_is_not_merged_across_accounts(spend):
    rows, _ = summary("--provider", "anthropic", "--group", "workspace")
    assert rows == {
        ("Anthropic", "Default/Unattributed"): "2.00",
        ("Anthropic Edu", "Default/Unattributed"): "3.00",
    }


def test_zero_spend_account_gets_a_row_only_when_grouped_by_provider(spend):
    spend.amounts["key-edu"] = None
    rows, _ = summary()
    assert rows[("Anthropic Edu", "Anthropic Edu")] == "0"
    rows, _ = summary("--group", "project-workspace")
    assert not any(account == "Anthropic Edu" for account, _ in rows)


def test_skipped_request_is_not_reported_as_zero_spend(spend):
    spend.amounts["key-edu"] = None
    spend.warnings["key-edu"] = ["no complete days"]
    rows, result = summary()
    assert ("Anthropic Edu", "Anthropic Edu") not in rows
    assert "Anthropic Edu: no complete days" in result.stderr


def test_failure_names_the_account_and_keeps_the_others(spend):
    spend.failing.add("key-edu")
    rows, result = summary()
    assert set(rows) == {("OpenAI", "OpenAI"), ("Anthropic", "Anthropic")}
    assert "Error: Anthropic Edu:" in result.stderr


def test_balances_are_separate_per_account(spend):
    assert runner.invoke(cli.app, ["balance", "set", "anthropic", "100", "--date", "2026-07-01"]).exit_code == 0
    result = runner.invoke(cli.app, ["balance", "set", "anthropic", "50", "--date", "2026-07-02", "--account", "EDU"])
    assert result.exit_code == 0
    assert "anthropic (edu)" in result.stdout

    result = runner.invoke(cli.app, ["balance", "show", "--format", "json"])

    assert result.exit_code == 0
    balances = {row["label"]: row["estimated_balance"] for row in json.loads(result.stdout)["balances"]}
    assert balances == {"Anthropic": "98.00", "Anthropic Edu": "47.00"}
    assert "Account" in runner.invoke(cli.app, ["balance", "log"]).stdout


def test_ledger_account_without_key_warns(spend, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_ADMIN_KEY_EDU")
    runner.invoke(cli.app, ["balance", "set", "anthropic", "50", "--date", "2026-07-01", "--account", "edu"])

    result = runner.invoke(cli.app, ["balance", "show", "--format", "json"])

    assert json.loads(result.stdout)["balances"][0]["estimated_balance"] is None
    assert "ANTHROPIC_ADMIN_KEY_EDU is not set" in result.stderr


def test_balance_rejects_invalid_account_name(spend):
    assert runner.invoke(cli.app, ["balance", "set", "anthropic", "50", "--account", "my org"]).exit_code != 0
