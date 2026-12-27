from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

import typer
from rich.console import Console
from rich.table import Table

from .config import Account, Settings, load_account, load_settings
from .dates import DateRange, parse_cli_range, range_for_period, range_since
from .ledger import (
    ACCOUNT_NAME_PATTERN,
    LedgerEntry,
    LedgerError,
    append_entry,
    compute_balance_row,
    entries_for_account,
    load_entries,
    manual_balance_row,
    spend_start,
)
from .models import (
    MANUAL_PROVIDERS,
    BalanceOnlyProvider,
    BalanceRow,
    GroupBy,
    LedgerProvider,
    ProviderStatus,
    summarize,
)
from .output import print_balance_csv, print_balance_json, print_balance_table, print_csv, print_json, print_table
from .providers import (
    AnthropicCostClient,
    MissingKeyError,
    OpenAICostClient,
    OpenRouterClient,
    ProviderAPIError,
    TogetherCostClient,
    XAIClient,
)

app = typer.Typer(help="Check OpenAI, Anthropic, and Together AI organization costs.")
balance_app = typer.Typer(help="Track prepaid credit balances with a local ledger.")
app.add_typer(balance_app, name="balance")
err_console = Console(stderr=True)

OutputFormat = Literal["table", "json", "csv"]
PeriodOption = Literal["mtd", "last-7d", "last-30d"]
ProviderOption = Literal["all", "openai", "anthropic", "together"]
LedgerProviderOption = Literal["all", "openai", "anthropic", "together", "gemini", "perplexity"]
BalanceProviderOption = Literal[
    "all", "openai", "anthropic", "together", "gemini", "perplexity", "openrouter", "xai"
]
AccountOption = Annotated[
    str | None,
    typer.Option(
        "--account",
        help="Extra organization: the suffix of its key variable, e.g. 'edu' for ANTHROPIC_ADMIN_KEY_EDU.",
    ),
]


@app.command()
def summary(
    period: Annotated[PeriodOption | None, typer.Option(help="Preset period.")] = None,
    start: Annotated[str | None, typer.Option(help="Start date, YYYY-MM-DD.")] = None,
    end: Annotated[str | None, typer.Option(help="Inclusive end date, YYYY-MM-DD.")] = None,
    provider: Annotated[ProviderOption, typer.Option(help="Provider to include.")] = "all",
    group: Annotated[GroupBy, typer.Option(help="Summary grouping.")] = "provider",
    format: Annotated[OutputFormat, typer.Option(help="Output format.")] = "table",
) -> None:
    """Fetch and summarize organization cost reports."""
    try:
        date_range = _resolve_date_range(period, start, end)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    settings = load_settings()
    records = []
    warnings = []
    failures = []

    zero_spend_accounts = []

    accounts = [account for account in settings.accounts if provider in ("all", account.provider)]
    if not accounts:  # a provider that is optional, but was asked for
        accounts = [load_account(provider, None)]
    for account in accounts:
        try:
            account_records, account_warnings = _build_client(account).fetch_costs(date_range)
            records.extend(account_records)
            warnings.extend(f"{account.label}: {warning}" for warning in account_warnings)
            # A warning can mean that the request was skipped, which is not confirmed $0 spend.
            if not account_records and not account_warnings:
                zero_spend_accounts.append(account.label)
        except MissingKeyError as exc:
            warnings.append(str(exc))
        except ProviderAPIError as exc:
            failures.append(f"{account.label}: {exc}")

    for warning in warnings:
        err_console.print(f"Warning: {warning}")
    for failure in failures:
        err_console.print(f"Error: {failure}")

    rows = summarize(records, group, zero_spend_accounts)
    if not rows and failures:
        raise typer.Exit(code=1)
    if not rows and not warnings:
        raise typer.Exit(code=1)

    if format == "table":
        print_table(rows, group)
    elif format == "json":
        print_json(records, rows, group)
    elif format == "csv":
        print_csv(rows)
    else:
        raise typer.BadParameter(f"Unsupported format: {format}")


