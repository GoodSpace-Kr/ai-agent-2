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
