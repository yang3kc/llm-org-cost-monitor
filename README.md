# llm-org-cost-monitor

Local Python 3.12 CLI for checking organization-level costs across OpenAI, Anthropic, and Together AI organizations. It supports more than one organization per provider. It can also show the balance of an OpenRouter account and an xAI team, and Gemini and Perplexity balances that you record by hand.

The primary installed command is `llm-org-cost-monitor`. The shorter `llm-org-cost` command is also provided as a compatibility alias. The project name includes `org` because it reads provider organization cost reports rather than estimating individual request or model costs.

## Setup

```bash
uv sync --dev
cp .env.example .env
```

Fill `.env` with local admin keys:

```dotenv
OPENAI_ADMIN_KEY=...
ANTHROPIC_ADMIN_KEY=...
OPENAI_ACCOUNT_LABEL=OpenAI
ANTHROPIC_ACCOUNT_LABEL=Anthropic
```

`.env` is ignored by git and must not be committed.

## Configuration

The CLI reads configuration from environment variables. For local use, you can either export variables in your shell or put them in a `.env` file in the directory where you run the command.

```bash
export OPENAI_ADMIN_KEY=...
export ANTHROPIC_ADMIN_KEY=...
export OPENAI_ACCOUNT_LABEL=OpenAI
export ANTHROPIC_ACCOUNT_LABEL=Anthropic
export LLM_ORG_COST_LEDGER=~/.config/llm-org-cost-monitor/ledger.json
```

```dotenv
OPENAI_ADMIN_KEY=...
ANTHROPIC_ADMIN_KEY=...
OPENAI_ACCOUNT_LABEL=OpenAI
ANTHROPIC_ACCOUNT_LABEL=Anthropic
LLM_ORG_COST_LEDGER=~/.config/llm-org-cost-monitor/ledger.json
```

Only one provider key is required if you only want reports for that provider. The account label variables are optional and default to `OpenAI` and `Anthropic`. `LLM_ORG_COST_LEDGER` is optional and overrides the balance ledger location, which defaults to `~/.config/llm-org-cost-monitor/ledger.json`.

### More than one organization per provider

To add an organization, set another admin key with a suffix. The suffix is the name of the account:

```dotenv
ANTHROPIC_ADMIN_KEY_EDU=...
ANTHROPIC_ACCOUNT_LABEL_EDU=Anthropic Edu
```

- The CLI finds every nonempty `OPENAI_ADMIN_KEY_<NAME>` and `ANTHROPIC_ADMIN_KEY_<NAME>` variable.
- The label is optional. The default is the provider name plus the suffix, such as `Anthropic Edu`. Give each account a different label, because reports separate accounts by label.
- `--provider anthropic` includes all Anthropic organizations.
- Each organization keeps its own rows in every grouping, even when two organizations have a workspace with the same name. The table shows an `Account` column when a provider has more than one account in the result. JSON and CSV output always have an `account` field.
- If one organization fails, the CLI prints an error with its label to stderr and still reports the others.

The CLI does not accept API keys as command-line flags. This keeps secrets out of shell history, terminal scrollback, and process listings.

## Usage

Local development:

```bash
uv run llm-org-cost-monitor doctor
uvx --from . llm-org-cost-monitor doctor
```

After the package is published to PyPI:

```bash
uvx llm-org-cost-monitor doctor
uvx llm-org-cost-monitor summary --period mtd
```

Installed command examples:

```bash
llm-org-cost-monitor doctor
llm-org-cost-monitor summary --period mtd
llm-org-cost-monitor summary --period mtd --provider openai
llm-org-cost-monitor summary --period mtd --provider anthropic
llm-org-cost-monitor summary --period mtd --group project-workspace
llm-org-cost-monitor summary --period mtd --group api-key
llm-org-cost-monitor summary --period mtd --group day-project-workspace
llm-org-cost-monitor summary --period last-7d --format json
llm-org-cost-monitor summary --start 2026-07-01 --end 2026-07-05 --group line-item --format csv
```

`--start` and `--end` are calendar dates. The end date is inclusive for the CLI and converted to the provider APIs' exclusive end timestamp.

