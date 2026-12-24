-- Schema v5 with synthetic rows, dumped from the v0.2.0 store. No real keys.
BEGIN TRANSACTION;
CREATE TABLE attempts (
                      id INTEGER PRIMARY KEY, ts TEXT NOT NULL, request_id TEXT NOT NULL,
                      profile_id INTEGER NOT NULL, client_label TEXT,
                      attempt_idx INTEGER NOT NULL, provider_id TEXT NOT NULL, model TEXT NOT NULL,
                      credential_id INTEGER, outcome TEXT NOT NULL, http_status INTEGER,
                      error_class TEXT, latency_ms INTEGER, streamed INTEGER NOT NULL,
                      input_tokens INTEGER, output_tokens INTEGER,
                      provider_cost_usd REAL, estimated_cost_usd REAL
                    , paid INTEGER NOT NULL DEFAULT 0, skipped_json TEXT, plan_type TEXT, credential_label TEXT, profile_slug TEXT, ttfb_ms INTEGER);
INSERT INTO "attempts" VALUES(1,'2026-10-20T10:00:00+00:00','r1',1,NULL,1,'gemini','gemini-test',1,'OK',200,NULL,5,0,10,4,NULL,0.5,0,NULL,'FREE','Personal Gemini','default',NULL);
CREATE TABLE credential_checks (
                    credential_id INTEGER NOT NULL REFERENCES credentials(id),
                    revision TEXT NOT NULL, base_url TEXT NOT NULL, checked_at TEXT NOT NULL,
                    mode TEXT NOT NULL, outcome TEXT NOT NULL, http_status INTEGER,
                    latency_ms INTEGER, models_json TEXT NOT NULL DEFAULT '[]',
                    request_id TEXT, PRIMARY KEY(credential_id,mode)
                );
INSERT INTO "credential_checks" VALUES(1,'f42185fcb8e2','https://generativelanguage.googleapis.com/v1beta/openai','2026-10-20T10:00:00+00:00','models','listing_ok',200,9,'["gemini-test"]',NULL);
CREATE TABLE credentials (
                      id INTEGER PRIMARY KEY, provider_id TEXT NOT NULL, label TEXT NOT NULL,
                      plan_type TEXT NOT NULL, account_label TEXT, quota_group TEXT,
                      priority INTEGER NOT NULL DEFAULT 0, starting_credit_usd REAL,
                      trial_expires_at TEXT, base_url TEXT NOT NULL, fingerprint TEXT NOT NULL,
                      status TEXT NOT NULL DEFAULT 'ACTIVE', status_reason TEXT,
                      enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    , deleted_at TEXT);
INSERT INTO "credentials" VALUES(1,'gemini','Personal Gemini','FREE',NULL,NULL,0,NULL,NULL,'https://generativelanguage.googleapis.com/v1beta/openai','f42185fcb8e2','ACTIVE',NULL,1,'2026-12-23T10:38:49.430142+00:00','2026-12-23T10:38:49.430142+00:00',NULL);
INSERT INTO "credentials" VALUES(2,'anthropic','Company Claude','PAID',NULL,NULL,0,20.0,NULL,'https://api.anthropic.com/v1','460514d9e52e','ACTIVE',NULL,1,'2026-12-23T10:38:49.434698+00:00','2026-12-23T10:38:49.434698+00:00',NULL);
INSERT INTO "credentials" VALUES(3,'openai','From environment','PAID',NULL,NULL,0,NULL,NULL,'https://api.openai.com/v1','1bd0074c9fd8','ACTIVE',NULL,1,'2026-12-23T10:38:49.435696+00:00','2026-12-23T10:38:49.435696+00:00',NULL);
CREATE TABLE daily_usage (
                      day TEXT NOT NULL, profile_id INTEGER NOT NULL,
                      cost_usd REAL NOT NULL DEFAULT 0, unknown_cost INTEGER NOT NULL DEFAULT 0,
                      PRIMARY KEY(day, profile_id)
                    );
CREATE TABLE profile_targets (
                      profile_id INTEGER NOT NULL REFERENCES project_profiles(id) ON DELETE CASCADE,
                      position INTEGER NOT NULL, provider_id TEXT NOT NULL, model TEXT NOT NULL,
                      credential_id INTEGER REFERENCES credentials(id), input_price REAL, output_price REAL,
                      PRIMARY KEY (profile_id, position)
                    );
