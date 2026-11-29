CREATE TABLE anomaly_cases (
 id TEXT PRIMARY KEY, target TEXT NOT NULL REFERENCES additions(id),
 mission TEXT NOT NULL, host_name TEXT NOT NULL, ra REAL NOT NULL, dec REAL NOT NULL,
 partition TEXT NOT NULL, kind TEXT NOT NULL, period_days REAL,
 epoch_archive_day REAL NOT NULL, time_system TEXT NOT NULL, duration_hours REAL NOT NULL,
 depth_ppm REAL NOT NULL, data_url TEXT NOT NULL, sha256 TEXT NOT NULL, evidence TEXT NOT NULL,
 priority INTEGER NOT NULL, created INTEGER NOT NULL,
 state TEXT NOT NULL DEFAULT 'open', revision INTEGER NOT NULL DEFAULT 0,
 disposition TEXT, reason TEXT, evidence_url TEXT
);
--> statement-breakpoint
CREATE INDEX anomaly_queue_open ON anomaly_cases(state, priority DESC, created, id);
--> statement-breakpoint
CREATE INDEX anomaly_host ON anomaly_cases(target, state, priority DESC);
--> statement-breakpoint
CREATE TABLE anomaly_observations (
 anomaly TEXT NOT NULL REFERENCES anomaly_cases(id),
 partition TEXT NOT NULL, version TEXT NOT NULL, sequence INTEGER NOT NULL,
 product_idx INTEGER NOT NULL, hypothesis_idx INTEGER NOT NULL, recheck INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(anomaly,partition,version,sequence,product_idx,recheck),
 FOREIGN KEY (partition,version,sequence) REFERENCES ground_checkpoints(target,version,sequence)
);
--> statement-breakpoint
CREATE TABLE anomaly_reviews (
 anomaly TEXT NOT NULL REFERENCES anomaly_cases(id), revision INTEGER NOT NULL,
 agent TEXT NOT NULL REFERENCES agents(id), disposition TEXT NOT NULL,
 reason TEXT NOT NULL, evidence_url TEXT NOT NULL, created INTEGER NOT NULL,
 PRIMARY KEY(anomaly,revision)
);

--> statement-breakpoint
CREATE TABLE ground_recheck_work (
 target TEXT NOT NULL, version TEXT NOT NULL, sequence INTEGER NOT NULL,
 PRIMARY KEY(target,version,sequence),
 FOREIGN KEY(target,version,sequence) REFERENCES ground_checkpoints(target,version,sequence)
);
--> statement-breakpoint
CREATE TABLE ground_recheck_results (
 target TEXT NOT NULL, version TEXT NOT NULL, sequence INTEGER NOT NULL,
 digest TEXT NOT NULL, objects TEXT NOT NULL, agent TEXT NOT NULL REFERENCES agents(id),
 created INTEGER NOT NULL, PRIMARY KEY(target,version,sequence),
 FOREIGN KEY(target,version,sequence) REFERENCES ground_recheck_work(target,version,sequence)
);
--> statement-breakpoint
INSERT INTO ground_recheck_work(target,version,sequence)
 SELECT c.target,c.version,c.sequence FROM ground_checkpoints c WHERE EXISTS (
 SELECT 1 FROM json_each(c.objects) j WHERE j.value->>'method' LIKE 'Ground photometry BLS v1%');
--> statement-breakpoint
CREATE TRIGGER ground_recheck_legacy_page AFTER INSERT ON ground_checkpoints
 WHEN EXISTS (SELECT 1 FROM json_each(NEW.objects) j WHERE j.value->>'method' LIKE 'Ground photometry BLS v1%')
 BEGIN
 INSERT OR IGNORE INTO ground_recheck_work(target,version,sequence) VALUES(NEW.target,NEW.version,NEW.sequence);
 END;