Use `--provider openai` or `--provider anthropic` to fetch and show only one provider. The default is `--provider all`.

Supported summary groups:

- `provider`
- `project`
- `workspace`
- `line-item`
- `day`
- `project-workspace`
- `api-key`
- `day-project-workspace`

With `provider`, an organization that was checked and has no costs gets a `$0.00` row. It gets no row when its request was skipped or failed, or when the provider returned a warning.

`project-workspace` combines the two provider-native ownership views: OpenAI costs are grouped by project and Anthropic costs are grouped by workspace. `api-key` groups OpenAI costs by `api_key_id`; Anthropic rows are reported as `Unsupported/Unattributed` because Anthropic cost reports do not currently expose API key attribution. `day-project-workspace` applies the combined project/workspace view per day.

Supported output formats:

- `table`
- `json`
- `csv`

## Balance tracking

### OpenRouter

OpenRouter reports its balance through its API, so it needs no ledger. Set `OPENROUTER_API_KEY`, and `balance show` adds a row with the credits bought minus the credits used. `OPENROUTER_ACCOUNT_LABEL` is optional.

- The key must be allowed to read the account balance: an account-level management key, or a key created by the account owner. A key with a small spending limit is enough, because the request is free.
- The ledger columns of this row are empty (`null` in JSON).
- Credit grants that OpenRouter reports separately are not included.
- Only the balance is supported. `summary` does not include OpenRouter spending.

### xAI

xAI also reports its prepaid balance, so it needs no ledger. Set `XAI_MANAGEMENT_KEY` and `XAI_TEAM_ID`, and `balance show` adds a row. `XAI_ACCOUNT_LABEL` is optional.

- The key must be a management key from the xAI console, not a normal API key. A management key can also manage API keys and buy credits, so give it the smallest permissions that work.
- xAI posts the spending of a month about 10 days into the next month. The CLI subtracts the spending that is not posted yet: `prepaidCreditsUsed` of the invoice preview for its billing month, and the usage report for the other month around a month change. The usage report can differ from the invoice by a small amount.
- The balance is never below zero, because xAI invoices spending above the prepaid credits.
- Only the balance is supported. `summary` does not include xAI spending.

### Gemini

Google has no documented API for the prepaid Gemini balance, so record it once a month from the Google Cloud statement:

```bash
llm-org-cost-monitor balance set gemini 86.01 --date 2026-11-30 --note "November statement"
```

- Google shows credit as a negative number. An ending balance of `-$86.01` is recorded as `86.01`.
- Use the last day of the statement as the date. `balance show` prints the date of the newest entry under "As Of", because it does not know the spending after that date.
- A top-up between two statements can be recorded with `balance add gemini`. The next `balance set` replaces it.
- No key is needed. `GEMINI_ACCOUNT_LABEL` is optional. `summary` and `doctor` do not include Gemini.

### Perplexity

Perplexity shows the API balance only on the billing page of its console, so record it by hand, like Gemini:

```bash
llm-org-cost-monitor balance set perplexity 52.74 --note "billing page"
```

Without the balance, record each paid invoice with `balance add` and the spending with a negative `balance adjust`, after a `balance set` for the starting balance. `PERPLEXITY_ACCOUNT_LABEL` is optional.

### OpenAI, Anthropic, and Together AI

These providers do not expose the prepaid credit balance via API, so the CLI keeps a locally maintained ledger that you update when you buy credits. The `balance` commands never require API keys except `balance show`, which fetches spend.

```bash
llm-org-cost-monitor balance set openai 120.00 --date 2026-07-01 --note "after top-up"
llm-org-cost-monitor balance add openai 25.00
llm-org-cost-monitor balance add anthropic 500.00 --expires 2027-11-01
llm-org-cost-monitor balance add anthropic 100.00 --date 2026-12-14 --monthly
llm-org-cost-monitor balance adjust --date 2026-07-31 --note "credits expired" -- openai -13.73
llm-org-cost-monitor balance log
llm-org-cost-monitor balance show
llm-org-cost-monitor balance show --provider anthropic --format json
```

