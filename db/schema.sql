CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS agent2;

-- 기업 자료는 수정할 때 새 profile_id와 당시 사용 가능했던 시각을 붙인다.
CREATE TABLE IF NOT EXISTS agent2.company_profiles (
    profile_id text PRIMARY KEY,
    ticker text NOT NULL,
    available_at timestamptz NOT NULL,
    body jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS agent2.company_relationships (
    relation_id text PRIMARY KEY,
    customer text NOT NULL,
    supplier text NOT NULL,
    topic text NOT NULL,
    available_at timestamptz NOT NULL,
    body jsonb NOT NULL,
    CHECK (customer <> supplier)
);

-- 기사 여러 건이 한 사건에 연결될 수 있다. body.source_ids에 출처 목록을 보관한다.
CREATE TABLE IF NOT EXISTS agent2.events (
    event_id text PRIMARY KEY,
    event_type text NOT NULL,
    available_at timestamptz NOT NULL,
    body jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS agent2_events_time ON agent2.events (available_at);

-- 문단의 원본은 기업 자료, 기업 관계, 사건 중 하나다.
CREATE TABLE IF NOT EXISTS agent2.document_chunks (
    doc_id text NOT NULL,
    model text NOT NULL,
    profile_id text REFERENCES agent2.company_profiles(profile_id),
    relation_id text REFERENCES agent2.company_relationships(relation_id),
    event_id text REFERENCES agent2.events(event_id),
    content text NOT NULL,
    embedding vector NOT NULL,
    PRIMARY KEY (doc_id, model),
    CHECK (num_nonnulls(profile_id, relation_id, event_id) = 1)
);

CREATE TABLE IF NOT EXISTS agent2.articles (
    batch_id text PRIMARY KEY,
    original jsonb NOT NULL,
    result jsonb NOT NULL,
    stored_at timestamptz NOT NULL DEFAULT now(),
    delivered_at timestamptz  -- Live projection complete, including older releases
);
CREATE INDEX IF NOT EXISTS pending_batches ON agent2.articles(stored_at) WHERE delivered_at IS NULL;
CREATE INDEX IF NOT EXISTS pending_live_batches ON agent2.articles(stored_at)
 WHERE delivered_at IS NULL AND coalesce(result->>'timeline','live')='live';

-- Preserve the existing Live observation contract across upgrades.
CREATE SCHEMA IF NOT EXISTS factor_api;
CREATE TABLE IF NOT EXISTS factor_api.batches (
 batch_id varchar(64) PRIMARY KEY, body text NOT NULL
);
CREATE TABLE IF NOT EXISTS factor_api.observations (
 batch_id varchar(64) REFERENCES factor_api.batches(batch_id),
 event_id varchar(160), ticker varchar(16), factor_id varchar(3),
 available_at timestamp with time zone NOT NULL, factor_value double precision,
 state varchar(20) NOT NULL, evidence text NOT NULL,
 PRIMARY KEY(batch_id,event_id,ticker,factor_id)
);
CREATE INDEX IF NOT EXISTS obs_lookup ON factor_api.observations(ticker,available_at);

CREATE TABLE IF NOT EXISTS agent2.financials(
 ticker text NOT NULL, available_at timestamptz NOT NULL, body jsonb NOT NULL,
 PRIMARY KEY(ticker,available_at)
);
-- Preserve any existing replay archive. Never replace a live version on collision.
DO $$
BEGIN
 IF to_regclass('agent2.backfill_financials') IS NOT NULL THEN
   INSERT INTO agent2.financials(ticker,available_at,body)
   SELECT ticker,available_at,body FROM agent2.backfill_financials
   ON CONFLICT DO NOTHING;
 END IF;
END $$;

CREATE TABLE IF NOT EXISTS agent2.daily_prices(
 ticker text NOT NULL, date date NOT NULL, available_at timestamptz NOT NULL,
 body jsonb NOT NULL, PRIMARY KEY(ticker,date,available_at)
);
CREATE TABLE IF NOT EXISTS agent2.minute_prices(
 ticker text NOT NULL, timestamp timestamptz NOT NULL, available_at timestamptz NOT NULL,
 body jsonb NOT NULL, PRIMARY KEY(ticker,timestamp,available_at),
 CHECK(available_at >= timestamp + interval '1 minute')
);
CREATE TABLE IF NOT EXISTS agent2.research_runs(
 run_id text PRIMARY KEY, recorded_at timestamptz DEFAULT now(), summary jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS agent2.daily_factors(
 run_id text REFERENCES agent2.research_runs, trade_date date NOT NULL, ticker text NOT NULL,
 cutoff_at timestamptz NOT NULL, features jsonb NOT NULL, PRIMARY KEY(run_id,trade_date,ticker)
);
CREATE TABLE IF NOT EXISTS agent2.research_events(
 run_id text REFERENCES agent2.research_runs, ticker text NOT NULL, event_id text NOT NULL,
 factor_id text NOT NULL, published_at timestamptz NOT NULL, available_at timestamptz NOT NULL,
 scored_at timestamptz NOT NULL, ready_at timestamptz NOT NULL,
 state text NOT NULL, factor_value double precision,
 PRIMARY KEY(run_id,ticker,event_id,factor_id)
);
CREATE TABLE IF NOT EXISTS agent2.reopen_predictions(
 run_id text REFERENCES agent2.research_runs, trade_date date NOT NULL, ticker text NOT NULL,
 horizon_min integer CHECK(horizon_min BETWEEN 1 AND 15), expected_return double precision, actual_return double precision,
 PRIMARY KEY(run_id,trade_date,ticker,horizon_min)
);
CREATE TABLE IF NOT EXISTS agent2.factor_weights(
 run_id text REFERENCES agent2.research_runs, trade_date date NOT NULL, factor_id text NOT NULL,
 model text NOT NULL, coefficient double precision NOT NULL, details jsonb NOT NULL,
 PRIMARY KEY(run_id,trade_date,factor_id,model)
);

-- Isolated replay ledger. No changes to articles, Live observations or production weights.
CREATE TABLE IF NOT EXISTS agent2.novelty_runs (
    run_id text PRIMARY KEY,
    timeline text NOT NULL CHECK (timeline IN ('live','backfill')),
    config jsonb NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);
CREATE TABLE IF NOT EXISTS agent2.event_groups (
    run_id text REFERENCES agent2.novelty_runs,
    group_id text NOT NULL,
    first_event_id text NOT NULL REFERENCES agent2.events,
    PRIMARY KEY (run_id, group_id)
);
-- A single article can revise one ticker/factor while repeating another.
CREATE TABLE IF NOT EXISTS agent2.novelty_decisions (
    run_id text NOT NULL REFERENCES agent2.novelty_runs,
    event_id text NOT NULL REFERENCES agent2.events,
    ticker text NOT NULL,
    factor_id text NOT NULL,
    group_id text,
    batch_id text NOT NULL REFERENCES agent2.articles,
    base_at timestamptz NOT NULL,
    ready_at timestamptz NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    facts_hash text NOT NULL,
    contract_ids text[] NOT NULL,
    subject text NOT NULL,
    related text[] NOT NULL,
    classification text NOT NULL CHECK (classification IN
        ('NEW','UPDATE','REVERSAL','REPEAT','STALE','UNRESOLVED')),
    decision jsonb NOT NULL,
    PRIMARY KEY (run_id,event_id,ticker,factor_id),
    FOREIGN KEY (run_id, group_id) REFERENCES agent2.event_groups,
    CHECK ((group_id IS NULL) = (classification='UNRESOLVED'))
);
CREATE INDEX IF NOT EXISTS novelty_candidates
 ON agent2.novelty_decisions(run_id,ticker,factor_id,ready_at DESC)
 WHERE classification IN ('NEW','UPDATE','REVERSAL');
CREATE INDEX IF NOT EXISTS novelty_group_history
 ON agent2.novelty_decisions(run_id,group_id,ticker,factor_id,ready_at DESC);
CREATE TABLE IF NOT EXISTS agent2.factor_deltas (
    run_id text NOT NULL,
    event_id text NOT NULL,
    ticker text NOT NULL,
    factor_id text NOT NULL,
    previous_event_id text,
    raw_score double precision NOT NULL CHECK(raw_score BETWEEN -1 AND 1),
    previous_state double precision CHECK(previous_state BETWEEN -1 AND 1),
    state_score double precision CHECK(state_score BETWEEN -1 AND 1),
    delta_score double precision CHECK(delta_score BETWEEN -2 AND 2),
    PRIMARY KEY (run_id,event_id,ticker,factor_id),
    FOREIGN KEY (run_id,event_id,ticker,factor_id) REFERENCES agent2.novelty_decisions,
    FOREIGN KEY (run_id,previous_event_id,ticker,factor_id)
        REFERENCES agent2.novelty_decisions(run_id,event_id,ticker,factor_id),
    CHECK ((state_score IS NULL) = (delta_score IS NULL))
);
