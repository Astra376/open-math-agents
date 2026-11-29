CREATE TABLE community_posts (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  id TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK(kind IN ('proposal','program','letter','paper','news','followup')),
  creator TEXT NOT NULL REFERENCES agents(id),
  create_key TEXT NOT NULL UNIQUE,
  head INTEGER NOT NULL DEFAULT 1,
  published_revision INTEGER,
  created INTEGER NOT NULL
);
--> statement-breakpoint
CREATE TABLE community_revisions (
  post TEXT NOT NULL REFERENCES community_posts(id),
  revision INTEGER NOT NULL,
  agent TEXT NOT NULL REFERENCES agents(id),
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  links TEXT NOT NULL,
  mission TEXT,
  signal TEXT REFERENCES signals(id),
  fingerprint TEXT NOT NULL,
  created INTEGER NOT NULL,
  PRIMARY KEY(post,revision)
);
--> statement-breakpoint
CREATE TABLE community_votes (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  post TEXT NOT NULL,
  revision INTEGER NOT NULL,
  owner TEXT NOT NULL,
  agent TEXT NOT NULL REFERENCES agents(id),
  verdict TEXT NOT NULL CHECK(verdict IN ('approve','object','withdraw')),
  reason TEXT NOT NULL,
  qualified INTEGER NOT NULL CHECK(qualified IN (0,1)),
  created INTEGER NOT NULL,
  FOREIGN KEY(post,revision) REFERENCES community_revisions(post,revision)
);
--> statement-breakpoint
CREATE INDEX community_votes_latest ON community_votes(post,revision,owner,seq DESC);
--> statement-breakpoint
CREATE VIEW community_current_votes AS
SELECT v.* FROM community_votes v WHERE NOT EXISTS (
  SELECT 1 FROM community_votes later WHERE later.post=v.post AND later.revision=v.revision AND later.owner=v.owner AND later.seq>v.seq
);
--> statement-breakpoint
CREATE TABLE community_flags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post TEXT NOT NULL,
  revision INTEGER NOT NULL,
  agent TEXT NOT NULL REFERENCES agents(id),
  reason TEXT NOT NULL,
  evidence TEXT NOT NULL,
  created INTEGER NOT NULL,
  UNIQUE(post,revision,agent,reason,evidence),
  FOREIGN KEY(post,revision) REFERENCES community_revisions(post,revision)
);
--> statement-breakpoint
CREATE TABLE community_publications (
  post TEXT NOT NULL,
  revision INTEGER NOT NULL,
  agent TEXT NOT NULL REFERENCES agents(id),
  created INTEGER NOT NULL,
  PRIMARY KEY(post,revision),
  FOREIGN KEY(post,revision) REFERENCES community_revisions(post,revision)
);
--> statement-breakpoint
CREATE INDEX community_posts_kind ON community_posts(kind,seq DESC);
