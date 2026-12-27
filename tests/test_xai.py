import json
from collections import defaultdict
from datetime import date
from decimal import Decimal

import httpx
import pytest
from typer.testing import CliRunner

from llm_org_cost_monitor import cli
from llm_org_cost_monitor.providers import ProviderAPIError, XAIClient

runner = CliRunner()


def spend(year, month, cents):
    return {
        "changeOrigin": "SPEND",
        "amount": {"val": str(cents)},
        "spendBpKeyYear": year,
        "spendBpKeyMonth": month,
    }


def api(total, posted, cycle, used, usage=None):
    """Fake xAI API. `usage` maps a month start to USD; other months must not be requested."""

    def handler(request):
        assert request.headers["Authorization"] == "Bearer xai-secret"
        path = request.url.path.removeprefix("/v1/billing/teams/team-1")
        if path == "/prepaid/balance":
            purchase = {"changeOrigin": "PURCHASE", "amount": {"val": "-10000"}}
            return httpx.Response(200, json={"changes": [purchase, *posted], "total": {"val": str(total)}})
        if path == "/postpaid/invoice/preview":
            core = {"prepaidCreditsUsed": {"val": str(used)}}
            billing_cycle = {"year": cycle[0], "month": cycle[1]}
            return httpx.Response(200, json={"coreInvoice": core, "billingCycle": billing_cycle})
        assert (request.method, path) == ("POST", "/usage")
        time_range = json.loads(request.content)["analyticsRequest"]["timeRange"]
        amount = ({} if usage is None else usage)[time_range["startTime"].split()[0]]
        series = [] if amount is None else [{"dataPoints": [{"values": [amount]}]}]
        return httpx.Response(200, json={"timeSeries": series})

    return handler


NOVEMBER = spend(2026, 11, 39686)
DECEMBER = spend(2026, 12, 25000)
MID_DECEMBER = api(-33399, [NOVEMBER], (2026, 12), -24563)


def client(handler):
    return XAIClient("xai-secret", "team-1", client=httpx.Client(transport=httpx.MockTransport(handler)))


def use_handler(monkeypatch, tmp_path, handler):
    monkeypatch.setenv("XAI_MANAGEMENT_KEY", "xai-secret")
    monkeypatch.setenv("XAI_TEAM_ID", "team-1")
    monkeypatch.setenv("LLM_ORG_COST_LEDGER", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(cli, "XAIClient", lambda key, team, label: client(handler))


@pytest.mark.parametrize(
    ("today", "handler", "expected"),
    [
        pytest.param(date(2026, 12, 27), MID_DECEMBER, "88.36", id="previous month posted"),
        pytest.param(
            date(2027, 1, 3),
            api(-33399, [NOVEMBER], (2027, 1), -500, {"2026-12-01": 250.5}),
            "78.49",
            id="previous month not posted, preview shows the new month",
        ),
        pytest.param(
            date(2027, 1, 3),
            api(-33399, [NOVEMBER], (2026, 12), -25000, {"2027-01-01": 5.25}),
            "78.74",
            id="previous month not posted, preview still shows it",
        ),
        pytest.param(
            date(2027, 1, 12),
            api(-8399, [NOVEMBER, DECEMBER], (2027, 1), -500),
            "78.99",
            id="previous month posted in the new month",
        ),
        pytest.param(
            date(2026, 12, 27),
            api(-10000, [], (2026, 12), -100, {"2026-11-01": None}),
            "99",
            id="previous month had no usage",
        ),
        pytest.param(
            date(2027, 1, 3),
            api(-10000, [NOVEMBER], (2027, 1), 0, {"2026-12-01": 120}),
            "0",
            id="spending above the credits is invoiced",
        ),
    ],
)
def test_unposted_spending_is_subtracted_once(today, handler, expected):
    assert client(handler).fetch_balance(today).estimated_balance == Decimal(expected)


def timeout(request):
    raise httpx.ConnectTimeout("slow", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        timeout,
        lambda request: httpx.Response(403, json={"code": 7, "message": "forbidden"}),
        lambda request: httpx.Response(200, json={}),
    ],
)
def test_failures_are_provider_errors(handler):
    with pytest.raises(ProviderAPIError):
        client(handler).fetch_balance(date(2026, 12, 27))


def test_balance_show_and_doctor(monkeypatch, tmp_path):
    def always_current(request):
        today = date.today()
        last_month_index = today.year * 12 + today.month - 2
        posted = spend(last_month_index // 12, last_month_index % 12 + 1, 100)
        return api(-33399, [posted], (today.year, today.month), -24563, defaultdict(int))(request)

    use_handler(monkeypatch, tmp_path, always_current)
    shown = runner.invoke(cli.app, ["balance", "show", "--format", "json"])
    assert shown.exit_code == 0, shown.output
    [row] = json.loads(shown.stdout)["balances"]
    assert (row["provider"], row["label"], Decimal(str(row["estimated_balance"]))) == ("xai", "xAI", Decimal("88.36"))

    monkeypatch.delenv("OPENAI_ADMIN_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_ADMIN_KEY", raising=False)
    monkeypatch.setattr("llm_org_cost_monitor.config.load_dotenv", lambda: None)
    checked = runner.invoke(cli.app, ["doctor"], env={"COLUMNS": "200"})
    assert checked.exit_code == 0, checked.output
    assert "balance readable" in checked.output
    assert "secret" not in shown.output + checked.output


def test_missing_team_id_is_reported(monkeypatch, tmp_path):
    monkeypatch.setenv("XAI_MANAGEMENT_KEY", "xai-secret")
    monkeypatch.setenv("LLM_ORG_COST_LEDGER", str(tmp_path / "ledger.json"))
    monkeypatch.setattr("llm_org_cost_monitor.config.load_dotenv", lambda: None)
    result = runner.invoke(cli.app, ["balance", "show", "--provider", "xai"])
    assert "XAI_TEAM_ID is not set" in result.stderr
    assert "secret" not in result.output
