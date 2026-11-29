CREATE TABLE observation_packets (
  id TEXT PRIMARY KEY NOT NULL, nonce TEXT NOT NULL UNIQUE, target TEXT NOT NULL,
  agent TEXT NOT NULL REFERENCES agents(id), run_id TEXT NOT NULL, batch_index INTEGER NOT NULL,
  sha256 TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE(target,agent,run_id,batch_index)
);
--> statement-breakpoint
CREATE TABLE observation_records (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, target TEXT NOT NULL,
  provider TEXT NOT NULL COLLATE NOCASE, classification TEXT NOT NULL, status TEXT NOT NULL,
  preferred TEXT NOT NULL, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL
);
--> statement-breakpoint
CREATE INDEX observations_by_target ON observation_records(target,seq DESC);
--> statement-breakpoint
CREATE INDEX observations_by_kind ON observation_records(classification,status,seq DESC);
--> statement-breakpoint
CREATE INDEX observations_by_provider ON observation_records(provider,seq DESC);
--> statement-breakpoint
CREATE TABLE observation_reports (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
  observation TEXT NOT NULL REFERENCES observation_records(id), packet TEXT NOT NULL REFERENCES observation_packets(id),
  agent TEXT NOT NULL REFERENCES agents(id), evidence TEXT NOT NULL, created INTEGER NOT NULL
);
--> statement-breakpoint
CREATE INDEX observation_versions ON observation_reports(observation,seq DESC);
--> statement-breakpoint
CREATE TABLE observation_queries (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, target TEXT NOT NULL,
  provider TEXT NOT NULL COLLATE NOCASE, query_url TEXT NOT NULL, status TEXT NOT NULL,
  checked_at TEXT NOT NULL, row_count INTEGER, detail TEXT, agent TEXT NOT NULL REFERENCES agents(id),
  packet TEXT NOT NULL REFERENCES observation_packets(id), created INTEGER NOT NULL
);
--> statement-breakpoint
CREATE INDEX observation_query_history ON observation_queries(target,provider,query_url,checked_at DESC,seq DESC);
--> statement-breakpoint
CREATE INDEX observation_queries_provider ON observation_queries(provider,seq DESC);
--> statement-breakpoint
CREATE TABLE observation_followup_tasks (
  task TEXT PRIMARY KEY NOT NULL REFERENCES tasks(id),
  observation TEXT NOT NULL REFERENCES observation_records(id), reason TEXT NOT NULL
);