- `balance set` records a balance snapshot (the anchor) copied from the provider console.
- `balance add` records a credit: a purchase, or a free credit such as a monthly plan credit. The amount must be positive. See "Expiring and monthly credits" for `--expires` and `--monthly`.
- `balance adjust` records a credit change the cost APIs cannot see, such as a refund. The amount is signed and must be nonzero: negative removes credit, positive adds it.
- `balance log` lists ledger entries; `balance show` estimates current balances.

For an additional organization, pass its account name with `--account`. Without this option, the entry belongs to the first organization of the provider:

```bash
llm-org-cost-monitor balance set anthropic 50.00 --account edu
```

`balance show` estimates each organization separately. It prints a warning when the ledger has an account without an admin key.

### Expiring and monthly credits

Some credits expire, such as the monthly API credits of a Claude Max or Team plan. Record the credit once, and `balance show` calculates the unused part from the daily spend:

- `--expires YYYY-MM-DD` gives one credit an end date.
- `--monthly` renews the credit every month on the day of its `--date`. The unused part expires at each renewal. A day that a month does not have moves to the last day of that month.
- If the amount or the day changes, record the new credit with `--monthly`. It replaces the older monthly credit of that account from its date.
- If the credit ends, add an `"expires"` date to its ledger entry by hand. There is no renewal on or after that date.

`balance show` adds the renewals to the purchases, subtracts the expired amounts, and reports the amount and date of the next expiry. How it counts:

- Spend uses the credit that expires first. Credits without an end date are used last.
- A credit stops at the start of its expiry day. Spend on that day counts against the next credit.
- A `balance set` includes the credits recorded before it, and a renewal on the same day. Monthly credits continue after a `balance set`.
- Renewals are assumed, because the provider APIs do not report credits. Check the console if a renewal can fail.
- Do not also record the expiry of such a credit with `balance adjust`. It would be subtracted twice.

Because a negative amount looks like a command-line option, pass `--` before the arguments:

```bash
llm-org-cost-monitor balance adjust --note "credits expired" -- openai -13.73
```

The estimate is computed as:

```text
estimated balance = latest "set" amount
                  + "add" amounts recorded after that "set"
                  + "adjust" amounts recorded after that "set"   (signed)
                  + renewals of monthly credits after that "set"
                  - API-reported spend from the "set" date through today
                  - unused credits that expired after that "set"
```

Entries are ordered by date; entries sharing a date keep file order. `add` and `adjust` entries dated before the latest `set` are ignored because the snapshot already reflects them.

The ledger lives at `~/.config/llm-org-cost-monitor/ledger.json` by default (override with `LLM_ORG_COST_LEDGER`). Amounts are stored as strings so they round-trip exactly:

```json
{
  "version": 3,
  "entries": [
    {
      "provider": "openai",
      "type": "set",
      "date": "2026-07-01",
      "amount": "120.00",
      "currency": "USD",
      "note": "after top-up",
      "created_at": "2026-07-01T15:04:05Z"
    },
    {
      "provider": "openai",
      "type": "adjust",
      "date": "2026-07-31",
      "amount": "-13.73",
      "currency": "USD",
      "note": "credits expired",
      "created_at": "2026-07-31T15:04:05Z"
    }
  ]
}
```

Ledger format version 2 added the `adjust` entry type. Version 3 added the optional `account` key, which names an additional organization; an entry without it belongs to the first organization. Version 3 also added the optional `expires` date and `monthly` flag for `add` entries. This tool reads versions 1 to 3 and writes version 3. An older ledger is upgraded in place the next time an entry is appended, after which older builds of the tool will refuse to read it. Older builds also refuse a ledger with a provider that they do not know, such as `gemini` or `perplexity`.

Hand-editing the file is supported; unknown entry keys are preserved. The CLI enforces the sign rules above, but the loader deliberately does not, so a hand-edited file can hold entries the CLI would refuse to write. Record credit reductions as `adjust` entries: a negative `add` still loads and still produces the right total, but it is reported under purchases rather than adjustments, and `balance show` warns when it finds one.

Accuracy caveats:

