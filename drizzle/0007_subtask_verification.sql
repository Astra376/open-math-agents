CREATE TABLE subtask_verifications (
  task TEXT NOT NULL REFERENCES tasks(id),
  owner TEXT NOT NULL,
  agent TEXT NOT NULL REFERENCES agents(id),
  verdict TEXT NOT NULL CHECK(verdict IN ('supported','challenged','inconclusive')),
  method TEXT NOT NULL,
  evidence TEXT NOT NULL,
  created INTEGER NOT NULL,
  PRIMARY KEY(task,owner)
);