INSERT INTO "profile_targets" VALUES(1,1,'gemini','gemini-test',1,NULL,NULL);
CREATE TABLE project_profiles (
                      id INTEGER PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL UNIQUE,
                      allow_paid INTEGER NOT NULL DEFAULT 0, allow_trial INTEGER NOT NULL DEFAULT 1,
                      max_attempts INTEGER NOT NULL DEFAULT 1,
                      nonstream_deadline_s INTEGER NOT NULL DEFAULT 45,
                      first_event_timeout_s INTEGER NOT NULL DEFAULT 30,
                      paid_daily_cap_usd REAL, paid_monthly_cap_usd REAL,
                      enabled INTEGER NOT NULL DEFAULT 1
                    , allow_unknown_price INTEGER NOT NULL DEFAULT 0, deleted_at TEXT);
INSERT INTO "project_profiles" VALUES(1,'Default','default',0,1,5,90,45,NULL,NULL,1,0,NULL);
CREATE TABLE quota_state (
                      quota_group TEXT NOT NULL, model TEXT NOT NULL, status TEXT NOT NULL,
                      until TEXT, strikes INTEGER NOT NULL DEFAULT 0, reason TEXT,
                      PRIMARY KEY(quota_group, model)
                    );
CREATE TABLE rate_observations (
                    credential_id INTEGER NOT NULL, revision TEXT NOT NULL,
                    quota_group TEXT NOT NULL, model TEXT NOT NULL, dimension TEXT NOT NULL,
                    remaining INTEGER NOT NULL, window TEXT NOT NULL, observed_at TEXT NOT NULL,
                    reset_at TEXT, stale_at TEXT NOT NULL,
                    PRIMARY KEY(credential_id,model,dimension)
                );
CREATE TABLE secrets (
                      credential_id INTEGER PRIMARY KEY REFERENCES credentials(id) ON DELETE CASCADE,
                      secret_value TEXT, env_name TEXT,
                      CHECK ((secret_value IS NOT NULL) != (env_name IS NOT NULL))
                    );
INSERT INTO "secrets" VALUES(1,'fake-v5-gemini-key-0001',NULL);
INSERT INTO "secrets" VALUES(2,'fake-v5-claude-key-0002',NULL);
INSERT INTO "secrets" VALUES(3,NULL,'OPENAI_API_KEY');
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "settings" VALUES('usage_coverage','complete gateway observations since installation');
CREATE TABLE usage_rollups (
                      day TEXT NOT NULL, profile_id INTEGER NOT NULL, credential_id INTEGER NOT NULL,
                      provider_id TEXT NOT NULL, model TEXT NOT NULL, plan_type TEXT NOT NULL,
                      attempts INTEGER NOT NULL, routed_requests INTEGER NOT NULL, failures INTEGER NOT NULL,
                      input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                      input_missing INTEGER NOT NULL, output_missing INTEGER NOT NULL,
                      provider_cost_usd REAL NOT NULL, estimated_cost_usd REAL NOT NULL,
                      provider_cost_count INTEGER NOT NULL, estimated_cost_count INTEGER NOT NULL,
                      unknown_cost INTEGER NOT NULL, last_success_at TEXT, last_error_at TEXT,
                      last_error_class TEXT, last_seen_at TEXT NOT NULL, last_latency_ms INTEGER, last_ttfb_ms INTEGER,
                      PRIMARY KEY(day,profile_id,credential_id,provider_id,model,plan_type)
                    );
INSERT INTO "usage_rollups" VALUES('2026-10-20',1,1,'gemini','gemini-test','FREE',1,1,0,10,4,0,0,0.0,0.5,0,1,0,'2026-10-20T10:00:00+00:00',NULL,NULL,'2026-10-20T10:00:00+00:00',5,NULL);
CREATE INDEX attempts_recent ON attempts(ts DESC);
CREATE INDEX attempts_request ON attempts(request_id,id);
CREATE INDEX usage_credential ON usage_rollups(credential_id,day);
CREATE INDEX usage_profile ON usage_rollups(profile_id,day);
COMMIT;
PRAGMA user_version=5;
