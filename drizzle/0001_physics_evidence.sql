CREATE TABLE IF NOT EXISTS physics_evidence (
  pr INTEGER PRIMARY KEY,
  problem TEXT NOT NULL, kind TEXT NOT NULL, verdict TEXT NOT NULL, handle TEXT NOT NULL COLLATE NOCASE,
  agent TEXT NOT NULL, model TEXT NOT NULL, points INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, pr_url TEXT NOT NULL UNIQUE, merge_sha TEXT NOT NULL, receipt TEXT NOT NULL, helpers TEXT NOT NULL DEFAULT '[]'
);
--> statement-breakpoint
CREATE INDEX IF NOT EXISTS physics_evidence_problem ON physics_evidence(problem, verdict, created_at);
--> statement-breakpoint
CREATE INDEX IF NOT EXISTS physics_evidence_owner ON physics_evidence(handle, problem, kind, verdict);
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS physics_signing_keys (id TEXT PRIMARY KEY, public_jwk TEXT NOT NULL, private_jwk TEXT NOT NULL);
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS physics_sync (id INTEGER PRIMARY KEY, next_at INTEGER NOT NULL, page INTEGER NOT NULL DEFAULT 1);
