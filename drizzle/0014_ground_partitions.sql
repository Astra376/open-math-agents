CREATE TABLE ground_checkpoints (
  target TEXT NOT NULL,
  version TEXT NOT NULL,
  sequence INTEGER NOT NULL,
  is_latest INTEGER NOT NULL DEFAULT 1,
  previous_cursor TEXT NOT NULL,
  cursor TEXT NOT NULL,
  previous_count INTEGER NOT NULL,
  examined INTEGER NOT NULL,
  screened INTEGER NOT NULL,
  leads INTEGER NOT NULL,
  insufficient INTEGER NOT NULL,
  unavailable INTEGER NOT NULL,
  exhausted INTEGER NOT NULL,
  expected_rows INTEGER NOT NULL,
  agent TEXT NOT NULL REFERENCES agents(id),
  digest TEXT NOT NULL,
  objects TEXT NOT NULL,
  archive_query TEXT NOT NULL,
  created INTEGER NOT NULL,
  PRIMARY KEY (target, version, sequence),
  UNIQUE (target, version, previous_cursor)
);
--> statement-breakpoint
CREATE INDEX ground_checkpoints_resume ON ground_checkpoints(version, exhausted, created DESC, target) WHERE is_latest=1;
--> statement-breakpoint
CREATE INDEX ground_checkpoints_finished ON ground_checkpoints(target, version) WHERE exhausted=1;
