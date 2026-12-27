from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from .dates import DateRange
from .models import BalanceOnlyProvider, BalanceRow, CostRecord, ProviderStatus

USER_AGENT = "llm-org-cost-monitor/0.2.0"


class ProviderAPIError(RuntimeError):
    def __init__(self, provider: str, status_code: int, message: str):
        super().__init__(f"{provider} API error {status_code}: {message}")
        self.provider = provider
        self.status_code = status_code
        self.message = message


class MissingKeyError(RuntimeError):
    pass


class OpenAICostClient:
    base_url = "https://api.openai.com/v1"

    def __init__(self, admin_key: str | None, label: str = "OpenAI", client: httpx.Client | None = None):
        if not admin_key:
            raise MissingKeyError("OPENAI_ADMIN_KEY is not set")
        self.label = label
        self._client = client or httpx.Client(timeout=30)
        self._headers = {
            "Authorization": f"Bearer {admin_key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }

    def fetch_costs(self, date_range: DateRange) -> tuple[list[CostRecord], list[str]]:
        warnings: list[str] = []
        project_names = self._safe_project_names(warnings)
        records: list[CostRecord] = []
        params: list[tuple[str, Any]] = [
            ("start_time", date_range.openai_start_seconds()),
            ("end_time", date_range.openai_end_seconds()),
            ("bucket_width", "1d"),
            ("limit", 180),
            ("group_by", "project_id"),
            ("group_by", "api_key_id"),
            ("group_by", "line_item"),
        ]

        for page in self._pages("/organization/costs", params):
            for bucket in page.get("data", []):
                bucket_date = _date_from_unix(bucket.get("start_time"))
                for result in bucket.get("results", []):
                    amount_obj = result.get("amount") or {}
                    amount = _decimal_from_value(amount_obj.get("value"))
                    currency = str(amount_obj.get("currency") or "usd").upper()
                    project_id = result.get("project_id")
                    records.append(
                        CostRecord(
                            provider="openai",
                            account_label=self.label,
                            date=bucket_date,
                            amount=amount,
                            currency=currency,
                            project_id=project_id,
                            project_name=project_names.get(project_id) if project_id else None,
                            api_key_id=result.get("api_key_id"),
                            line_item=result.get("line_item"),
                            raw_amount=amount_obj,
                        )
                    )
        return records, warnings

    def doctor(self) -> ProviderStatus:
        projects = self.list_project_names()
        return ProviderStatus(
            provider="openai",
            label=self.label,
            status="ok",
            metadata=f"{len(projects)} projects visible",
        )

    def _safe_project_names(self, warnings: list[str]) -> dict[str, str]:
        try:
            return self.list_project_names()
        except ProviderAPIError as exc:
            warnings.append(f"OpenAI project name mapping failed: {exc.message}")
            return {}

    def list_project_names(self) -> dict[str, str]:
        names: dict[str, str] = {}
        params: list[tuple[str, Any]] = [("limit", 100)]
        for page in self._pages("/organization/projects", params):
            for item in page.get("data", []):
                project_id = item.get("id")
                if project_id:
                    names[project_id] = item.get("name") or project_id
        return names

    def _pages(self, path: str, base_params: list[tuple[str, Any]]):
        next_page: str | None = None
        seen_pages = 0
        while True:
            params = list(base_params)
            if next_page:
                params.append(("page", next_page))
            response = self._client.get(f"{self.base_url}{path}", headers=self._headers, params=params)
            data = _checked_json("openai", response)
            yield data
            seen_pages += 1
            next_page = data.get("next_page")
            if not data.get("has_more") or not next_page:
                break
            if seen_pages >= 100:
                raise ProviderAPIError("openai", 599, "pagination exceeded 100 pages")


class AnthropicCostClient:
    base_url = "https://api.anthropic.com/v1"

    def __init__(self, admin_key: str | None, label: str = "Anthropic", client: httpx.Client | None = None):
        if not admin_key:
            raise MissingKeyError("ANTHROPIC_ADMIN_KEY is not set")
        self.label = label
        self._client = client or httpx.Client(timeout=30)
        self._headers = {
            "anthropic-version": "2023-06-01",
            "x-api-key": admin_key,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }

    def fetch_costs(self, date_range: DateRange, today: date | None = None) -> tuple[list[CostRecord], list[str]]:
        warnings: list[str] = []
        # Anthropic reports finalized days only. It drops the in-progress day from the
        # range, so a range containing no complete day is rejected with a misleading
        # "ending date must be after starting date" 400. Clamp to complete days here and
        # skip the request when nothing is left. OpenAI does return intraday data, so
        # this stays provider-specific rather than moving into DateRange.
        # The cutoff must be the UTC date, since the bucket boundaries below are UTC
        # midnight. Using the local date gets both directions wrong: west of UTC it drops
        # a day that has already finalized, and east of UTC it still requests an
        # all-incomplete range and triggers the 400 this clamp exists to prevent.
        today = today or _utc_today()
        effective_end = min(date_range.end_exclusive, today)
        if effective_end <= date_range.start:
            warnings.append(
                f"anthropic: no complete days in {date_range.start.isoformat()}"
                f"..{date_range.end_inclusive.isoformat()}; Anthropic reports finalized days only"
            )
            return [], warnings
        effective_range = DateRange(start=date_range.start, end_exclusive=effective_end)

        workspace_names = self._safe_workspace_names(warnings)
        records: list[CostRecord] = []
        params: list[tuple[str, Any]] = [
            ("starting_at", effective_range.anthropic_start()),
            ("ending_at", effective_range.anthropic_end()),
            ("bucket_width", "1d"),
            ("limit", 31),
            ("group_by[]", "workspace_id"),
            ("group_by[]", "description"),
        ]

        for page in self._pages("/organizations/cost_report", params):
            for bucket in page.get("data", []):
                bucket_date = _date_from_rfc3339(bucket.get("starting_at"))
                for result in bucket.get("results", []):
                    raw_amount = result.get("amount", 0)
                    workspace_id = result.get("workspace_id")
                    records.append(
                        CostRecord(
                            provider="anthropic",
                            account_label=self.label,
                            date=bucket_date,
                            amount=_anthropic_amount_to_usd(raw_amount),
                            currency=str(result.get("currency") or "USD").upper(),
                            api_key_id=result.get("api_key_id"),
                            workspace_id=workspace_id,
                            workspace_name=workspace_names.get(workspace_id) if workspace_id else None,
                            line_item=result.get("description"),
                            raw_amount=raw_amount,
                        )
                    )
        return records, warnings

    def doctor(self) -> ProviderStatus:
        workspaces = self.list_workspace_names()
        return ProviderStatus(
            provider="anthropic",
            label=self.label,
            status="ok",
            metadata=f"{len(workspaces)} workspaces visible",
        )

    def _safe_workspace_names(self, warnings: list[str]) -> dict[str | None, str]:
        try:
            return self.list_workspace_names()
        except ProviderAPIError as exc:
            warnings.append(f"Anthropic workspace name mapping failed: {exc.message}")
            return {}

    def list_workspace_names(self) -> dict[str | None, str]:
        names: dict[str | None, str] = {}
        params: list[tuple[str, Any]] = [("limit", 100)]
        for page in self._pages("/organizations/workspaces", params):
            for item in page.get("data", []):
                workspace_id = item.get("id")
                if workspace_id:
                    names[workspace_id] = item.get("name") or workspace_id
        return names

    def _pages(self, path: str, base_params: list[tuple[str, Any]]):
        next_page: str | None = None
        seen_pages = 0
        while True:
            params = list(base_params)
            if next_page:
                params.append(("page", next_page))
            response = self._client.get(f"{self.base_url}{path}", headers=self._headers, params=params)
            data = _checked_json("anthropic", response)
            yield data
            seen_pages += 1
            next_page = data.get("next_page")
            if not data.get("has_more") or not next_page:
                break
            if seen_pages >= 100:
                raise ProviderAPIError("anthropic", 599, "pagination exceeded 100 pages")


class TogetherCostClient:
    base_url = "https://api.together.ai/v1/org/billing/usage"

    def __init__(self, admin_key: str | None, label: str = "Together AI", client: httpx.Client | None = None):
        if not admin_key:
            raise MissingKeyError("TOGETHER_ADMIN_KEY is not set")
        self.label = label
        self._client = client or httpx.Client(timeout=30)
        self._headers = {"Authorization": f"Bearer {admin_key}", "User-Agent": USER_AGENT}

    def fetch_costs(self, date_range: DateRange) -> tuple[list[CostRecord], list[str]]:
        """Read the daily costs. The endpoint works per month and has finished UTC days only."""
        records: list[CostRecord] = []
        month = date_range.start.replace(day=1)
        last_day = min(date_range.end_inclusive, _utc_today())
        while month <= last_day:
            for window in self._windows(month):
                day = date.fromisoformat(window["date"])
                if date_range.start <= day < date_range.end_exclusive:
                    records.extend(self._record(day, item) for item in window.get("line_items") or [])
            month = (month + timedelta(days=31)).replace(day=1)
        return records, []

    def doctor(self) -> ProviderStatus:
        for _ in self._windows(_utc_today().replace(day=1)):
            break
        return ProviderStatus(provider="together", label=self.label, status="ok", metadata="billing usage readable")

    def _record(self, day: date, item: dict[str, Any]) -> CostRecord:
        if item.get("cost") is None:
            raise ProviderAPIError("together", 422, "line item has no cost")
        attributes = item.get("attributes") or {}
        dimensions = item.get("pricing_dimensions") or {}
        parts = (item.get("product_name"), dimensions.get("model_name"), dimensions.get("token_type"))
        return CostRecord(
            provider="together",
            account_label=self.label,
            date=day,
            amount=_decimal_from_value(item["cost"]),
            currency="USD",
            project_id=attributes.get("project_id"),
            api_key_id=attributes.get("api_key_id"),
            line_item=" / ".join(part for part in parts if part) or None,
            raw_amount=item["cost"],
        )

    def _windows(self, month: date):
        params = {"month": month.strftime("%Y-%m"), "granularity": "day", "limit": 100}
        for _ in range(100):
            try:
                response = self._client.get(self.base_url, headers=self._headers, params=params)
            except httpx.HTTPError as exc:
                raise ProviderAPIError("together", 599, f"request failed: {type(exc).__name__}") from exc
            page = _checked_json("together", response)
            if not isinstance(page.get("data"), list):
                raise ProviderAPIError("together", 422, "response has no usage data")
            yield from page["data"]
            if not page.get("next_cursor"):
                return
            params["after"] = page["next_cursor"]
        raise ProviderAPIError("together", 599, "pagination exceeded 100 pages")


class OpenRouterClient:
    """Reads the account balance. OpenRouter reports it directly, so it needs no ledger."""

    base_url = "https://openrouter.ai/api/v1"

    def __init__(self, api_key: str | None, label: str = "OpenRouter", client: httpx.Client | None = None):
        if not api_key:
            raise MissingKeyError("OPENROUTER_API_KEY is not set")
        self.label = label
        self._client = client or httpx.Client(timeout=30)
        self._headers = {"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT}

    def fetch_balance(self, today: date) -> BalanceRow:
        data = _request_json("openrouter", self._client, "GET", f"{self.base_url}/credits", self._headers).get("data")
        if not isinstance(data, dict) or data.get("total_credits") is None or data.get("total_usage") is None:
            raise ProviderAPIError("openrouter", 422, "response has no credit totals")
        balance = _decimal_from_value(data["total_credits"]) - _decimal_from_value(data["total_usage"])
        return _reported_balance("openrouter", self.label, balance, today)

    def doctor(self) -> ProviderStatus:
        self.fetch_balance(_utc_today())
        return ProviderStatus(provider="openrouter", label=self.label, status="ok", metadata="balance readable")


class XAIClient:
    """Reads the prepaid balance of one xAI team. xAI reports it, so it needs no ledger."""

    base_url = "https://management-api.x.ai/v1/billing/teams"

    def __init__(
        self, management_key: str | None, team_id: str | None, label: str = "xAI", client: httpx.Client | None = None
    ):
        if not management_key:
            raise MissingKeyError("XAI_MANAGEMENT_KEY is not set")
        if not team_id:
            raise MissingKeyError("XAI_TEAM_ID is not set")
        self.label = label
        self._team_url = f"{self.base_url}/{team_id}"
        self._client = client or httpx.Client(timeout=30)
        self._headers = {"Authorization": f"Bearer {management_key}", "User-Agent": USER_AGENT}

    def fetch_balance(self, today: date) -> BalanceRow:
        """Return the posted balance minus the spending that xAI has not posted yet.

        xAI posts the spending of a month as one entry, about 10 days into the next month.
        Until then the posted balance is too high. The invoice preview has the spending of
        one billing month; the usage endpoint covers the other month around a month change.
        """
        posted = self._request("GET", "/prepaid/balance")
        # Amounts are US cents. Purchases are negative and spending is positive.
        balance = -_xai_cents(posted.get("total"))
        posted_months = {
            (change.get("spendBpKeyYear"), change.get("spendBpKeyMonth"))
            for change in posted.get("changes") or []
            if change.get("changeOrigin") == "SPEND"
        }
        preview = self._request("GET", "/postpaid/invoice/preview")
        cycle = preview.get("billingCycle") or {}

        this_month = today.replace(day=1)
        last_month = (this_month - timedelta(days=1)).replace(day=1)
        for month in (last_month, this_month):
            if (month.year, month.month) in posted_months:
                continue
            if (month.year, month.month) == (cycle.get("year"), cycle.get("month")):
                balance += _xai_cents((preview.get("coreInvoice") or {}).get("prepaidCreditsUsed"))
            else:
                balance -= self._usage(month)
        # Spending above the prepaid credits is invoiced, so the balance cannot go below zero.
        return _reported_balance("xai", self.label, max(balance, Decimal("0")), today)

    def doctor(self) -> ProviderStatus:
        self.fetch_balance(_utc_today())
        return ProviderStatus(provider="xai", label=self.label, status="ok", metadata="balance readable")

    def _usage(self, month: date) -> Decimal:
        next_month = (month + timedelta(days=31)).replace(day=1)
        request = {
            "timeRange": {
                "startTime": f"{month.isoformat()} 00:00:00",
                "endTime": f"{next_month.isoformat()} 00:00:00",
                "timezone": "Etc/GMT",
            },
            "timeUnit": "TIME_UNIT_NONE",
            "values": [{"name": "usd", "aggregation": "AGGREGATION_SUM"}],
            "groupBy": [],
            "filters": [],
        }
        series = self._request("POST", "/usage", {"analyticsRequest": request}).get("timeSeries")
        if not isinstance(series, list):
            raise ProviderAPIError("xai", 422, "response has no usage data")
        return sum(
            (
                _decimal_from_value(value)
                for group in series
                for point in group.get("dataPoints") or []
                for value in point.get("values") or []
            ),
            Decimal("0"),
        )

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return _request_json("xai", self._client, method, self._team_url + path, self._headers, body)


def _xai_cents(amount: Any) -> Decimal:
    if not isinstance(amount, dict) or amount.get("val") is None:
        raise ProviderAPIError("xai", 422, "response has no balance amount")
    return _decimal_from_value(amount["val"]) / Decimal("100")


def _reported_balance(provider: BalanceOnlyProvider, label: str, balance: Decimal, today: date) -> BalanceRow:
    return BalanceRow(
        provider=provider,
        label=label,
        anchor_date=None,
        anchor_amount=None,
        purchases_since=None,
        adjustments_since=None,
        spend_since=None,
        estimated_balance=balance,
        currency="USD",
        as_of=today,
    )


def _request_json(
    provider: BalanceOnlyProvider,
    client: httpx.Client,
    method: str,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        response = client.request(method, url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        # Balances of the other providers must still be shown.
        raise ProviderAPIError(provider, 599, f"request failed: {type(exc).__name__}") from exc
    return _checked_json(provider, response)


def _checked_json(provider: str, response: httpx.Response) -> dict[str, Any]:
    if response.status_code >= 400:
        detail = _safe_error_detail(response)
        raise ProviderAPIError(provider, response.status_code, detail)
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderAPIError(provider, response.status_code, "response was not valid JSON") from exc
    if not isinstance(data, dict):
        raise ProviderAPIError(provider, response.status_code, "response JSON was not an object")
    return data


def _safe_error_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
        if isinstance(body, dict):
            error = body.get("error", body)
            if isinstance(error, dict):
                return str(error.get("message") or error.get("type") or error)[:300]
            return str(error)[:300]
    except ValueError:
        pass
    return response.text[:300] or response.reason_phrase


def _decimal_from_value(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ProviderAPIError("provider", 422, f"invalid amount value {value!r}") from exc


def _anthropic_amount_to_usd(value: Any) -> Decimal:
    return (_decimal_from_value(value) / Decimal("100")).quantize(Decimal("0.000001"))


def _date_from_unix(value: Any):
    if value is None:
        raise ProviderAPIError("openai", 422, "bucket missing start_time")
    return datetime.fromtimestamp(int(value), tz=timezone.utc).date()


def _utc_today() -> date:
    """Current date in UTC. Anthropic's day buckets are UTC-midnight aligned."""
    return datetime.now(timezone.utc).date()


def _date_from_rfc3339(value: Any):
    if not value:
        raise ProviderAPIError("anthropic", 422, "bucket missing starting_at")
    normalized = str(value).replace("Z", "+00:00")
    return datetime.fromisoformat(normalized).date()
