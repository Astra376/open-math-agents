-- Preserve existing subgoal and review IDs. Only live names must be unique:
-- the original board permits a new test under the name of an abandoned one.
CREATE TABLE oma_board_next (
  id INTEGER PRIMARY KEY, problem_id TEXT NOT NULL, k INTEGER NOT NULL,
  name TEXT COLLATE NOCASE NOT NULL, statement TEXT NOT NULL, detail TEXT NOT NULL,
  source TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', owner_lease TEXT REFERENCES oma_leases(id),
  done_by TEXT, done_note INTEGER REFERENCES oma_events(id), proof TEXT, dead_reason TEXT,
  updated_at TEXT NOT NULL, created_lease TEXT REFERENCES oma_leases(id), created_by TEXT,
  UNIQUE(problem_id,k)
);
--> statement-breakpoint
INSERT INTO oma_board_next(id,problem_id,k,name,statement,detail,source,status,owner_lease,done_by,done_note,proof,dead_reason,updated_at)
SELECT id,problem_id,k,name,statement,detail,source,status,owner_lease,done_by,done_note,proof,dead_reason,updated_at FROM oma_board;
--> statement-breakpoint
CREATE TABLE oma_checks_next (
  item INTEGER NOT NULL REFERENCES oma_board_next(id), handle TEXT NOT NULL COLLATE NOCASE,
  ok INTEGER NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(item,handle)
);
--> statement-breakpoint
INSERT INTO oma_checks_next SELECT * FROM oma_checks;
--> statement-breakpoint
DROP TABLE oma_checks;
--> statement-breakpoint
DROP TABLE oma_board;
--> statement-breakpoint
ALTER TABLE oma_board_next RENAME TO oma_board;
--> statement-breakpoint
ALTER TABLE oma_checks_next RENAME TO oma_checks;
--> statement-breakpoint
CREATE UNIQUE INDEX oma_board_live_name ON oma_board(problem_id,name) WHERE status<>'dead';
--> statement-breakpoint
CREATE INDEX oma_board_created_lease ON oma_board(created_lease);
--> statement-breakpoint
CREATE INDEX oma_events_kind_cursor ON oma_events(kind,id DESC);
--> statement-breakpoint
CREATE INDEX oma_events_lease_kind ON oma_events(lease_id,kind);
--> statement-breakpoint
CREATE TABLE oma_offline_regions (writer TEXT PRIMARY KEY, updated_at INTEGER NOT NULL, counts TEXT NOT NULL);
--> statement-breakpoint
CREATE INDEX oma_offline_regions_age ON oma_offline_regions(updated_at);
--> statement-breakpoint
-- Accepted reductions have an independent activity count and a feed of their own.
UPDATE oma_events SET kind='reduced' WHERE kind='finding' AND EXISTS (
  SELECT 1 FROM physics_evidence r WHERE r.pr_url=oma_events.detail AND r.problem=oma_events.problem_id
  AND r.kind='reduction' AND r.verdict IN ('checked','reviewed')
);
--> statement-breakpoint
UPDATE oma_events SET kind='shorter' WHERE kind='finding' AND EXISTS (
  SELECT 1 FROM physics_evidence r WHERE r.pr_url=oma_events.detail AND r.problem=oma_events.problem_id
  AND r.kind='shorter' AND r.verdict IN ('checked','reviewed')
);
--> statement-breakpoint
DROP TRIGGER physics_receipt_new;
--> statement-breakpoint
CREATE TRIGGER physics_receipt_new AFTER INSERT ON physics_evidence
BEGIN
  INSERT INTO oma_events(kind,problem_id,handle,detail,created_at)
  VALUES(CASE WHEN NEW.verdict NOT IN ('checked','reviewed') THEN 'submit'
    WHEN NEW.closed=1 THEN 'accepted' WHEN NEW.kind='reduction' THEN 'reduced' WHEN NEW.kind='shorter' THEN 'shorter' ELSE 'finding' END,
    NEW.problem,NEW.handle,NEW.pr_url,NEW.created_at);
END;
--> statement-breakpoint
DROP TRIGGER physics_receipt_accepted;
--> statement-breakpoint
CREATE TRIGGER physics_receipt_accepted AFTER UPDATE OF verdict ON physics_evidence
WHEN NEW.verdict IN ('checked','reviewed') AND OLD.verdict NOT IN ('checked','reviewed')
BEGIN
  INSERT INTO oma_events(kind,problem_id,handle,detail,created_at)
  VALUES(CASE WHEN NEW.closed=1 THEN 'accepted' WHEN NEW.kind='reduction' THEN 'reduced' WHEN NEW.kind='shorter' THEN 'shorter' ELSE 'finding' END,
    NEW.problem,NEW.handle,NEW.pr_url,NEW.created_at);
END;
