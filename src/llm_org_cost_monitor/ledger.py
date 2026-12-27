from __future__ import annotations

import calendar
import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from .models import MANUAL_PROVIDERS, BalanceRow, CostRecord, LedgerProvider

LEDGER_VERSION = 3
SUPPORTED_LEDGER_VERSIONS = (1, 2, 3)
ACCOUNT_NAME_PATTERN = re.compile(r"[a-z0-9_]+")

EntryType = Literal["set", "add", "adjust"]


class LedgerError(RuntimeError):
    pass


@dataclass(frozen=True)
class LedgerEntry:
    provider: LedgerProvider
    type: EntryType
    date: date
    amount: Decimal
    currency: str = "USD"
    note: str | None = None
    created_at: str | None = None
    # None is the provider's first organization; otherwise the lowercase env var suffix.
    account: str | None = None
    # Only for 'add'. A monthly credit renews every month on the day of `date`, and its unused
    # part expires at the next renewal. It renews until `expires` or the next monthly entry.
    expires: date | None = None
    monthly: bool = False


@dataclass
class CreditLot:
    """One credit with an end date. It is usable on days start <= day < expires."""

    start: date
    expires: date
    amount: Decimal
    remaining: Decimal
    in_anchor: bool  # the anchor amount already includes this credit
    renewal: bool = False


def load_entries(path: Path) -> list[LedgerEntry]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LedgerError(f"{path}: cannot read ledger file: {exc}") from exc
    except ValueError as exc:
        raise LedgerError(f"{path}: ledger file is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise LedgerError(f"{path}: ledger root must be a JSON object")
    version = raw.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise LedgerError(f"{path}: missing or invalid ledger version")
    if version not in SUPPORTED_LEDGER_VERSIONS:
        supported = ", ".join(str(item) for item in SUPPORTED_LEDGER_VERSIONS)
        raise LedgerError(f"{path}: unsupported ledger version {version} (this tool supports version {supported})")
    raw_entries = raw.get("entries")
    if not isinstance(raw_entries, list):
        raise LedgerError(f"{path}: 'entries' must be a list")
    return [_parse_entry(path, index, item) for index, item in enumerate(raw_entries)]


def append_entry(path: Path, entry: LedgerEntry) -> None:
    load_entries(path)
    try:
        raw_entries: list[dict[str, Any]] = []
        if path.exists():
            raw_entries = json.loads(path.read_text(encoding="utf-8")).get("entries", [])
        raw_entries.append(entry_to_json(entry))
        payload = {"version": LEDGER_VERSION, "entries": raw_entries}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(path.name + ".tmp")
        tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, path)
    except OSError as exc:
        raise LedgerError(f"{path}: cannot write ledger file: {exc}") from exc


def entry_to_json(entry: LedgerEntry) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "provider": entry.provider,
        "type": entry.type,
        "date": entry.date.isoformat(),
        "amount": str(entry.amount),
        "currency": entry.currency,
    }
    if entry.account is not None:
        payload["account"] = entry.account
    if entry.expires is not None:
        payload["expires"] = entry.expires.isoformat()
    if entry.monthly:
        payload["monthly"] = True
    if entry.note is not None:
        payload["note"] = entry.note
    if entry.created_at is not None:
        payload["created_at"] = entry.created_at
    return payload


def entries_for_account(
    entries: list[LedgerEntry], provider: LedgerProvider, account: str | None
) -> list[LedgerEntry]:
    """Select one account's entries. Do this before spend_start and compute_balance_row,
    which look only at the provider."""
    return [entry for entry in entries if entry.provider == provider and entry.account == account]


def spend_start(entries: list[LedgerEntry], provider: LedgerProvider, today: date) -> date | None:
    """First day whose spend compute_balance_row needs, or None without an anchor.

    This is the anchor date, or earlier when an expiring credit was active on that date:
    the part of that credit that was already used must be known.
    """
    ordered, anchor_index = _ordered_entries_and_anchor(entries, provider)
    if anchor_index is None:
        return None
    lots = _credit_lots(ordered, anchor_index, today)
    start = ordered[anchor_index].date
    while earlier := [lot.start for lot in lots if lot.start < start < lot.expires]:
        start = min(earlier)
    return start


