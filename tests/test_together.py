import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
from typer.testing import CliRunner

from llm_org_cost_monitor import cli, providers
from llm_org_cost_monitor.dates import DateRange
from llm_org_cost_monitor.providers import ProviderAPIError, TogetherCostClient

runner = CliRunner()


def window(day, *costs):
    """One day, in the shape that the API returned on 2026-12-27."""
    return {
        "date": day,
        "line_items": [
            {
                "type": "usage",
                "product_name": "Token Based Inference (Per 1M Tokens)",
                "cost": cost,
                "pricing_dimensions": {"is_batch": "false", "model_name": "deepseek-v4", "token_type": "INPUT"},
                "attributes": {"api_key_id": "key_1", "project_id": "proj_1"},
                "applied_credit": {"type": "PREPAID"},
            }
            for cost in costs
        ],
    }


def client(handler):
    return TogetherCostClient("tgo_v1_secret", client=httpx.Client(transport=httpx.MockTransport(handler)))


def page(*windows, next_cursor=None):
    return httpx.Response(200, json={"currency": "USD", "data": list(windows), "next_cursor": next_cursor})


@pytest.fixture(autouse=True)
def fixed_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(providers, "_utc_today", lambda: date(2026, 12, 27))
    monkeypatch.setattr("llm_org_cost_monitor.config.load_dotenv", lambda: None)
    monkeypatch.setenv("LLM_ORG_COST_LEDGER", str(tmp_path / "ledger.json"))
    for key in ("OPENAI_ADMIN_KEY", "ANTHROPIC_ADMIN_KEY"):
        monkeypatch.delenv(key, raising=False)


def test_months_pages_and_range_limits():
    requests = []

    def handler(request):
        assert request.headers["Authorization"] == "Bearer tgo_v1_secret"
        params = dict(request.url.params)
        requests.append((params["month"], params.get("after")))
        return {
            ("2026-11", None): page(window("2026-11-29", "100"), window("2026-11-30", "1.5"), next_cursor="p2"),
            ("2026-11", "p2"): page(window("2026-11-30", "0.25")),
            ("2026-12", None): page(window("2026-12-01", "2"), window("2026-12-02", "100")),
        }[requests[-1]]

    records, warnings = client(handler).fetch_costs(DateRange(date(2026, 11, 30), date(2026, 12, 2)))

    assert requests == [("2026-11", None), ("2026-11", "p2"), ("2026-12", None)]
    assert [(record.date.isoformat(), record.amount) for record in records] == [
        ("2026-11-30", Decimal("1.5")),
        ("2026-11-30", Decimal("0.25")),
        ("2026-12-01", Decimal("2")),
    ]
    assert warnings == []
    assert records[0].line_item == "Token Based Inference (Per 1M Tokens) / deepseek-v4 / INPUT"
    assert records[0].display_name("project-workspace") == "proj_1"
    assert records[0].display_name("api-key") == "key_1"


def test_future_months_are_not_requested():
    def handler(request):
        assert request.url.params["month"] == "2026-12"
        return page()

    assert client(handler).fetch_costs(DateRange(date(2026, 12, 27), date(2027, 1, 2))) == ([], [])


def timeout(request):
    raise httpx.ConnectTimeout("slow", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        timeout,
        lambda request: httpx.Response(403, json={"error": {"message": "The request was forbidden."}}),
        lambda request: httpx.Response(200, json={}),
        lambda request: page({"date": "2026-12-01", "line_items": [{"type": "usage"}]}),
    ],
)
def test_failures_are_provider_errors(handler):
    with pytest.raises(ProviderAPIError):
        client(handler).fetch_costs(DateRange(date(2026, 12, 1), date(2026, 12, 27)))


def test_summary_balance_and_doctor(monkeypatch):
    today = date.today().isoformat()

    def handler(request):
        month = request.url.params["month"]
        return page(window(today, "6.41")) if today.startswith(month) else page()

    monkeypatch.setattr(providers, "_utc_today", date.today)
    monkeypatch.setenv("TOGETHER_ADMIN_KEY", "tgo_v1_secret")
    monkeypatch.setattr(cli, "TogetherCostClient", lambda key, label: client(handler))
    runner.invoke(cli.app, ["balance", "set", "together", "666.41"])

    shown = runner.invoke(cli.app, ["balance", "show", "--format", "json"])
    [row] = json.loads(shown.stdout)["balances"]
    assert (row["label"], Decimal(str(row["estimated_balance"]))) == ("Together AI", Decimal("660"))

    summary = runner.invoke(cli.app, ["summary", "--format", "json"])
    assert [(r["group"], Decimal(str(r["amount"]))) for r in json.loads(summary.stdout)["summary"]] == [
        ("Together AI", Decimal("6.41"))
    ]

    checked = runner.invoke(cli.app, ["doctor"], env={"COLUMNS": "200"})
    assert "billing usage readable" in checked.output
    assert "secret" not in shown.output + summary.output + checked.output


def test_missing_key_is_reported_only_when_together_is_used():
    assert "TOGETHER" not in runner.invoke(cli.app, ["summary"]).output
    assert "TOGETHER_ADMIN_KEY is not set" in runner.invoke(cli.app, ["summary", "--provider", "together"]).output
    runner.invoke(cli.app, ["balance", "set", "together", "10"])
    assert "TOGETHER_ADMIN_KEY is not set" in runner.invoke(cli.app, ["balance", "show"]).output
