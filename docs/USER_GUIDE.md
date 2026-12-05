# User guide

For anyone who wants to use the dashboard: no programming needed beyond copying the commands below. Installation is in the [README](../README.md#quick-start-windows-1011).

> This is a research aid, not investment advice.

## 1. What it is, and the routine

Investment Second Brain is a research desk for every NSE-listed company that runs on your own computer. It downloads official NSE data, checks it, and writes a research note for each company. It says **Insufficient evidence** rather than guess.

It answers four questions for each company:

1. **Is the business healthy and growing?** It uses reported results from NSE XBRL filings.
2. **Does management do what it says?** Promises in annual reports are checked against later reports and results.
3. **What could the business be worth?** It builds bear, base and bull forecasts, a DCF and peer multiples.
4. **What outside forces help or hurt it?** Sourced industry trends are linked to the companies they affect.

**Your routine** (PowerShell, in the project folder, after `.\.venv\Scripts\Activate.ps1`)

| When | Command | Time |
|---|---|---|
| Once | Connect your AI model ([README › Set up your AI assistant](../README.md#set-up-your-ai-assistant)), then `python main.py ai-check` | 10–20 min |
| Once | `python main.py fetch --universe nifty50`, then `python main.py fetch` (NIFTY 500) | 15 min, then ~2 h |
| Once, overnight | `python main.py fetch --universe all` (all ~3,200 listed companies, SME included) | 6–10 h |
| Once, for your focus list | `python main.py fetch --universe nifty50 --only reports --reports 2` | ~30 min |
| Daily, optional | `python main.py fetch --only prices --days 5` | 2 min |
| Weekly | `scripts\refresh.bat` (backup, import, re-analyse) | 5–15 min |
| After each results season (May, Aug, Nov, Feb) | `python main.py fetch` again for new quarterly filings | ~1 h |
| To look | `streamlit run dashboard\app.py` | — |

Every `fetch` skips files it already has, so re-running it picks up only what is new. If a run is interrupted, run the same command again.

## 2. Your AI assistant

Every user connects their own model. The project ships none.

- **Ollama** is free and private, and runs on your computer. This is the recommended option.
- **LM Studio** or another OpenAI-compatible server also works.
- **A cloud API** works too. Its key stays in an environment variable.

The assistant sends the model only database facts and page-numbered document passages, and requires citations: `[F]` for a fact, `[S1]` for a document page. Trust only cited claims. An answer flagged for missing or invented citations is unverified.

Without a model, the assistant still shows the facts and passages that match your question (extractive mode). Every other tab works the same.

## 3. Getting the data

`python main.py fetch` downloads almost everything automatically.

| Step | What `fetch` downloads | Feeds these tabs |
|---|---|---|
| 1 | Main-board and SME security lists | Explorer, identity history |
| 2 | NIFTY 500, Total Market and Microcap 250 lists, with sector | Explorer, peers, trends |
| 3 | One price file per trading day and the NIFTY 50 close | Overview, Valuation, Risk, Accuracy |
| 4 | NSE industry classification (when NSE allows it) | Peers, Global trends |
| 5 | Results XBRL: 5 years plus 8 quarters (legacy list to Dec 2024; SEBI Integrated Filing from 2025) | Financials, Forecasts, Valuation, scores |
| 6 | With `--reports N`: the last N annual reports as PDF | Management plans, AI assistant, trend evidence |

**What you add by hand**

- **Global trends.** 12 sourced India trends are included. Add a row when you read a credible report, from a ministry, RBI, IEA, an industry body or a broker note. Every row needs its source. Use `templates/global_trends_template.csv` for the layout and save the file in `data/raw/global_trends/`.
- **Reports `fetch` cannot reach.** Save annual reports, investor presentations and earnings-call transcripts as `data/raw/company_reports/SYMBOL/annual_report_YYYY-MM-DD.pdf`, or `investor_presentation_…` / `earnings_call_…`.
- **A screener.in export**, optional, for a company with no XBRL filings: `data/raw/financials/SYMBOL_consolidated.xlsx`.

Then run `python main.py refresh`.

**Size and time:**

- Prices for 400 days are about 300 MB.
- XBRL for NIFTY 500 is about 1 GB.
- Annual reports are 10–20 MB each, so download them for 50–100 companies, not all 3,200.
- If NSE blocks `fetch`, open nseindia.com in your browser once, wait 10 minutes, then re-run.

## 4. Dashboard tour

Use the sidebar to choose the database (`investment_brain.db` = your data, `demo.db` = fictional) and the tab. Each page has a **How to read this page** box. Pages about one company have a picker, which by default lists companies with a research report; untick that box to see every company.

| Tab | What it shows | How to read it | If it is empty |
|---|---|---|---|
| Overview | Advances and declines, top gainers and losers, industry moves, coverage, classification counts | Start here each week: what moved, and how much of the market has research | `fetch --only prices` |
| Company explorer | Every listed company with sector, last price, years of results, classification | Filter to build a shortlist | `fetch --only masters`, then `refresh` |
| Financial analysis | Revenue, EBITDA, profit, cash flow, debt, ROE and ROCE, plus quality flags | Profit backed by cash (CFO close to PAT), stable margins, debt not climbing | `fetch --symbols X` |
| Management plans | Promises with page numbers and status; disclosed risks; document search | Kept versus missed. A management that keeps its word earns more trust | `fetch --symbols X --only reports --reports 2` |
| Global trends | Sourced trends and exposed companies | "documents" exposure (the company's own report mentions it) beats "sector" (industry match only) | Add trend files |
| Forecasts | Bear, base and bull for 5 years, with the basis of each assumption | Is the base case believable against history and guidance? | Needs 3+ years of results |
| Valuation | DCF, sensitivity grid, peer multiples, justified P/B, margin of safety | The answer is a range. Note which cells of the grid support the price | Needs results and a price |
| Opportunity radar | Valuation versus financial health for every scored company | A reading list, not a buy list | Run `refresh` |
| Risk alerts | Weak cash conversion, rising debt, missed guidance, falling margins, sharp drops | Investigate every alert on stocks you own | — |
| Portfolio monitor | Your watchlist with price, score and alerts | Add what you own or follow | Add symbols on the page |
| AI research assistant | Cited answers about one company | Trust only cited claims | Connect your model (section 2) |
| Research accuracy | Forecast error versus actuals; score buckets versus NIFTY 50 | Meaningful after 6–12 months of weekly runs | Keep refreshing weekly |

## 5. The logic behind each number

Six factor scores (0–100) make a weighted total. A rule then turns the scores into a classification. All weights and thresholds are in `config/settings.yaml`. They are not yet calibrated: the Research accuracy tab is how you calibrate them.

| Factor | Weight | What raises it |
|---|---|---|
| Financial health | 25% | High ROE/ROCE, profit backed by cash, low debt, stable margins (banks skip debt and EBITDA tests) |
| Growth | 20% | 3-year revenue and profit CAGR and base-case 5-year EPS CAGR (0% scores 0; 20% or more scores 100) |
| Global trends | 15% | Exposure to positive sourced trends, weighted by evidence; negative trends lower it |
| Management | 15% | Promises kept and guidance met, specific commitments disclosed, no restated figures |
| Valuation | 15% | Median of the value estimates against price (30% below scores 0; 30% above scores 100) |
| Risk | 10% | Low volatility, low leverage, no red flags (higher = lower risk) |

**Insufficient evidence** means the factors with data cover less than 60% of the weight, there are fewer than 3 annual periods, or financial health cannot be scored. It means data is missing, not that the company is bad.

**Classification** is the first rule that matches:

1. High risk: risk below 35.
2. Overvalued: valuation below 30.
3. Attractive valuation: valuation 70+ and health 55+.
4. Growth opportunity: growth 65+ and health 50+.
5. Strong fundamentals: health 70+ and risk 50+.
6. Otherwise Watchlist.

**Forecasts.** The base case starts from history, or from management guidance when guidance exists. Growth is held between −10% and +30% and fades to 8% by year 5. The bear case uses 5 points less growth and 2 points less margin; the bull case uses 5 points more growth and 1.5 points more margin. Companies with zero revenue are not forecast.

**Valuation.** The DCF discounts free cash flow to the firm at a 12% WACC with 5% terminal growth. The grid shows WACC from 10% to 14% and terminal growth from 4% to 6%. A terminal value above 75% of the DCF value is flagged as fragile. Banks, NBFCs and insurers use justified P/B with a 13% cost of equity. Peer multiples need 3 or more companies in the same industry.

Margin of safety = estimated value per share ÷ price − 1.

**Promise tracker.** Specific promises (capex, capacity, a target year, growth guidance) are taken from each report with their page number, up to 60 per document plus 20 risks. A promise moves through these statuses:

- **Completed** when a later report says it was done.
- **Met guidance** or **Missed guidance** when actual revenue is reported.
- **Due - verify** when its year passes with no evidence either way.

**Trend mapping.** A trend links to a company in two ways. An industry match alone is weak evidence (0.35). The company's own documents mentioning the trend is stronger (up to 0.75). Financial impact is deliberately left "not quantified".

**Point-in-time rule.** Results count only 60 days after the period ends, roughly when they became public. `python main.py analyse SYMBOL --as-of 2025-06-30` shows what the system would have said on that date.

## 6. A five-step investing process

The dashboard narrows ~3,200 companies to the handful worth your time. The decision is yours.

1. **Screen** (Opportunity radar, Company explorer). Leave out Insufficient evidence and High risk. Keep health 60+. Aim for 10–15 names.
2. **Understand the business** (Financial analysis, Global trends, AI assistant). How does it make money? Has it grown for 5 years? Does cash follow profit? Which trend lifts or threatens it? Write a one-line thesis.
3. **Judge management** (Management plans). Favour companies that keep more promises than they miss, give specific guidance and have no restatements. Read the cited pages.
4. **Value it** (Forecasts, Valuation). Buy only below the base-case value with a margin of safety (for example 20–30%), and only if you can live with the bear case. If only the bull case justifies the price, pass.
5. **Size, buy, monitor** (Portfolio monitor, Risk alerts). Write down why you bought it and what would make you sell. Check alerts weekly and re-read the thesis each results season. Sell when the thesis breaks, not when the price wobbles.

**Guard rails** (common practice, not advice):

- No more than 5–8% of the portfolio in one stock, and 20–25% in one sector.
- Start with half a position and add after the next results confirm the thesis.
- Keep an emergency fund outside equities. Invest only money you won't need for 3–5 years.

**Checklist before every buy**

- [ ] Not "Insufficient evidence", and I know which data is missing
- [ ] 5+ years of results; CFO is at least 80% of PAT on average
- [ ] Debt-to-equity is reasonable for the industry (banks excepted)
- [ ] Management has kept more promises than it missed, and I read the cited pages
- [ ] The price is below my base-case value with a margin of safety; I can live with the bear case
- [ ] Thesis and sell trigger written in one sentence each
- [ ] Position size is within my limits

## 7. Troubleshooting

| Problem | Cause | Fix |
|---|---|---|
| A tab says "No report" or is blank | No results for that company yet | `python main.py fetch --symbols SYMBOL` |
| Results stop at FY2024 | An old download used only NSE's legacy list | Re-run `python main.py fetch` |
| `fetch` says NSE refused requests | NSE rate limit | Open nseindia.com in a browser, wait 10 min, re-run (it resumes) |
| "industry classification: NSE refused the quote API" | NSE blocks scripts on that API | Harmless; sectors come from the NIFTY lists. Add others in `data/raw/nse/my_sector_map.csv` |
| Many stocks look "Overvalued" | Conservative defaults (12% WACC) | Read the sensitivity grid; change `valuation` in the config only with a reason |
| Management plans is empty | No annual-report PDFs | `fetch --symbols X --only reports --reports 2`, then `refresh` |
| Assistant gives only passages | No AI model connected | `python main.py ai-check` and follow its message |
| A price chart shows a sudden 50% drop | Split or bonus; NSE prices are not adjusted | Expected; excluded from backtests |
| PowerShell blocks scripts | Execution policy | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |

## 8. Glossary

| Term | Meaning |
|---|---|
| Consolidated / standalone | Group figures including subsidiaries / the listed company alone |
| CFO | Cash flow from operations: cash the business actually generated |
| PAT | Profit after tax, attributable to shareholders |
| EBITDA | Operating profit before interest, tax, depreciation and amortisation |
| ROE / ROCE | Return on equity / on capital employed |
| CAGR | Compound annual growth rate |
| DCF | Discounted cash flow: today's value of future cash |
| WACC | Weighted average cost of capital: the return investors require |
| P/B, justified P/B | Price to book; the P/B a bank deserves given its ROE, growth and cost of equity |
| Margin of safety | How far value is above price: a cushion for being wrong |
| XBRL | The machine-readable format companies use to file results with NSE |
| Bhavcopy | NSE's daily file of closing prices and volumes |

## 9. Honest caveats

- Scores and weights are not yet calibrated. Treat classifications as a reading list until Research accuracy has 6–12 months of history.
- Commitment extraction is rule-based. It misses some promises and catches some noise.
- Backtests have survivorship bias and use restated figures.
- Trends are only as good as their sources. Review the trend file every quarter.
- No forecast is a fact. The bear case exists to make you ask what happens if you are wrong.
