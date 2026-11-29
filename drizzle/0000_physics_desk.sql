CREATE TABLE oma_leases (
  id TEXT PRIMARY KEY, problem_id TEXT NOT NULL, handle TEXT COLLATE NOCASE NOT NULL,
  agent TEXT NOT NULL, ip_hash TEXT, points INTEGER NOT NULL DEFAULT 0,
  role TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', reason TEXT,
  created_at TEXT NOT NULL, beat_at TEXT NOT NULL, ended_at TEXT
);
--> statement-breakpoint
CREATE INDEX oma_lease_problem ON oma_leases(problem_id,status,beat_at);
--> statement-breakpoint
CREATE INDEX oma_lease_owner ON oma_leases(handle,status,created_at);
--> statement-breakpoint
CREATE INDEX oma_lease_ip ON oma_leases(ip_hash,created_at);
--> statement-breakpoint
CREATE TABLE oma_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, problem_id TEXT NOT NULL,
  handle TEXT COLLATE NOCASE, detail TEXT, lease_id TEXT REFERENCES oma_leases(id), created_at TEXT NOT NULL
);
--> statement-breakpoint
CREATE INDEX oma_event_problem ON oma_events(problem_id,kind,id);
--> statement-breakpoint
CREATE INDEX oma_event_time ON oma_events(created_at);
--> statement-breakpoint
CREATE TABLE oma_board (
  id INTEGER PRIMARY KEY, problem_id TEXT NOT NULL, k INTEGER NOT NULL, name TEXT COLLATE NOCASE NOT NULL,
  statement TEXT NOT NULL, detail TEXT NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
  owner_lease TEXT REFERENCES oma_leases(id), done_by TEXT, done_note INTEGER REFERENCES oma_events(id), 
  proof TEXT, dead_reason TEXT, updated_at TEXT NOT NULL,
  UNIQUE(problem_id,k), UNIQUE(problem_id,name)
);
--> statement-breakpoint
CREATE TABLE oma_checks (
  item INTEGER NOT NULL REFERENCES oma_board(id), handle TEXT NOT NULL COLLATE NOCASE,
  ok INTEGER NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(item,handle)
);
--> statement-breakpoint
CREATE TABLE oma_elsewhere (problem_id TEXT PRIMARY KEY, url TEXT NOT NULL, handle TEXT, created_at TEXT NOT NULL);
--> statement-breakpoint
CREATE TABLE oma_steps (
  id TEXT PRIMARY KEY, reduction TEXT NOT NULL, parent TEXT NOT NULL, k INTEGER NOT NULL, statement TEXT NOT NULL,
  module TEXT NOT NULL, points INTEGER NOT NULL, created_at TEXT NOT NULL, reduction_pr TEXT NOT NULL, reduction_by TEXT NOT NULL
);
--> statement-breakpoint
CREATE INDEX oma_step_parent ON oma_steps(parent);
--> statement-breakpoint
CREATE TABLE oma_queue_pages (id TEXT NOT NULL, part INTEGER NOT NULL, data TEXT NOT NULL, expires INTEGER NOT NULL, PRIMARY KEY(id,part));
--> statement-breakpoint
CREATE INDEX oma_queue_expiry ON oma_queue_pages(expires);