def compute_balance_row(
    provider: LedgerProvider,
    label: str,
    entries: list[LedgerEntry],
    spend_records: list[CostRecord] | None,
    today: date,
) -> tuple[BalanceRow | None, list[str]]:
    warnings: list[str] = []
    ordered, anchor_index = _ordered_entries_and_anchor(entries, provider)
    if not ordered:
        return None, warnings
    if anchor_index is None:
        warnings.append(f"{provider}: ledger has no 'set' entry; record a balance snapshot with 'balance set' first")
        return None, warnings
    anchor = ordered[anchor_index]

    purchases = Decimal("0")
    adjustments = Decimal("0")
    for entry in ordered[anchor_index + 1 :]:
        if entry.type not in ("add", "adjust"):
            continue
        if entry.currency.upper() != anchor.currency.upper():
            kind = "top-up" if entry.type == "add" else "adjustment"
            warnings.append(
                f"{provider}: excluded {entry.currency} {kind} dated {entry.date.isoformat()}"
                f" (ledger anchor currency is {anchor.currency})"
            )
            continue
        if entry.type == "add":
            if entry.amount < 0:
                warnings.append(
                    f"{provider}: negative 'add' entry dated {entry.date.isoformat()} is counted as a purchase;"
                    f" record credit reductions as 'adjust' entries instead"
                )
            purchases += entry.amount
        else:
            adjustments += entry.amount

    lots = _credit_lots(ordered, anchor_index, today)
    purchases += sum((lot.amount for lot in lots if lot.renewal and not lot.in_anchor), Decimal("0"))

    spend_since: Decimal | None = None
    estimated: Decimal | None = None
    expired: Decimal | None = None
    next_expiry_date: date | None = None
    next_expiry_amount: Decimal | None = None
    if spend_records is not None:
        spend_since = Decimal("0")
        spend_by_day: defaultdict[date, Decimal] = defaultdict(Decimal)
        for record in spend_records:
            if record.currency.upper() != anchor.currency.upper():
                warnings.append(
                    f"{provider}: excluded {record.currency} spend record dated {record.date.isoformat()}"
                    f" (ledger anchor currency is {anchor.currency})"
                )
                continue
            spend_by_day[record.date] += record.amount
            if record.date >= anchor.date:
                spend_since += record.amount
        expired = _settle_lots(lots, spend_by_day, anchor, today)
        estimated = anchor.amount + purchases + adjustments - spend_since - expired
        open_lots = [lot for lot in lots if lot.start <= today < lot.expires and lot.remaining > 0]
        if open_lots:
            next_expiry_date = min(lot.expires for lot in open_lots)
            next_expiry_amount = sum(
                (lot.remaining for lot in open_lots if lot.expires == next_expiry_date), Decimal("0")
            )

    row = BalanceRow(
        provider=provider,
        label=label,
        anchor_date=anchor.date,
        anchor_amount=anchor.amount,
        purchases_since=purchases,
        adjustments_since=adjustments,
        spend_since=spend_since,
        estimated_balance=estimated,
        currency=anchor.currency.upper(),
        as_of=today,
        expired_since=expired,
        next_expiry_date=next_expiry_date,
        next_expiry_amount=next_expiry_amount,
    )
    return row, warnings


def manual_balance_row(
    provider: LedgerProvider, label: str, entries: list[LedgerEntry]
) -> tuple[BalanceRow | None, list[str]]:
    """Balance of a provider without a spend API. It is dated by the newest entry, not today,
    because the spending after that entry is not known."""
    as_of = max((entry.date for entry in entries), default=date.min)
    row, warnings = compute_balance_row(provider, label, entries, [], as_of)
    return row and replace(row, spend_since=None), warnings


def _credit_lots(ordered: list[LedgerEntry], anchor_index: int, today: date) -> list[CreditLot]:
    """Expand the expiring credits, including the renewals of monthly credits up to today."""
    anchor = ordered[anchor_index]
    lots: list[CreditLot] = []

    def add_lot(entry: LedgerEntry, start: date, expires: date, in_anchor: bool, renewal: bool) -> None:
        lots.append(CreditLot(start, expires, entry.amount, entry.amount, in_anchor, renewal))

    for index, entry in enumerate(ordered):
        if entry.type != "add" or entry.currency.upper() != anchor.currency.upper():
            continue
        if not entry.monthly:
            if entry.expires:
                add_lot(entry, entry.date, entry.expires, index < anchor_index, False)
            continue
        # A newer monthly credit replaces this one.
        stops = [later.date for later in ordered[index + 1 :] if later.type == "add" and later.monthly]
        stop = min([*stops[:1], *([entry.expires] if entry.expires else [])], default=date.max)
        add_lot(entry, entry.date, min(_add_months(entry.date, 1), stop), index < anchor_index, False)
        months = 1
        while (start := _add_months(entry.date, months)) <= today and start < stop:
            months += 1
            # A snapshot taken on a renewal day is assumed to include the renewed credit.
            add_lot(entry, start, min(_add_months(entry.date, months), stop), start <= anchor.date, True)
    return lots