@app.command()
def doctor() -> None:
    """Verify configured admin keys without printing secrets."""
    settings = load_settings()
    statuses: list[ProviderStatus] = []
    checks = [
        (account.provider, account.label, account.admin_key, lambda account=account: _build_client(account))
        for account in settings.accounts
    ]
    # These are optional, so a missing key is not reported.
    checks.extend(check for check in _balance_only_providers(settings) if check[2])
    for provider, label, admin_key, build_client in checks:
        if not admin_key:
            statuses.append(ProviderStatus(provider=provider, label=label, status="missing-key", metadata="not configured"))
            continue
        try:
            statuses.append(build_client().doctor())
        except MissingKeyError as exc:
            statuses.append(ProviderStatus(provider=provider, label=label, status="missing-key", metadata=str(exc)))
        except ProviderAPIError as exc:
            status = "auth-failed" if exc.status_code in {401, 403} else "error"
            statuses.append(ProviderStatus(provider=provider, label=label, status=status, metadata=exc.message))

    table = Table(title="LLM Organization Cost Monitor Doctor")
    table.add_column("Provider")
    table.add_column("Label")
    table.add_column("Status")
    table.add_column("Metadata")
    for status in statuses:
        table.add_row(status.provider, status.label, status.status, status.metadata)
    Console().print(table)

    if any(status.status in {"auth-failed", "error"} for status in statuses):
        raise typer.Exit(code=1)


@balance_app.command("set")
def balance_set(
    provider: Annotated[LedgerProvider, typer.Argument(help="Provider the balance belongs to.")],
    amount: Annotated[str, typer.Argument(help="Balance shown in the provider console, e.g. 120.00.")],
    date_: Annotated[str | None, typer.Option("--date", help="Snapshot date, YYYY-MM-DD. Defaults to today.")] = None,
    note: Annotated[str | None, typer.Option(help="Optional note stored with the entry.")] = None,
    account: AccountOption = None,
) -> None:
    """Record a balance snapshot (anchor) copied from the provider console."""
    _record_ledger_entry("set", provider, amount, date_, note, account)


@balance_app.command("add")
def balance_add(
    provider: Annotated[LedgerProvider, typer.Argument(help="Provider the top-up belongs to.")],
    amount: Annotated[str, typer.Argument(help="Credit amount purchased, e.g. 25.00.")],
    date_: Annotated[str | None, typer.Option("--date", help="Purchase date, YYYY-MM-DD. Defaults to today.")] = None,
    note: Annotated[str | None, typer.Option(help="Optional note stored with the entry.")] = None,
    account: AccountOption = None,
    expires: Annotated[
        str | None, typer.Option(help="Day the unused credit expires, YYYY-MM-DD. With --monthly, the day it ends.")
    ] = None,
    monthly: Annotated[
        bool,
        typer.Option("--monthly", help="Credit renews every month; the unused part expires at each renewal."),
    ] = False,
) -> None:
    """Record a credit: a purchase, or a free credit such as a monthly plan credit."""
    _record_ledger_entry("add", provider, amount, date_, note, account, expires, monthly)


@balance_app.command("adjust")
def balance_adjust(
    provider: Annotated[LedgerProvider, typer.Argument(help="Provider the adjustment belongs to.")],
    amount: Annotated[
        str,
        typer.Argument(help="Signed correction, e.g. -13.73 for expired credits or 5.00 for a refund."),
    ],
    date_: Annotated[str | None, typer.Option("--date", help="Adjustment date, YYYY-MM-DD. Defaults to today.")] = None,
    note: Annotated[str | None, typer.Option(help="Optional note stored with the entry.")] = None,
    account: AccountOption = None,
) -> None:
    """Record a credit change the cost APIs cannot see, such as an expiry or refund."""
    _record_ledger_entry("adjust", provider, amount, date_, note, account)