- The estimate is deliberately conservative: spend on the anchor date itself is subtracted in full, even spend that occurred before you took the snapshot, so the estimate can be slightly lower than reality on and near the anchor date.
- In the other direction, providers report spend with some lag, so the most recent usage may not be counted yet; intraday estimates can run slightly high until reporting catches up.
- Provider cost APIs report usage costs only. Taxes, fees, and other invoice adjustments are not included.
- Credits and expiries are invisible to the cost APIs. Record promotional credits with `balance add`, with `--expires` or `--monthly` if they expire. If you did not record an expiry date, record the expired amount with `balance adjust`.
- Only USD is supported; spend records in other currencies are excluded with a warning.
- Re-run `balance set` with the console balance after each top-up. This keeps the estimate anchored to reality and keeps the spend lookback short — Anthropic's cost report pages 31 days per request, so a months-old anchor makes `balance show` slower.

## Provider APIs

OpenAI uses `GET /v1/organization/costs` with `bucket_width=1d`, Unix UTC timestamps, pagination via `next_page`, and grouping by `project_id`, `api_key_id`, and `line_item`.

Anthropic uses `GET /v1/organizations/cost_report` with RFC3339 UTC timestamps, pagination via `next_page`, and grouping by `workspace_id` and `description`.

Anthropic reports finalized days only. It discards the in-progress day from a requested range, and if that leaves nothing it returns `400 Invalid date range: ending date must be after starting date` even when the end is after the start. The tool therefore clamps the Anthropic range end to the current **UTC** date and skips the request entirely when no complete day remains, reporting a warning instead of an error. Completeness is judged at UTC midnight because the bucket boundaries are UTC-aligned; using the machine's local date would drop an already finalized day west of UTC and still trigger the 400 east of it. This affects any range starting today, including `--period mtd` on the first of a month and `balance show` with an anchor recorded today.

Together AI uses `GET /v1/org/billing/usage` with `granularity=day`, one request per month, and pagination via `next_cursor`. It needs an organization key (`tgo_v1_...`) in `TOGETHER_ADMIN_KEY`; the provider is optional, so a missing key is not reported.

- It reports finished UTC days only.
- An organization key cannot read project names, so `project` and `project-workspace` show project IDs.
- On 2026-12-27 it returned data back to 2025-12 and a `400` for older months. Record a new `balance set` at least once a year.
- The balance estimate subtracts all reported costs, including usage paid by free credit. Enter the full credit balance with `balance set`.

OpenAI does return intraday data, so the clamp is applied only to Anthropic rather than to the shared date range.

The tool best-effort maps OpenAI project IDs and Anthropic workspace IDs to names. If mapping fails, it keeps IDs and prints a warning without exposing secrets.

Official references:

- OpenAI costs API: https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/costs
- OpenAI admin API auth: https://developers.openai.com/api/docs/guides/admin-apis
- Anthropic Usage and Cost API: https://platform.claude.com/docs/en/manage-claude/usage-cost-api
- Anthropic Admin API: https://platform.claude.com/docs/en/api/admin
- Together AI organization billing usage: https://docs.together.ai/reference/org-billing-usage

## Security

- Keys are read from `.env` with `python-dotenv`.
- Full keys are never printed.
- `doctor` reports provider, label, auth status, and metadata counts only.
- JSON output preserves provider amount fields under `raw_amount`, but does not include request headers or keys.
- The balance ledger is a plain local JSON file. It contains financial amounts but no secrets, and it is never sent anywhere.

## Development

```bash
uv sync --dev
uv run pytest
uv run llm-org-cost-monitor --help
uv run llm-org-cost --help
uvx --from . llm-org-cost-monitor --help
uv build
```

## Release

Releases are published by GitHub Actions when a version tag matching `v*` is pushed. The workflow installs uv, syncs locked development dependencies, runs the test suite, builds the source and wheel distributions, and publishes to PyPI with Trusted Publishing.

Before the first release, configure PyPI Trusted Publishing for:

```text
Repository owner: yang3kc
Repository name: llm-org-cost-monitor
Workflow filename: release.yml
Environment name: <blank>
```
