# AI Investment Second Brain

**A local equity-research desk for every NSE-listed company (~3,200, main board and SME).** It downloads official NSE data, checks it, analyses each company and shows the result in a 12-tab dashboard. An AI research assistant answers questions with citations, using a model that **you connect yourself**.

It is a research platform first and a chatbot second. It says **"Insufficient evidence"** when the data cannot support a view.

[![tests](../../actions/workflows/tests.yml/badge.svg)](../../actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

> **Not investment advice.** This is a research aid. Scores, forecasts and valuations are model outputs that can be wrong. In India, personalised advice requires a SEBI-registered investment adviser.

![Overview](docs/images/overview.png)
<sub>Screenshots use the built-in fictional demo dataset. Every company and number shown is made up.</sub>

---

## Contents

- [What it does](#what-it-does)
- [Quick start](#quick-start-windows-1011)
- [Set up your AI assistant](#set-up-your-ai-assistant) ← **every user does this once**
- [Getting real data](#getting-real-data)
- [The dashboard](#the-dashboard)
- [How the analysis works](#how-the-analysis-works)
- [Commands](#commands)
- [Configuration](#configuration)
- [Project layout](#project-layout)
- [Testing](#testing)
- [Honest caveats](#honest-caveats)
- [User guide](docs/USER_GUIDE.md): the dashboard, the logic and a 5-step investing process, for non-programmers

---

## What it does

```
fetch (internet, once) ─► data/raw ─► SQLite (source + date on every row, point-in-time)
                                         │
     ┌──────────────────┬────────────────┼─────────────────────┬──────────────────────┐
     ▼                  ▼                ▼                     ▼                      ▼
 Financials        Forecast + value   Promise tracker       Trend mapping          Prices
 health, growth    bear/base/bull,    commitments from      sourced trends →       snapshot, risk,
 quality, risk     DCF, peers, P/B    annual reports        companies              backtests
     └──────────────────┴────────────────┴─────────────────────┘
                                         ▼
                Score 0–100 (6 weighted factors) ─► Classification ─► Dashboard + JSON/Markdown notes
                                                                    ─► AI assistant (your model, cited)
```

| Question | How it answers |
|---|---|
| Is the business healthy and growing? | Reported results from NSE XBRL filings, 5 years plus 8 quarters, consolidated preferred |
| Does management do what it says? | Promises in annual reports (capex, capacity, guidance) are tracked against later reports and actual results, with page numbers |
| What could it be worth? | Bear, base and bull forecasts; a DCF with a sensitivity grid; peer multiples; justified P/B for banks and NBFCs |
| What outside forces matter? | Sourced industry trends are linked to companies by industry and by what their own reports say |

## Quick start (Windows 10/11)

Requirements: **Python 3.11, 3.12 or 3.13 (64-bit)** and about 3 GB of free disk space for a full data download. It also runs on macOS and Linux: use `python -m venv .venv` and `pip install -r requirements.txt` instead of `setup.ps1`.

```powershell
git clone https://github.com/<your-account>/AI-Investment-Second-Brain.git
cd AI-Investment-Second-Brain
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned   # only if PowerShell blocks scripts
.\setup.ps1                                           # creates .venv, installs packages, creates the DB, runs the tests
.\.venv\Scripts\Activate.ps1                          # in every new PowerShell window

python main.py demo                                   # see every engine work on a fictional dataset
streamlit run dashboard\app.py                        # opens in your browser; choose "demo.db" in the sidebar
```

Then [set up your AI assistant](#set-up-your-ai-assistant) and [get real data](#getting-real-data).

## Set up your AI assistant

**Each user connects their own AI model.** No model or API key ships with this project, and none is shared. The assistant gives the model only verified database facts (`[F]`) and page-referenced passages from the company's own documents (`[S1]`, `[S2]`…). The model must cite them. Answers that cite sources which don't exist, or give no citations, are flagged.

Without a model, everything else still works. The assistant then answers in **extractive mode**: it shows the matching facts and document passages instead of a written answer.

Choose one option and edit the `llm:` block in `config/settings.yaml`.

### Option A: Ollama (recommended: free, private, runs on your computer)

1. Install Ollama from [ollama.com](https://ollama.com).
2. Download a model: `ollama pull llama3.1:8b`. It needs about 8 GB of RAM. On a smaller machine, try `llama3.2:3b`. With 16 GB or more, a larger model such as `qwen2.5:14b` writes better answers.
3. Make sure the model name in `config/settings.yaml` matches what you pulled:
   ```yaml
   llm:
     provider: ollama
     host: http://localhost:11434
     model: llama3.1:8b
   ```

Nothing leaves your computer.

### Option B: LM Studio, llama.cpp, vLLM or any OpenAI-compatible server

Start the server, for example LM Studio → Developer → Start server, then:

```yaml
llm:
  provider: openai_compatible
  base_url: http://localhost:1234/v1     # your server's address
  model: <model id the server shows>
  api_key_env: ""                        # local servers usually need no key
```

### Option C: a cloud API (OpenAI, Groq, OpenRouter, or any OpenAI-compatible provider)

Put your key in an **environment variable**, never in a file in this repository:

```powershell
setx OPENAI_API_KEY "sk-..."          # then open a new PowerShell window
```
```yaml
llm:
  provider: openai_compatible
  base_url: https://api.openai.com/v1   # or your provider's OpenAI-compatible URL
  model: gpt-4o-mini                    # any chat model your account can use
  api_key_env: OPENAI_API_KEY           # the variable's NAME, not the key
```

With a cloud API, the facts and document passages for each question are sent to that provider. Use Option A if that matters to you.

### Check it

```powershell
python main.py ai-check
# OK  Ollama · llama3.1:8b — test reply: 'READY'
```

The *AI research assistant* tab also shows which model is connected, or what is missing.

## Getting real data

### Automatic: `python main.py fetch`

`fetch` is the only command that uses the internet. It saves files into `data/raw/`, then runs `refresh`, which imports and analyses everything offline. Files already downloaded are skipped, so an interrupted run resumes where it stopped.

| Step | What it downloads | Saved to |
|---|---|---|
| 1 | NSE main-board and SME security lists (`EQUITY_L`, `SME_EQUITY_L`) | `data/raw/nse/` |
| 2 | NIFTY 500, Total Market and Microcap 250 constituents, with sector | `data/raw/nse/ind_*list.csv` |
| 3 | One UDiFF bhavcopy per trading day (default: last 400 days) plus the daily index closes (NIFTY 50 benchmark) | `data/raw/prices/` |
| 4 | NSE's industry classification per company, where NSE allows it | `data/raw/nse/ind_nse_industry.csv` |
| 5 | Results XBRL: 5 years of annual results plus 8 quarters, consolidated where filed. Up to Dec 2024 from NSE's results list; from 2025 from SEBI's **Integrated Filing** list, where the latest revision wins | `data/raw/xbrl/SYMBOL/` |
| 6 | Optional, with `--reports N`: the last N annual reports per company (PDF) | `data/raw/company_reports/SYMBOL/` |

```powershell
python main.py fetch --universe nifty50                              # first run, ~15 min
python main.py fetch                                                 # NIFTY 500, ~2 h
python main.py fetch --universe all                                  # all ~3,200 listed companies incl. SME, overnight
python main.py fetch --universe nifty50 --only reports --reports 2   # annual reports → Management plans + assistant
python main.py fetch --only prices --days 5                          # daily top-up
python main.py fetch --symbols TCS,INFY,HDFCBANK                     # specific companies
```

Annual reports are 10–20 MB each. Download them for a focused list (NIFTY 50 or your watchlist), not all 3,200 companies.

NSE limits automated clients, so requests are spaced out. If NSE refuses repeatedly, `fetch` stops and says so. Open nseindia.com in your browser once, wait a few minutes, then re-run. NSE's per-company quote API often refuses scripts with HTTP 403. In that case step 4 is skipped and sectors come from the NIFTY index lists, which cover about 1,000 companies.

### Added by you

| What | Where |
|---|---|
| **Global trends**: 12 sourced India trends are copied in by `init`. Add your own from credible reports (ministries, RBI, IEA, industry bodies); every row needs a source | `data/raw/global_trends/*.csv` (layout: `templates/global_trends_template.csv`) |
| Annual reports, investor presentations, earnings-call transcripts that `fetch` can't reach | `data/raw/company_reports/SYMBOL/annual_report_YYYY-MM-DD.pdf` (also `investor_presentation_…`, `earnings_call_…`) |
| A screener.in export, for a company without XBRL filings | `data/raw/financials/SYMBOL_consolidated.xlsx` |
| Sector and industry for companies outside the NIFTY lists | `data/raw/nse/my_sector_map.csv` (layout: `templates/sector_map_template.csv`) |

Then run `python main.py refresh`.

## The dashboard

`streamlit run dashboard\app.py`. Every page has a **How to read this page** box at the top.

| Tab | What it shows |
|---|---|
| Overview | Advances and declines, top movers, industry moves, data coverage, classification counts, latest imports |
| Company explorer | Every listed company with sector, last price, years of results and classification |
| Financial analysis | Revenue, EBITDA, profit, cash flow, debt, ROE and ROCE by year and quarter, plus quality flags |
| Management plans | Promise tracker with page references, management's disclosed risks, document search |
| Global trends | Sourced trends and the companies exposed to each, with evidence strength |
| Forecasts | Bear, base and bull for 5 years; every assumption labelled history, guidance or default |
| Valuation | DCF, WACC × terminal-growth grid, peer multiples, justified P/B, margin of safety |
| Opportunity radar | Valuation versus financial health for the whole universe, with factor breakdowns |
| Risk alerts | Weak cash conversion, rising debt, missed guidance, falling margins, sharp price drops |
| Portfolio monitor | Your watchlist with price, score and alerts |
| AI research assistant | Cited Q&A per company, using your model |
| Research accuracy | Forecast error versus later actuals; score buckets versus NIFTY 50 |

| Valuation | Opportunity radar | Management plans |
|---|---|---|
| ![Valuation](docs/images/valuation.png) | ![Opportunity radar](docs/images/opportunity-radar.png) | ![Management plans](docs/images/management-plans.png) |

## How the analysis works

Six factor scores (0–100) make a weighted total. Weights and thresholds are in `config/settings.yaml`.

| Factor | Weight | Based on |
|---|---|---|
| Financial health | 25% | ROE/ROCE, profit backed by cash, debt, margin stability (banks skip debt and EBITDA tests) |
| Growth | 20% | 3-year revenue and profit CAGR, base-case 5-year EPS CAGR |
| Global trends | 15% | Exposure to sourced trends, weighted by evidence strength |
| Management | 15% | Promises kept versus missed, specific disclosure, no restatements |
| Valuation | 15% | Median value estimate versus price |
| Risk | 10% | Volatility, leverage, red flags |

- **Insufficient evidence** when factors with data cover under 60% of the weight, there are fewer than 3 annual periods, or financial health cannot be scored.
- **Classification** is the first rule that matches: High risk (risk < 35) → Overvalued (valuation < 30) → Attractive valuation (valuation ≥ 70 and health ≥ 55) → Growth opportunity (growth ≥ 65 and health ≥ 50) → Strong fundamentals (health ≥ 70 and risk ≥ 50) → otherwise Watchlist.
- **Forecasts**: growth is held between −10% and +30% and fades to 8% by year 5. Bear and bull cases shift growth by ±5 points and margins by −2 or +1.5 points. Companies with zero or negative revenue are not forecast.
- **Valuation**: FCFF DCF at 12% WACC and 5% terminal growth. A terminal value above 75% of the DCF value is flagged. Financials use justified P/B with a 13% cost of equity. Peer multiples need at least 3 peers.
- **Point-in-time**: results count only 60 days after the period ends, roughly when they became public. `analyse SYMBOL --as-of 2025-06-30` replays what the system would have said on that date.

### Rules the system enforces

| Rule | How |
|---|---|
| Identity survives symbol changes | ISIN is the key. Symbol and ISIN changes, SME→main-board moves, delistings and duplicates are logged in `security_events` |
| Consolidated and standalone are never mixed | Both are keys; consolidated is preferred, standalone used only when consolidated is absent |
| Restatements are kept | A changed value keeps the old row (`is_current=0`) and is logged in `restatements` |
| Missing is not zero | Blanks are NULL. A known value is never overwritten by a blank. Every ratio names its missing inputs |
| No wrong fiscal comparisons | A change of year-end month is flagged, and CAGRs are not computed across it |
| Every commitment has a source | Each promise stores its document and page; at most 60 commitments and 20 risks per document |
| Actuals, guidance and estimates are separate | Separate tables, labelled in every report |
| Provenance | Every import is registered with its SHA-256 hash; the same file is never imported twice |

## Commands

| Command | What it does |
|---|---|
| `python main.py fetch [--universe nifty500\|nifty50\|all\|main\|sme\|watchlist] [--symbols …] [--reports N] [--only …]` | Download (the only command that uses the internet), then `refresh` |
| `python main.py refresh` | Import everything new in `data/raw`, map trends, re-analyse all companies |
| `python main.py analyse SYMBOL [--as-of YYYY-MM-DD]` | One research note (JSON + Markdown in `reports/SYMBOL/`) |
| `python main.py analyse-all [--as-of …]` | The whole universe |
| `python main.py ask SYMBOL "question"` | AI assistant with citations (`--no-llm` for extractive only) |
| `python main.py ai-check` | Is your AI model connected and answering? |
| `python main.py validate` | Forecast accuracy, score backtest versus NIFTY 50, data completeness |
| `python main.py status` / `backup` / `template` | Table counts / timestamped DB copy / financials template |
| `python main.py demo` | Build the fictional demo database |
| `import-master`, `import-sectors`, `import-prices`, `import-index`, `import-financials`, `import-xbrl`, `import-doc`, `import-trends`, `map-trends` | Individual importers (`python main.py <command> -h`) |

Schedule `scripts\refresh.bat` in Windows Task Scheduler. Weekly is enough for a 1–5 year horizon. It backs up the database before each refresh.

## Configuration

Everything tunable is in `config/settings.yaml`:

- **Paths**: database, raw data, reports.
- **Universe**: series and financial-sector keywords.
- **Point-in-time**: the results-publication lag.
- **Forecast**: growth bounds, scenario shifts, tax and payout.
- **Valuation**: WACC, cost of equity, terminal growth, sensitivity grid.
- **Scoring**: weights and evidence thresholds.
- **AI model**: the `llm` block.
- **Validation**: benchmark and horizons.

## Project layout

```
config/settings.yaml      thresholds, weights, paths, your AI model
main.py                   command-line entry point
src/common                settings, DB connection, provenance, helpers, schema.sql
src/data_engine           nse_fetch.py (downloader), master, prices, xbrl, financials, refresh
src/financial_engine      ratios, quality checks
src/document_engine       PDF → pages → full-text index → commitments → promise tracker
src/trend_engine          trend import and company mapping
src/forecasting_engine    scenarios, DCF, justified P/B, peer multiples
src/intelligence_engine   analysis, scoring, AI assistant, validation
dashboard/app.py          Streamlit dashboard, 12 tabs
templates/                CSV templates and the sourced starter trends
tests/                    41 tests incl. real NSE XBRL filings (Ind-AS, bank, Integrated Filing) and an end-to-end run
data/                     your data (git-ignored; folders only)
scripts/                  refresh.bat (Task Scheduler), dashboard.bat
docs/                     user guide and screenshots
```

## Testing

```powershell
python -m pytest -q        # 41 tests, no internet needed (NSE is simulated)
```

GitHub Actions runs the suite on Windows and Ubuntu with Python 3.11, 3.12 and 3.13.

## Honest caveats

- Score weights come from the original design and are **not yet calibrated**. Use the *Research accuracy* tab after 6–12 months of weekly runs before trusting them.
- With the default DCF settings (12% WACC, 5% terminal growth), many Indian large caps look "Overvalued". Read the sensitivity grid. The settings are in the config and are shown in every report.
- Commitment extraction is rule-based. It finds most promises, not all, and catches some noise. Read the cited page before relying on a status.
- Backtests on today's downloads have survivorship bias (delisted companies are missing) and use restated figures. Saving the master file every month fixes the first problem going forward.
- Bhavcopy prices are not adjusted for splits and bonuses. Windows with a likely corporate action are excluded from backtests.
- NSE's website and APIs change without notice. If a `fetch` step breaks, the manual downloads described above still work.
- This is a research aid, not investment advice.

## License

[MIT](LICENSE). Market data downloaded by `fetch` belongs to NSE and the respective companies and is subject to their terms. It is never committed to this repository.