@balance_app.command("log")
def balance_log(
    provider: Annotated[LedgerProviderOption, typer.Option(help="Provider to include.")] = "all",
) -> None:
    """List recorded ledger entries."""
    settings = load_settings()
    try:
        entries = load_entries(settings.ledger_path)
    except LedgerError as exc:
        err_console.print(f"Error: {exc}")
        raise typer.Exit(code=1) from exc

    selected = [entry for entry in entries if provider in ("all", entry.provider)]
    if not selected:
        typer.echo(f"No ledger entries recorded in {settings.ledger_path}")
        return

    table = Table(title=f"Balance Ledger ({settings.ledger_path})")
    table.add_column("Date")
    table.add_column("Provider")
    show_account = any(entry.account for entry in selected)
    if show_account:
        table.add_column("Account")
    table.add_column("Type")
    table.add_column("Amount", justify="right")
    table.add_column("Currency")
    show_expires = any(entry.expires or entry.monthly for entry in selected)
    if show_expires:
        table.add_column("Expires")
    table.add_column("Note")
    for entry in sorted(selected, key=lambda entry: entry.date):
        table.add_row(
            entry.date.isoformat(),
            entry.provider,
            *([entry.account or ""] if show_account else []),
            entry.type,
            str(entry.amount),
            entry.currency,
            *([_expiry_text(entry)] if show_expires else []),
            entry.note or "",
        )
    Console().print(table)


def _expiry_text(entry: LedgerEntry) -> str:
    until = entry.expires.isoformat() if entry.expires else ""
    if entry.monthly:
        return f"monthly until {until}" if until else "monthly"
    return until


@balance_app.command("show")
def balance_show(
    provider: Annotated[BalanceProviderOption, typer.Option(help="Provider to include.")] = "all",
    format: Annotated[OutputFormat, typer.Option(help="Output format.")] = "table",
) -> None:
    """Show prepaid balances: estimated from the ledger and spend, reported by OpenRouter and xAI, or recorded by hand."""
    settings = load_settings()
    try:
        entries = load_entries(settings.ledger_path)
    except LedgerError as exc:
        err_console.print(f"Error: {exc}")
        raise typer.Exit(code=1) from exc

    today = date.today()
    rows: list[BalanceRow] = []
    warnings: list[str] = []
    failures: list[str] = []

    # Include accounts that are in the ledger but have no key, so that they are reported.
    # Accounts with a balance recorded by hand never have a key.
    configured = {(account.provider, account.name) for account in settings.accounts}
    ledger_only = {(entry.provider, entry.account) for entry in entries} - configured
    accounts = [*settings.accounts, *(load_account(*key) for key in sorted(ledger_only, key=lambda key: (key[0], key[1] or "")))]

    for account in accounts:
        if provider != "all" and provider != account.provider:
            continue
        account_entries = entries_for_account(entries, account.provider, account.name)
        if not account_entries:
            continue
        if account.provider in MANUAL_PROVIDERS:
            row, row_warnings = manual_balance_row(account.provider, account.label, account_entries)
            warnings.extend(f"{account.label}: {warning}" for warning in row_warnings)
            if row is not None:
                rows.append(row)
            continue
        start = spend_start(account_entries, account.provider, today)
        spend_records = None
        account_warnings: list[str] = []
        if start is not None:
            try:
                date_range = range_since(start, today)
                spend_records, account_warnings = _build_client(account).fetch_costs(date_range)
            except MissingKeyError as exc:
                account_warnings = [str(exc)]
            except (ProviderAPIError, ValueError) as exc:
                failures.append(f"{account.label}: {exc}")
        row, row_warnings = compute_balance_row(
            account.provider, account.label, account_entries, spend_records, today
        )
        warnings.extend(f"{account.label}: {warning}" for warning in (*account_warnings, *row_warnings))
        if row is not None:
            rows.append(row)

    for name, label, key, build_client in _balance_only_providers(settings):
        if provider != name and not (provider == "all" and key):
            continue
        try:
            rows.append(build_client().fetch_balance(today))
        except MissingKeyError as exc:
            warnings.append(str(exc))
        except ProviderAPIError as exc:
            failures.append(f"{label}: {exc}")

    for warning in warnings:
        err_console.print(f"Warning: {warning}")
    for failure in failures:
        err_console.print(f"Error: {failure}")

    if failures and not any(row.estimated_balance is not None for row in rows):
        raise typer.Exit(code=1)
    if not rows and not warnings:
        err_console.print("Error: no balance entries recorded; use 'balance set' to record a snapshot first")
        raise typer.Exit(code=1)

    if format == "table":
        print_balance_table(rows)
    elif format == "json":
        print_balance_json(rows)
    elif format == "csv":
        print_balance_csv(rows)
    else:
        raise typer.BadParameter(f"Unsupported format: {format}")


