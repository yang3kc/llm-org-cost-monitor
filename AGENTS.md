# AGENTS.md

Guidance for AI agents working in this repository.

## What this is

`llm-org-cost-monitor` is a local Python 3.12 CLI that reports **organization-level**
costs from one or more OpenAI, Anthropic, and Together AI organizations. It reads the
providers' native org cost-report APIs — it does not estimate per-request or
per-model costs.

Installed commands: `llm-org-cost-monitor` (primary) and `llm-org-cost` (alias).
Both map to `llm_org_cost_monitor.cli:app`.

## Layout

```
src/llm_org_cost_monitor/
  cli.py         Typer app: `summary` and `doctor` commands plus the `balance` sub-app
                 (set/add/adjust/log/show), arg parsing, date resolution
  config.py      Loads settings from env / .env (python-dotenv), ledger path resolution
  dates.py       DateRange, period + CLI date-range parsing (mtd, last-7d, last-30d, --start/--end)
  ledger.py      Local prepaid-balance ledger: load/append entries, anchor selection,
                 compute_balance_row() estimate math, ledger format versioning
  models.py      CostRecord / SummaryRow / BalanceRow / ProviderStatus, GroupBy, summarize(), JSON serialization
  output.py      Rich table, JSON, and CSV renderers (cost summaries + balance rows)
  providers.py   OpenAICostClient + AnthropicCostClient + TogetherCostClient + OpenRouterClient + XAIClient (httpx), pagination, name mapping, errors
tests/           pytest suite, one file per module
```

## Environment

Uses `uv`. Common commands:

```bash
uv sync --dev                       # install deps (incl. dev)
uv run pytest                       # run tests
uv run llm-org-cost-monitor --help  # run the CLI locally
uv build                            # build sdist + wheel
```

Configuration is via environment variables (or a local `.env`):
`OPENAI_ADMIN_KEY`, `ANTHROPIC_ADMIN_KEY`, `OPENAI_ACCOUNT_LABEL`,
`ANTHROPIC_ACCOUNT_LABEL`. Only one provider key is required to use that provider.
A suffix adds an organization: `ANTHROPIC_ADMIN_KEY_EDU` and the optional
`ANTHROPIC_ACCOUNT_LABEL_EDU` define the account `edu`. `config.py` finds these variables.
The optional `TOGETHER_ADMIN_KEY` (an organization key, `tgo_v1_...`) adds Together AI.
The optional `OPENROUTER_API_KEY` adds the OpenRouter balance to `balance show`.
`XAI_MANAGEMENT_KEY` and `XAI_TEAM_ID` together add the xAI balance.
`LLM_ORG_COST_LEDGER` optionally overrides the balance ledger location
(default `~/.config/llm-org-cost-monitor/ledger.json`).

## Rules

- **Never commit `.env` or secrets.** `.env` is gitignored; keep it that way.
- **Never print full API keys.** Keys are admin-scoped and highly sensitive. The
  CLI intentionally does not accept keys as command-line flags (keeps them out of
  shell history / process listings). `doctor` reports only provider, label, auth
  status, and metadata counts. JSON output must not include request headers or keys.
- **Run `uv run pytest` before considering a change done.** Add/adjust tests in the
  matching `tests/test_<module>.py` when changing behavior.
- Keep provider-specific quirks documented in `README.md` in sync with code
  (e.g. Anthropic has no API-key attribution → `Unsupported/Unattributed`).
- Dates: `--start`/`--end` are inclusive calendar dates in the CLI; conversion to
  the providers' exclusive end timestamp happens internally (`dates.py`).
- **`balance set`/`add`/`adjust`/`log` must work without API keys.** Only `balance show`
  may construct provider clients. CLI tests for balance commands must point
  `LLM_ORG_COST_LEDGER` at a tmp path — the repo `.env` is loaded by
  `load_settings()`, and a forgotten override writes to the real ledger.
- Keep the "Balance tracking" accuracy caveats in `README.md` in sync with the
  estimate math in `ledger.py` (conservative anchor-day handling, USD only,
  taxes/fees invisible; credits and expiries are known only from the ledger).
- **Expiring credits** (`expires`, `monthly` on `add` entries) are settled per day in
  `ledger.py`. Fetch spend from `spend_start()`, not from the anchor date: a credit that was
  active at the anchor can have earlier spend.
- **Keep accounts separate.** `summarize()` groups by account label, and ledger entries carry
  an optional `account`. Select entries with `entries_for_account()` before calling
  `spend_start()` or `compute_balance_row()`, which filter by provider only.
- **Gemini and Perplexity are ledger-only** (`MANUAL_PROVIDERS`). They have no balance or spend API
  here, so `manual_balance_row()` dates the row by the newest ledger entry, not today. Do not add
  them to `COST_PROVIDERS`.
- **Ledger entry types are `set`, `add`, and `adjust`.** `set` is the anchor and must
  be >= 0, `add` must be > 0, `adjust` is signed and must be nonzero. Adding an entry
  type is a ledger format change: bump `LEDGER_VERSION`, extend
  `SUPPORTED_LEDGER_VERSIONS` so older files still load, and update the format notes
  in `README.md`.

## Provider API notes

- OpenAI: `GET /v1/organization/costs`, `bucket_width=1d`, Unix UTC timestamps,
  pagination via `next_page`, grouped by `project_id`, `api_key_id`, `line_item`.
- Anthropic: `GET /v1/organizations/cost_report`, RFC3339 UTC timestamps,
  pagination via `next_page`, grouped by `workspace_id` and `description`.
- Anthropic reports finalized days only and 400s on a range containing no complete day,
  with a misleading "ending date must be after starting date" message.
  `AnthropicCostClient.fetch_costs` clamps the range end to the current UTC date
  (`_utc_today()`) and skips the request when nothing is left. The cutoff must be UTC,
  not `date.today()` — the bucket boundaries are UTC midnight, so a local cutoff drops a
  finalized day west of UTC and still triggers the 400 east of it. Keep this in the
  client, not in `dates.py` — OpenAI does return intraday data and a shared clamp would
  discard it. Pass `today=` to make it testable.
- ID→name mapping is best-effort; on failure keep IDs and warn without leaking secrets.

- Anthropic rate-limits these endpoints per organization. On 2026-12-26 the limit was 90
  requests, with a wait of about 30 minutes after a 429. Each command uses one request for the
  workspace names and one per 31 days of costs, so do not repeat live runs in parallel.
- Together AI: `GET https://api.together.ai/v1/org/billing/usage`, one request per month, finished UTC
  days only, costs as USD decimal strings. The organization key gets a 403 for `/v1/projects`, so
  records have project IDs without names. Months before 2025-12 returned a 400 on 2026-12-27.
- OpenRouter: `GET /api/v1/credits` gives `total_credits` and `total_usage`. It is used only
  for `balance show` and `doctor`; it is not a cost provider and has no ledger entries.
- xAI: `https://management-api.x.ai/v1/billing/teams/{team_id}`, for the balance only. Amounts are
  US cents; purchases are negative. `prepaid/balance` excludes spending until xAI posts the month as
  a `SPEND` change (2026-12-10 for November), so `XAIClient.fetch_balance` subtracts unposted months.
  Months without usage have no `SPEND` change. Never call the write endpoints (`top-up`, API keys).

## Release

Tags matching `v*` trigger `.github/workflows/release.yml`, which tests, builds,
and publishes to PyPI via Trusted Publishing. Bump `version` in `pyproject.toml`
before tagging.
