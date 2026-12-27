import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
from typer.testing import CliRunner

from llm_org_cost_monitor import cli
from llm_org_cost_monitor.providers import OpenRouterClient, ProviderAPIError

runner = CliRunner()


def client(handler):
    return OpenRouterClient("sk-or-secret", client=httpx.Client(transport=httpx.MockTransport(handler)))


def use_handler(monkeypatch, tmp_path, handler):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret")
    monkeypatch.setenv("LLM_ORG_COST_LEDGER", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(cli, "OpenRouterClient", lambda key, label: client(handler))


def credits(request):
    assert request.url == "https://openrouter.ai/api/v1/credits"
    assert request.headers["Authorization"] == "Bearer sk-or-secret"
    return httpx.Response(200, json={"data": {"total_credits": 1550, "total_usage": 76.502703333}})


def timeout(request):
    raise httpx.ConnectTimeout("slow", request=request)


def test_balance_is_credits_minus_usage():
    row = client(credits).fetch_balance(date(2026, 12, 26))
    assert row.estimated_balance == Decimal("1473.497296667")
    assert row.anchor_date is None


@pytest.mark.parametrize(
    "handler",
    [
        timeout,
        lambda request: httpx.Response(403, json={"error": {"code": 403, "message": "Only management keys"}}),
        lambda request: httpx.Response(200, json={"data": {}}),
    ],
)
def test_failures_are_provider_errors(handler):
    with pytest.raises(ProviderAPIError):
        client(handler).fetch_balance(date(2026, 12, 26))


@pytest.mark.parametrize("output_format", ["table", "json", "csv"])
def test_balance_show_needs_no_ledger(monkeypatch, tmp_path, output_format):
    use_handler(monkeypatch, tmp_path, credits)
    result = runner.invoke(cli.app, ["balance", "show", "--format", output_format], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert "1473.5" in result.stdout or "1473.497296667" in result.stdout
    assert "None" not in result.stdout
    assert "secret" not in result.output


def test_failure_keeps_the_other_balances(monkeypatch, tmp_path):
    use_handler(monkeypatch, tmp_path, timeout)

    class FakeAnthropic:
        def __init__(self, key, label):
            pass

        def fetch_costs(self, date_range):
            return [], []

    monkeypatch.setattr(cli, "AnthropicCostClient", FakeAnthropic)
    runner.invoke(cli.app, ["balance", "set", "anthropic", "50"])

    result = runner.invoke(cli.app, ["balance", "show", "--format", "json"])

    assert result.exit_code == 0
    assert [row["provider"] for row in json.loads(result.stdout)["balances"]] == ["anthropic"]
    assert "Error: OpenRouter:" in result.stderr


def test_provider_filter(monkeypatch, tmp_path):
    use_handler(monkeypatch, tmp_path, credits)
    assert "1473" not in runner.invoke(cli.app, ["balance", "show", "--provider", "anthropic"]).stdout
