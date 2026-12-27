import os

import pytest


@pytest.fixture(autouse=True)
def no_extra_accounts(monkeypatch):
    """Keep extra organizations of the real environment (fnox, .env) out of the tests."""
    for key in list(os.environ):
        if key.startswith(
            ("OPENAI_ADMIN_KEY_", "ANTHROPIC_ADMIN_KEY_", "OPENAI_ACCOUNT_LABEL_", "ANTHROPIC_ACCOUNT_LABEL_")
        ):
            monkeypatch.delenv(key)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_ACCOUNT_LABEL", raising=False)
