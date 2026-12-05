-- AI Investment Second Brain — SQLite schema. Every fact row points to data_sources (provenance).
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS data_sources (
  source_id      INTEGER PRIMARY KEY,
  source_type    TEXT NOT NULL,        -- nse_master, sme_master, sector_map, bhavcopy, index_prices, financials, document, trends, demo
  source_label   TEXT,                 -- where it came from, e.g. "NSE EQUITY_L.csv downloaded 2026-12-01"
  file_name      TEXT,
  file_sha256    TEXT UNIQUE,
  reporting_date TEXT,                 -- the date the data describes
  imported_at    TEXT NOT NULL,
  rows_read      INTEGER,
  rows_loaded    INTEGER,
  notes          TEXT
);

CREATE TABLE IF NOT EXISTS companies (
  company_id     INTEGER PRIMARY KEY,
  name           TEXT NOT NULL,
  current_symbol TEXT,
  current_isin   TEXT,
  segment        TEXT,                 -- MAIN | SME
  sector         TEXT,
  industry       TEXT,
  is_financial   INTEGER DEFAULT 0,
  status         TEXT DEFAULT 'active',-- active | inactive
  first_seen     TEXT,
  last_seen      TEXT,
  source_id      INTEGER REFERENCES data_sources(source_id)
);

CREATE TABLE IF NOT EXISTS securities (
  isin            TEXT PRIMARY KEY,
  company_id      INTEGER REFERENCES companies(company_id),
  symbol          TEXT,
  name            TEXT,
  series          TEXT,
  segment         TEXT,
  listing_date    TEXT,
  face_value      REAL,
  paid_up_value   REAL,
  market_lot      INTEGER,
  is_equity       INTEGER,
  exclusion_reason TEXT,
  status          TEXT,                -- active | inactive | superseded
  first_seen      TEXT,
  last_seen       TEXT,
  source_id       INTEGER REFERENCES data_sources(source_id)
);
CREATE INDEX IF NOT EXISTS ix_sec_symbol ON securities(symbol);

CREATE TABLE IF NOT EXISTS security_history (
  id          INTEGER PRIMARY KEY,
  isin        TEXT,
  company_id  INTEGER,
  symbol      TEXT,
  series      TEXT,
  name        TEXT,
  valid_from  TEXT,
  valid_to    TEXT,                    -- NULL = current
  source_id   INTEGER
);

CREATE TABLE IF NOT EXISTS security_events (
  id          INTEGER PRIMARY KEY,
  event_date  TEXT,
  event_type  TEXT,                    -- new_listing | symbol_change | isin_change | name_change | missing_from_master | reactivated | duplicate_symbol | duplicate_isin_in_file
  company_id  INTEGER,
  isin        TEXT,
  old_value   TEXT,
  new_value   TEXT,
  source_id   INTEGER
);

CREATE TABLE IF NOT EXISTS prices_daily (
  isin        TEXT,
  trade_date  TEXT,
  symbol      TEXT,
  series      TEXT,
  open REAL, high REAL, low REAL, close REAL, prev_close REAL,
  volume      REAL,
  turnover    REAL,
  source_id   INTEGER,
  PRIMARY KEY (isin, trade_date)
);
CREATE INDEX IF NOT EXISTS ix_price_date ON prices_daily(trade_date);

CREATE TABLE IF NOT EXISTS index_prices (
  index_name  TEXT,
  trade_date  TEXT,
  close       REAL,
  source_id   INTEGER,
  PRIMARY KEY (index_name, trade_date)
);

