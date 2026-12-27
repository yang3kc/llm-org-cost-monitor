from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

ProviderName = Literal["openai", "anthropic", "together"]
LedgerProvider = Literal["openai", "anthropic", "together", "gemini", "perplexity"]
# These have no balance or cost API that we can use; their balance is recorded by hand.
MANUAL_PROVIDERS: tuple[LedgerProvider, ...] = ("gemini", "perplexity")
BalanceOnlyProvider = Literal["openrouter", "xai"]  # report their balance, but are not cost providers
GroupBy = Literal[
    "provider",
    "project",
    "workspace",
    "line-item",
    "day",
    "project-workspace",
    "api-key",
    "day-project-workspace",
]


@dataclass(frozen=True)
class CostRecord:
    provider: ProviderName
    account_label: str
    date: date
    amount: Decimal
    currency: str
    project_id: str | None = None
    project_name: str | None = None
    api_key_id: str | None = None
    workspace_id: str | None = None
    workspace_name: str | None = None
    line_item: str | None = None
    raw_amount: Any = None

    def display_name(self, group_by: GroupBy) -> str:
        if group_by == "provider":
            return self.account_label
        if group_by == "project":
            return self.project_name or self.project_id or "Unattributed"
        if group_by == "workspace":
            return self.workspace_name or self.workspace_id or "Default/Unattributed"
        if group_by == "line-item":
            return self.line_item or "Unattributed"
        if group_by == "day":
            return self.date.isoformat()
        if group_by == "project-workspace":
            return self.project_or_workspace_name()
        if group_by == "api-key":
            return self.api_key_id or ("Unsupported/Unattributed" if self.provider == "anthropic" else "Unattributed")
        if group_by == "day-project-workspace":
            return f"{self.date.isoformat()} / {self.project_or_workspace_name()}"
        raise ValueError(f"Unsupported group: {group_by}")

    def project_or_workspace_name(self) -> str:
        if self.provider == "anthropic":
            return self.workspace_name or self.workspace_id or "Default/Unattributed"
        return self.project_name or self.project_id or "Unattributed"


@dataclass(frozen=True)
class SummaryRow:
    group: str
    provider: str
    currency: str
    amount: Decimal
    records: int
    account: str = ""


@dataclass(frozen=True)
class BalanceRow:
    """A balance. The ledger fields are None when the provider reports the balance itself."""

    provider: LedgerProvider | BalanceOnlyProvider
    label: str
    anchor_date: date | None
    anchor_amount: Decimal | None
    purchases_since: Decimal | None
    adjustments_since: Decimal | None
    spend_since: Decimal | None
    estimated_balance: Decimal | None
    currency: str
    as_of: date
    expired_since: Decimal | None = None
    next_expiry_date: date | None = None
    next_expiry_amount: Decimal | None = None


@dataclass(frozen=True)
class ProviderStatus:
    provider: LedgerProvider | BalanceOnlyProvider
    label: str
    status: str
    metadata: str


def summarize(
    records: list[CostRecord], group_by: GroupBy, zero_spend_accounts: list[str] | None = None
) -> list[SummaryRow]:
    """Sum records per group. Accounts stay separate, because two organizations of one
    provider can have workspaces with the same name.

    `zero_spend_accounts` lists the labels of accounts that reported no cost. They get a
    zero row when grouping by provider, so that a checked account is never missing.
    """
    grouped: dict[tuple[str, str, str, str], tuple[Decimal, int]] = {}
    if group_by == "provider":
        for label in zero_spend_accounts or []:
            grouped[(label, "", label, "USD")] = (Decimal("0"), 0)
    for record in records:
        provider = record.provider if group_by != "provider" else ""
        key = (record.display_name(group_by), provider, record.account_label, record.currency.upper())
        amount, count = grouped.get(key, (Decimal("0"), 0))
        grouped[key] = (amount + record.amount, count + 1)

    rows = [
        SummaryRow(
            group=group, provider=provider or "all", currency=currency, amount=amount, records=count, account=account
        )
        for (group, provider, account, currency), (amount, count) in grouped.items()
    ]
    return sorted(rows, key=lambda row: (row.currency, -row.amount, row.group, row.provider, row.account))


def record_to_json(record: CostRecord) -> dict[str, Any]:
    return {
        "provider": record.provider,
        "account_label": record.account_label,
        "date": record.date.isoformat(),
        "amount": str(record.amount),
        "currency": record.currency,
        "project_id": record.project_id,
        "project_name": record.project_name,
        "api_key_id": record.api_key_id,
        "workspace_id": record.workspace_id,
        "workspace_name": record.workspace_name,
        "line_item": record.line_item,
        "raw_amount": record.raw_amount,
    }


def summary_to_json(row: SummaryRow) -> dict[str, Any]:
    return {
        "group": row.group,
        "provider": row.provider,
        "account": row.account,
        "amount": str(row.amount),
        "currency": row.currency,
        "records": row.records,
    }


def balance_to_json(row: BalanceRow) -> dict[str, Any]:
    return {
        "provider": row.provider,
        "label": row.label,
        "anchor_date": None if row.anchor_date is None else row.anchor_date.isoformat(),
        "anchor_amount": None if row.anchor_amount is None else str(row.anchor_amount),
        "purchases_since": None if row.purchases_since is None else str(row.purchases_since),
        "adjustments_since": None if row.adjustments_since is None else str(row.adjustments_since),
        "spend_since": None if row.spend_since is None else str(row.spend_since),
        "estimated_balance": None if row.estimated_balance is None else str(row.estimated_balance),
        "currency": row.currency,
        "as_of": row.as_of.isoformat(),
        "expired_since": None if row.expired_since is None else str(row.expired_since),
        "next_expiry_date": None if row.next_expiry_date is None else row.next_expiry_date.isoformat(),
        "next_expiry_amount": None if row.next_expiry_amount is None else str(row.next_expiry_amount),
    }