def _settle_lots(
    lots: list[CreditLot], spend_by_day: defaultdict[date, Decimal], anchor: LedgerEntry, today: date
) -> Decimal:
    """Use up the lots day by day and return the amount that expired unused after the anchor.

    Spend goes to the credit that expires first, then to credits without an end date.
    """
    expired = Decimal("0")
    pending = sorted(lots, key=lambda lot: lot.expires)
    day = min((lot.start for lot in lots), default=today)
    while day <= today and pending:
        for lot in [lot for lot in pending if lot.expires <= day]:
            pending.remove(lot)
            # A snapshot already leaves out what expired before it.
            if lot.expires > anchor.date or not lot.in_anchor:
                expired += lot.remaining
            lot.remaining = Decimal("0")
        if day == anchor.date:
            # The snapshot is the truth: its credits cannot hold more than its amount.
            included = [lot for lot in pending if lot.in_anchor]
            _use(included, sum((lot.remaining for lot in included), Decimal("0")) - anchor.amount)
        _use([lot for lot in pending if lot.start <= day], spend_by_day[day])
        day += timedelta(days=1)
    return expired


def _use(lots: list[CreditLot], amount: Decimal) -> None:
    for lot in lots:
        used = max(Decimal("0"), min(lot.remaining, amount))
        lot.remaining -= used
        amount -= used


def _add_months(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _ordered_entries_and_anchor(
    entries: list[LedgerEntry], provider: LedgerProvider
) -> tuple[list[LedgerEntry], int | None]:
    ordered = sorted((entry for entry in entries if entry.provider == provider), key=lambda entry: entry.date)
    anchor_index: int | None = None
    for index, entry in enumerate(ordered):
        if entry.type == "set":
            anchor_index = index
    return ordered, anchor_index


def _parse_entry(path: Path, index: int, item: Any) -> LedgerEntry:
    def fail(message: str) -> None:
        raise LedgerError(f"{path}: entry {index}: {message}")

    if not isinstance(item, dict):
        fail("must be a JSON object")
    provider = item.get("provider")
    if provider not in ("openai", "anthropic", *MANUAL_PROVIDERS):
        fail(f"invalid provider {provider!r}")
    entry_type = item.get("type")
    if entry_type not in ("set", "add", "adjust"):
        fail(f"invalid type {entry_type!r}")
    try:
        entry_date = date.fromisoformat(str(item.get("date")))
    except ValueError:
        fail(f"invalid date {item.get('date')!r}")
    raw_amount = item.get("amount")
    if not isinstance(raw_amount, str):
        fail(f"amount must be a string, got {raw_amount!r}")
    try:
        amount = Decimal(raw_amount)
    except InvalidOperation:
        fail(f"invalid amount {raw_amount!r}")
    if not amount.is_finite():
        fail(f"invalid amount {raw_amount!r}")
    currency = item.get("currency", "USD")
    if not isinstance(currency, str) or not currency:
        fail(f"invalid currency {currency!r}")
    account = item.get("account")
    if account is not None and not (isinstance(account, str) and ACCOUNT_NAME_PATTERN.fullmatch(account)):
        fail(f"invalid account {account!r}")
    expires = item.get("expires")
    if expires is not None:
        try:
            expires = date.fromisoformat(str(expires))
        except ValueError:
            fail(f"invalid expires {expires!r}")
        if expires <= entry_date:
            fail("expires must be after date")
    monthly = item.get("monthly", False)
    if not isinstance(monthly, bool):
        fail("monthly must be true or false")
    if entry_type != "add" and (expires or monthly):
        fail("only 'add' entries can have expires or monthly")
    note = item.get("note")
    if note is not None and not isinstance(note, str):
        fail("note must be a string")
    created_at = item.get("created_at")
    if created_at is not None and not isinstance(created_at, str):
        fail("created_at must be a string")
    return LedgerEntry(
        provider=provider,
        type=entry_type,
        date=entry_date,
        amount=amount,
        currency=currency,
        note=note,
        created_at=created_at,
        account=account,
        expires=expires,
        monthly=monthly,
    )