CREATE TABLE IF NOT EXISTS financial_results (
  id           INTEGER PRIMARY KEY,
  company_id   INTEGER NOT NULL REFERENCES companies(company_id),
  basis        TEXT NOT NULL,          -- consolidated | standalone (never mixed)
  period_type  TEXT NOT NULL,          -- annual | quarterly
  period_end   TEXT NOT NULL,
  fiscal_label TEXT,
  metric       TEXT NOT NULL,
  value        REAL,                   -- NULL = not reported / missing, never 0
  unit         TEXT,
  is_current   INTEGER DEFAULT 1,      -- 0 = superseded by a restatement or later import
  source_id    INTEGER REFERENCES data_sources(source_id),
  reported_on  TEXT,
  imported_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_fin_key ON financial_results(company_id, basis, period_type, period_end, metric, is_current);

CREATE TABLE IF NOT EXISTS restatements (
  id            INTEGER PRIMARY KEY,
  company_id    INTEGER, basis TEXT, period_type TEXT, period_end TEXT, metric TEXT,
  old_value     REAL, new_value REAL,
  old_source_id INTEGER, new_source_id INTEGER,
  detected_at   TEXT
);

CREATE TABLE IF NOT EXISTS financial_ratios (
  company_id     INTEGER, basis TEXT, period_type TEXT, period_end TEXT, fiscal_label TEXT,
  ratio          TEXT,
  value          REAL,
  missing_inputs TEXT,
  run_id         INTEGER,
  computed_at    TEXT,
  PRIMARY KEY (company_id, basis, period_type, period_end, ratio)
);

CREATE TABLE IF NOT EXISTS corporate_announcements (
  id         INTEGER PRIMARY KEY,
  company_id INTEGER, ann_date TEXT, category TEXT, subject TEXT, details TEXT,
  source_id  INTEGER
);

CREATE TABLE IF NOT EXISTS company_documents (
  doc_id       INTEGER PRIMARY KEY,
  company_id   INTEGER REFERENCES companies(company_id),
  doc_type     TEXT,                   -- annual_report | investor_presentation | earnings_call | announcement | board_outcome | other
  title        TEXT,
  doc_date     TEXT,
  fiscal_label TEXT,
  file_name    TEXT,
  file_sha256  TEXT UNIQUE,
  pages        INTEGER,
  source_id    INTEGER,
  imported_at  TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS document_chunks USING fts5(
  text, doc_id UNINDEXED, company_id UNINDEXED, page UNINDEXED, tokenize = 'porter unicode61'
);

CREATE TABLE IF NOT EXISTS management_plans (
  plan_id         INTEGER PRIMARY KEY,
  company_id      INTEGER,
  category        TEXT,                -- capex | capacity | expansion | acquisition | new_market | order_book | guidance | new_business | risk
  commitment      TEXT,
  amount          REAL,
  amount_unit     TEXT,
  capacity        TEXT,
  expected_period TEXT,                -- FY label, e.g. FY2028
  status          TEXT,                -- Pending | Due - verify | Completed | Not verified | Risk noted
  status_note     TEXT,
  doc_id          INTEGER,
  page            INTEGER,
  confidence      REAL,
  extracted_at    TEXT,
  UNIQUE (company_id, doc_id, page, commitment)
);

CREATE TABLE IF NOT EXISTS global_trends (
  trend_id            TEXT PRIMARY KEY,
  title               TEXT,
  industry            TEXT,
  direction           TEXT,
  description         TEXT,
  keywords            TEXT,            -- ; separated
  affected_industries TEXT,            -- ; separated
  impact_hint         TEXT,            -- positive | negative | mixed
  evidence            TEXT,
  source              TEXT,
  source_date         TEXT,
  confidence          REAL,
  source_id           INTEGER,
  imported_at         TEXT
);

CREATE TABLE IF NOT EXISTS trend_company_mapping (
  trend_id             TEXT,
  company_id           INTEGER,
  impact               TEXT,
  exposure_basis       TEXT,           -- sector | documents | sector+documents
  evidence             TEXT,
  confidence           REAL,
  est_financial_impact TEXT,
  mapped_at            TEXT,
  PRIMARY KEY (trend_id, company_id)
);

CREATE TABLE IF NOT EXISTS model_runs (
  run_id      INTEGER PRIMARY KEY,
  run_type    TEXT,
  version     TEXT,
  params_json TEXT,
  as_of       TEXT,
  started_at  TEXT,
  finished_at TEXT,
  status      TEXT,
  notes       TEXT
);

CREATE TABLE IF NOT EXISTS forecasts (
  id          INTEGER PRIMARY KEY,
  run_id      INTEGER, company_id INTEGER, basis TEXT, as_of TEXT,
  scenario    TEXT,                    -- bear | base | bull
  fiscal_year TEXT,                    -- e.g. FY2027
  metric      TEXT,
  value       REAL,
  value_type  TEXT,                    -- estimate (AI/model generated)
  created_at  TEXT
);

CREATE TABLE IF NOT EXISTS valuations (
  id              INTEGER PRIMARY KEY,
  run_id          INTEGER, company_id INTEGER, as_of TEXT,
  method          TEXT,                -- dcf_fcff | justified_pb | peer_pe | peer_ev_ebitda | peer_pb
  scenario        TEXT,
  value_per_share REAL,
  price           REAL,
  upside          REAL,
  details_json    TEXT,
  created_at      TEXT
);

CREATE TABLE IF NOT EXISTS investment_scores (
  id                INTEGER PRIMARY KEY,
  run_id            INTEGER, company_id INTEGER, as_of TEXT,
  financial_health  REAL, growth REAL, trends REAL, management REAL, valuation REAL, risk REAL,
  total             REAL,
  evidence_coverage REAL,
  classification    TEXT,
  labels            TEXT,
  price_at_score    REAL,
  created_at        TEXT
);

CREATE TABLE IF NOT EXISTS research_reports (
  id          INTEGER PRIMARY KEY,
  run_id      INTEGER, company_id INTEGER, as_of TEXT,
  report_json TEXT,
  file_path   TEXT,
  created_at  TEXT
);

CREATE TABLE IF NOT EXISTS research_conversations (
  id             INTEGER PRIMARY KEY,
  company_id     INTEGER,
  asked_at       TEXT,
  question       TEXT,
  answer         TEXT,
  citations_json TEXT,
  mode           TEXT                  -- llm | extractive
);

CREATE TABLE IF NOT EXISTS watchlist (
  company_id INTEGER PRIMARY KEY,
  added_on   TEXT,
  buy_price  REAL,
  quantity   REAL,
  notes      TEXT
);
