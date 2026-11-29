CREATE TABLE lens_results (
  id TEXT PRIMARY KEY, target TEXT NOT NULL, agent TEXT NOT NULL REFERENCES agents(id),
  evidence TEXT NOT NULL, reproduction_of TEXT REFERENCES lens_results(id), created INTEGER NOT NULL
);
--> statement-breakpoint
CREATE INDEX lens_results_target ON lens_results(target,created DESC);
--> statement-breakpoint
CREATE INDEX ground_checkpoint_time ON ground_checkpoints(created DESC);
