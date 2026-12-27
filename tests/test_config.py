from pathlib import Path

from llm_org_cost_monitor import config


def test_default_ledger_path(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.delenv("LLM_ORG_COST_LEDGER", raising=False)

    settings = config.load_settings()

    assert settings.ledger_path == config.DEFAULT_LEDGER_PATH
    assert settings.ledger_path == Path.home() / ".config" / "llm-org-cost-monitor" / "ledger.json"


def test_ledger_path_env_override_expands_home(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.setenv("LLM_ORG_COST_LEDGER", "~/custom/ledger.json")

    settings = config.load_settings()

    assert settings.ledger_path == Path.home() / "custom" / "ledger.json"


def test_extra_account_is_found_by_key_suffix(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.setenv("ANTHROPIC_ADMIN_KEY_EDU", "sk-ant-admin01-secret")
    monkeypatch.setenv("ANTHROPIC_ADMIN_KEY_EMPTY", "")

    accounts = config.load_settings().accounts

    assert [(account.provider, account.name) for account in accounts] == [
        ("openai", None),
        ("anthropic", None),
        ("anthropic", "edu"),
    ]
    assert accounts[2].label == "Anthropic Edu"
    assert accounts[2].key_env == "ANTHROPIC_ADMIN_KEY_EDU"
    assert "secret" not in repr(accounts)


def test_extra_account_label_override(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.setenv("ANTHROPIC_ADMIN_KEY_EDU", "sk-ant-admin01-secret")
    monkeypatch.setenv("ANTHROPIC_ACCOUNT_LABEL_EDU", "University")

    assert config.load_settings().accounts[2].label == "University"
