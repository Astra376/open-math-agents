ALTER TABLE observation_packets ADD COLUMN search_family TEXT NOT NULL DEFAULT '';
--> statement-breakpoint
ALTER TABLE observation_packets ADD COLUMN final_batch INTEGER NOT NULL DEFAULT 0;
--> statement-breakpoint
ALTER TABLE observation_packets ADD COLUMN provider_count INTEGER NOT NULL DEFAULT 0;
--> statement-breakpoint
ALTER TABLE observation_packets ADD COLUMN oldest_query INTEGER;
--> statement-breakpoint
ALTER TABLE observation_packets ADD COLUMN partial INTEGER NOT NULL DEFAULT 0;
--> statement-breakpoint
CREATE TABLE observation_world_runs (
  target TEXT NOT NULL, agent TEXT NOT NULL REFERENCES agents(id), run_id TEXT NOT NULL,
  terminal_packet TEXT NOT NULL REFERENCES observation_packets(id), batch_count INTEGER NOT NULL,
  provider_reports INTEGER NOT NULL, checked_at INTEGER NOT NULL, partial INTEGER NOT NULL,
  expires INTEGER NOT NULL, PRIMARY KEY(target,agent,run_id)
);
--> statement-breakpoint
CREATE INDEX observation_world_freshness ON observation_world_runs(target,checked_at DESC);
