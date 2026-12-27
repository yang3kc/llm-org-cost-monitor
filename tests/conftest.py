import os

import pytest


@pytest.fixture(autouse=True)
def no_extra_accounts(monkeypatch):
    """Keep extra organizations of the real environment (fnox, .env) out of the tests."""
    for key in list(os.environ):
        if key.startswith(
            (
                "OPENAI_ADMIN_KEY_",
                "ANTHROPIC_ADMIN_KEY_",
                "OPENAI_ACCOUNT_LABEL_",
                "ANTHROPIC_ACCOUNT_LABEL_",
                "TOGETHER_",
            )
        ):
            monkeypatch.delenv(key)
    for key in (
        "OPENROUTER_API_KEY", "OPENROUTER_ACCOUNT_LABEL", "XAI_MANAGEMENT_KEY", "XAI_TEAM_ID", "XAI_ACCOUNT_LABEL",
        "GEMINI_ACCOUNT_LABEL",
        "PERPLEXITY_ACCOUNT_LABEL",
    ):
        monkeypatch.delenv(key, raising=False)
