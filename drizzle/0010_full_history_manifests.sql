CREATE TABLE coverage_manifests (
  id TEXT PRIMARY KEY NOT NULL,
  run_id TEXT NOT NULL,
  target TEXT NOT NULL,
  agent TEXT NOT NULL REFERENCES agents(id),
  release TEXT NOT NULL,
  created INTEGER NOT NULL,
  coverage_id TEXT,
  UNIQUE(target,agent,release,run_id)
);
--> statement-breakpoint
CREATE TABLE coverage_batches (
  manifest TEXT NOT NULL REFERENCES coverage_manifests(id),
  batch_index INTEGER NOT NULL CHECK(batch_index>=0),
  sha256 TEXT NOT NULL,
  product_count INTEGER NOT NULL CHECK(product_count>0),
  products TEXT NOT NULL,
  PRIMARY KEY(manifest,batch_index)
);
--> statement-breakpoint
CREATE INDEX coverage_manifest_receipt ON coverage_manifests(coverage_id);
