from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from .models import LedgerProvider, ProviderName

DEFAULT_LEDGER_PATH = Path.home() / ".config" / "llm-org-cost-monitor" / "ledger.json"

COST_PROVIDERS: tuple[ProviderName, ...] = ("openai", "anthropic", "together")
OPTIONAL_PROVIDERS: tuple[ProviderName, ...] = ("together",)  # a missing key is not reported
PROVIDER_TITLES: dict[LedgerProvider, str] = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "together": "Together AI",
    "gemini": "Gemini",
    "perplexity": "Perplexity",
}


@dataclass(frozen=True)
class Account:
    """One provider organization. `name` is None for the provider's first organization."""

    provider: LedgerProvider
    name: str | None
    label: str
    admin_key: str | None = field(repr=False)

    @property
    def key_env(self) -> str:
        return _env_name(self.provider, "ADMIN_KEY", self.name)


@dataclass(frozen=True)
class Settings:
    accounts: tuple[Account, ...]
    ledger_path: Path
    openrouter_api_key: str | None = field(default=None, repr=False)
    openrouter_label: str = "OpenRouter"
    xai_management_key: str | None = field(default=None, repr=False)
    xai_team_id: str | None = None
    xai_label: str = "xAI"


def load_settings() -> Settings:
    load_dotenv()
    accounts: list[Account] = []
    for provider in COST_PROVIDERS:
        first = load_account(provider, None)
        if first.admin_key or provider not in OPTIONAL_PROVIDERS:
            accounts.append(first)
        prefix = _env_name(provider, "ADMIN_KEY", None) + "_"
        names = {key.removeprefix(prefix).lower() for key, value in os.environ.items() if key.startswith(prefix) and value}
        accounts.extend(load_account(provider, name) for name in sorted(names - {""}))
    ledger_override = os.getenv("LLM_ORG_COST_LEDGER")
    return Settings(
        accounts=tuple(accounts),
        ledger_path=Path(ledger_override).expanduser() if ledger_override else DEFAULT_LEDGER_PATH,
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY"),
        openrouter_label=os.getenv("OPENROUTER_ACCOUNT_LABEL") or "OpenRouter",
        xai_management_key=os.getenv("XAI_MANAGEMENT_KEY"),
        xai_team_id=os.getenv("XAI_TEAM_ID"),
        xai_label=os.getenv("XAI_ACCOUNT_LABEL") or "xAI",
    )


def load_account(provider: LedgerProvider, name: str | None) -> Account:
    default_label = PROVIDER_TITLES[provider]
    if name:
        default_label += " " + name.replace("_", " ").title()
    return Account(
        provider=provider,
        name=name,
        label=os.getenv(_env_name(provider, "ACCOUNT_LABEL", name)) or default_label,
        admin_key=os.getenv(_env_name(provider, "ADMIN_KEY", name)),
    )


def _env_name(provider: LedgerProvider, kind: str, name: str | None) -> str:
    return "_".join(part.upper() for part in (provider, kind, name) if part)