def _balance_only_providers(
    settings: Settings,
) -> list[tuple[BalanceOnlyProvider, str, str | None, Callable[[], OpenRouterClient | XAIClient]]]:
    """Name, label, key, and client builder of the providers that report their own balance."""
    openrouter_key, openrouter_label = settings.openrouter_api_key, settings.openrouter_label
    xai_key, xai_label = settings.xai_management_key, settings.xai_label
    return [
        ("openrouter", openrouter_label, openrouter_key, lambda: OpenRouterClient(openrouter_key, openrouter_label)),
        ("xai", xai_label, xai_key, lambda: XAIClient(xai_key, settings.xai_team_id, xai_label)),
    ]


def _build_client(account: Account) -> OpenAICostClient | AnthropicCostClient | TogetherCostClient:
    if account.name and not account.admin_key:
        raise MissingKeyError(f"{account.key_env} is not set")
    if account.provider == "openai":
        return OpenAICostClient(account.admin_key, account.label)
    if account.provider == "together":
        return TogetherCostClient(account.admin_key, account.label)
    return AnthropicCostClient(account.admin_key, account.label)


def _record_ledger_entry(
    entry_type: Literal["set", "add", "adjust"],
    provider: LedgerProvider,
    amount: str,
    date_str: str | None,
    note: str | None,
    account: str | None,
    expires_str: str | None = None,
    monthly: bool = False,
) -> None:
    try:
        value = Decimal(amount)
    except InvalidOperation as exc:
        raise typer.BadParameter(f"amount must be a decimal number, got {amount!r}") from exc
    if not value.is_finite():
        raise typer.BadParameter(f"amount must be a finite decimal number, got {amount!r}")
    if entry_type == "set" and value < 0:
        raise typer.BadParameter("balance for 'set' must be >= 0")
    if entry_type == "add" and value <= 0:
        raise typer.BadParameter("top-up for 'add' must be > 0")
    if entry_type == "adjust" and value == 0:
        raise typer.BadParameter("adjustment for 'adjust' must be nonzero")

    if account is not None:
        account = account.lower()
        if not ACCOUNT_NAME_PATTERN.fullmatch(account):
            raise typer.BadParameter(f"account may contain only letters, digits, and underscores, got {account!r}")

    entry_date = _parse_date("date", date_str) or date.today()
    expires = _parse_date("expires", expires_str)
    if entry_date > date.today():
        raise typer.BadParameter(f"date {entry_date.isoformat()} is in the future")
    if expires is not None and expires <= entry_date:
        raise typer.BadParameter("--expires must be after the credit date")

    settings = load_settings()
    entry = LedgerEntry(
        provider=provider,
        type=entry_type,
        date=entry_date,
        amount=value,
        currency="USD",
        note=note,
        created_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        account=account,
        expires=expires,
        monthly=monthly,
    )
    try:
        append_entry(settings.ledger_path, entry)
    except LedgerError as exc:
        err_console.print(f"Error: {exc}")
        raise typer.Exit(code=1) from exc

    label = {"set": "balance snapshot", "add": "top-up", "adjust": "adjustment"}[entry_type]
    target = f"{provider} ({account})" if account else provider
    typer.echo(f"Recorded {target} {label} {value} USD on {entry_date.isoformat()} in {settings.ledger_path}")


def _parse_date(name: str, value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter(f"{name} must be YYYY-MM-DD, got {value!r}") from exc


def _resolve_date_range(period: PeriodOption | None, start: str | None, end: str | None) -> DateRange:
    if start or end:
        if period:
            raise ValueError("Use either --period or --start/--end, not both")
        if not start or not end:
            raise ValueError("--start and --end must be provided together")
        return parse_cli_range(start, end)
    return range_for_period(period or "mtd")


if __name__ == "__main__":
    app()
