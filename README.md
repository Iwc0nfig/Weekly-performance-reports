# Weekly performance reports

A Python service that emails every employee of a car-rental company a weekly performance report, plus a small .NET console client to trigger it.

I built it at [Wheelsys](https://www.wheelsys.com) for the companies that use our rental software. Each week:

1. The KPIs (check-outs, check-ins, upsell revenue, upsell rental days, walk-ins, average check-out time) come from SQL Server procedures, as one pandas DataFrame.
2. Python decides who gets which report: a **user**, **manager** or **director** (manager of managers) email.
3. An LLM writes **only** two sections: *Observations* and *Recommendations*. Every name, date, number and table comes from the data.
4. The HTML email goes out through the Wheels Next email API, and each sent report is recorded back in the database. Next week's commentary can then follow up on it.

| User | Manager | Director (manager of managers) |
|---|---|---|
| ![User report](docs/user.png) | ![Manager report](docs/manager.png) | ![Director report](docs/director.png) |

*The screenshots use made-up data (`docs/render_samples.py`). The HTML is in [`docs/samples/html/`](docs/samples/html).*

## How it works

```
SQL Server procedure ──► DataFrame ──┬──► CSV (for people to inspect)
                                     └──► selection rules ──► LLM commentary ──► Jinja templates ──► Wheels Next API
                                                                                                          │
                                         record procedure ◄── Observations / Recommendations / tokens ◄───┘
```

| Module (`src/weekly_reports/`) | Role |
|---|---|
| `db.py` | Calls the data procedure, flattens its JSON `data` column into KPI columns, records each person's row |
| `selection.py` | Who gets a report: active users with activity, managers, managers of managers; team totals and % changes |
| `llm.py` | OpenAI-compatible chat call with a JSON schema; validates the reply and retries |
| `render.py` + `templates/` | Email HTML: KPI tiles, highlights, employee tables, logos; colors locked for dark-mode clients |
| `pipeline.py` | One run: CSV, reports, LLM, render, send, record. Pure, with every dependency injected |
| `wheels_api.py` | Email API client: short-lived token, refreshed on expiry; CC/BCC; delayed delivery |
| `logos.py`, `money.py` | Client logo checks and sizing; number/currency formatting |
| `service.py` | Wires the real DB, LLM and mailer for one tenant |
| `api.py`, `__main__.py` | FastAPI endpoint `POST /reports` and the CLI |

## Design choices

- **The LLM never produces a figure.** It gets the KPIs only so it can talk about them. The emails show values computed in Python, and the reply must match a JSON schema (`Observations` + 1-4 `Recommendations`), or it's retried.
- **One DataFrame** feeds both the CSV export and the emails, so they can't disagree. The CSV is never read back.
- **Who gets an email:**
  - Only active employees get one.
  - An employee whose five activity KPIs are all zero gets none (NULL counts as 0; % changes don't count).
  - Inactive employees still count in their manager's headcount.
- **Three report types:**
  - A manager gets team totals and a per-employee breakdown.
  - A manager of managers gets totals for everyone under them, their own direct reports, one row per team, then each team broken down.
- **Previous week:** a user's recorded commentary from last week goes back to the LLM, so it can follow up on its own recommendations.
- **Logos are linked, not embedded:** Gmail doesn't show `data:` images. The client logo is still downloaded once to check that it's an image and get its size. No valid logo means no logo, never a guess.
- **Currency** is one per tenant. When it's missing, the run is refused rather than guessed.
- **Safe test runs:** `email_to` redirects every email to one address, with a "test copy" banner naming the intended recipient. A redirected run never copies the table's CC/BCC, because those may be real people.
- **Every row gets recorded,** including people who got no email. Otherwise a leftover row would block next week's record.

## Data contract

The SQL procedures belong to the company database, so they aren't in this repo. The app expects these (names configurable in `config.toml [db]`):

- **`dbo.sproc_get_ai_data @tenantid, @email, @dev`**: one row per employee for the week. The columns are `userid`, `firstname`, `fullname`, `email`, `reportsto`, `CC`, `BCC`, `WorkingStation`, `datefrom`, `dateto`, last week's `pwcommentary`, `pwrecommendations`, `pwdatefrom`, `pwdateto`, and `data`. `data` is JSON with `IsActive`, the week dates, and for each KPI its value, `Previous<KPI>` and `<KPI>ChangePercent`.
- **`dbo.TenantDataTable`**: `LogoUrl`, `CompanyName`, `CurrencyCode` for the tenant.
- **`dbo.sproc_update_aiuserdatatable`**: `(tenant, user, seconds, tokens, observations, recommendations JSON)` records a sent report. Zeros and NULLs record "no email".

## Setup

Requirements: Python 3.12+, ODBC Driver 17 or 18 for SQL Server, an OpenAI-compatible LLM endpoint (llama.cpp in production), and Wheels Next API credentials.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
copy .env.example .env    # then fill in the credentials
```

- **`config.toml`** holds every operational value: server host/port, API and LLM URLs, the model, timeouts, database and procedure names, logo sizes, the output folder.
- **`.env`** holds only credentials and the SQL Server host (see `.env.example`). It's git-ignored.

## Running it

**API** (FastAPI, interactive docs at `/docs`):

```powershell
.venv\Scripts\python.exe -m weekly_reports.api
```

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8420/reports -ContentType application/json `
  -Body '{"tenant_id": 1234, "env": "dev", "email_to": "me@example.com", "users": 2, "managers": 1, "dry_run": true}'
```

| Field | Meaning |
|---|---|
| `tenant_id` | required |
| `env` | `dev` (default) or `prod`: picks the database |
| `email_to` | test redirect: every email goes here. Required for `dev`. |
| `cc`, `bcc` | one address each, copied on every email |
| `users`, `managers` | max reports of each kind, `0` = all |
| `dry_run` | render the HTML only: nothing is sent or recorded |
| `defer` | ISO 8601 delivery time (`2026-12-07T07:00:00Z`) |

It returns `{"counts": {...}, "outcomes": [{"kind", "employee_id", "name", "status", "detail"}]}`. Errors: 400 for a refused run, 404 for an unknown tenant, 422 for invalid input.

**CLI**, same options:

```powershell
.venv\Scripts\python.exe -m weekly_reports --tenant 1234 --to me@example.com --managers 1 --users 2 --dry-run
```

Each run writes `out/<tenant>/weekly_performance_<week>.csv` and `out/<tenant>/html/<user id>_<kind>.html`.

The API has no authentication. Run it only on a trusted internal network.

## Console client

`client/` is a .NET 9 console app for non-technical users: it calls `POST /reports` and prints the outcome of each report.

- **Double-click:** it asks for each value (tenant, redirect address, environment, CC/BCC, how many reports, delivery time, dry run), shows a summary, and sends only after `y`.
- **Command line:** `WeeklyReports.exe --tenant 1234 --to me@example.com --users 2 --managers 1 [--env dev|prod] [--defer "2026-12-07 09:00"] [--dry-run] [--url http://localhost:8420]`. `--defer` takes the PC's local time and sends it as UTC. `--help` lists every option.

Build it as one self-contained `WeeklyReports.exe`, which needs no .NET on the target PC:

```powershell
dotnet publish client -c Release -o client\publish
```

When a release is published, the prebuilt exe is on the Releases page.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest -q
```

126 tests, with no database, LLM or mail server needed: the DB connection, LLM and HTTP API are faked. They cover the selection rules, the LLM reply validation, rendering, the email API client (token refresh, CC/BCC, delayed delivery), the API and the CLI.

To regenerate the sample emails:

```powershell
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe docs\render_samples.py
```

## License

Source-available under the [Weekly-Reports Monetization-Restricted License 1.0](LICENSE). It's free for personal, educational, research and internal business use. Selling the software, or offering it as a paid hosted service, needs a separate commercial license. It's not an OSI-approved open-source license.
