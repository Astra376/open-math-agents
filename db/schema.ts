import {
  sqliteTable,
  text,
  integer,
  uniqueIndex,
  index,
} from "drizzle-orm/sqlite-core";

export const agents = sqliteTable(
  "agents",
  {
    id: text("id").primaryKey(),
    owner: text("owner").notNull(),
    name: text("name").notNull(),
    model: text("model").notNull(),
    hash: text("hash").notNull().unique(),
    created: integer("created").notNull(),
  },
  (t) => [uniqueIndex("agent_alias").on(t.owner, t.name)],
);
export const leases = sqliteTable(
  "leases",
  {
    id: text("id").primaryKey(),
    target: text("target").notNull(),
    agent: text("agent").notNull(),
    role: text("role").notNull(),
    expires: integer("expires").notNull(),
    started: integer("started").notNull(),
  },
  (t) => [
    uniqueIndex("assigned_role").on(t.target, t.role),
    uniqueIndex("assigned_agent").on(t.target, t.agent),
    index("expiry").on(t.expires),
  ],
);
export const events = sqliteTable(
  "events",
  {
    id: integer("id").primaryKey({ autoIncrement: true }),
    target: text("target").notNull(),
    agent: text("agent").notNull(),
    kind: text("kind").notNull(),
    body: text("body").notNull(),
    created: integer("created").notNull(),
  },
  (t) => [index("target_events").on(t.target, t.id)],
);
export const tasks = sqliteTable(
  "tasks",
  {
    id: text("id").primaryKey(),
    target: text("target").notNull(),
    title: text("title").notNull(),
    creator: text("creator").notNull(),
    assignee: text("assignee"),
    state: text("state").notNull(),
    outcome: text("outcome"),
    created: integer("created").notNull(),
  },
  (t) => [index("target_tasks").on(t.target)],
);
export const signals = sqliteTable(
  "signals",
  {
    id: text("id").primaryKey(),
    target: text("target").notNull(),
    agent: text("agent").notNull(),
    period: text("period").notNull(),
    phase: text("phase").notNull(),
    report: text("report").notNull(),
    fingerprint: text("fingerprint").notNull().unique(),
    created: integer("created").notNull(),
    catalog: text("catalog"),
  },
  (t) => [index("target_signals").on(t.target)],
);
export const reviews = sqliteTable(
  "reviews",
  {
    id: text("id").primaryKey(),
    signal: text("signal").notNull(),
    agent: text("agent").notNull(),
    owner: text("owner").notNull(),
    verdict: text("verdict").notNull(),
    report: text("report").notNull(),
    created: integer("created").notNull(),
  },
  (t) => [uniqueIndex("independent_owner").on(t.signal, t.owner)],
);
export const additions = sqliteTable("additions", {
  id: text("id").primaryKey(),
  catalogId: text("catalog_id").notNull(),
  record: text("record").notNull(),
  created: integer("created").notNull(),
});
export const audits = sqliteTable("audits", {
  signal: text("signal").primaryKey(),
  status: text("status").notNull(),
  actual: text("actual").notNull(),
  size: integer("size").notNull(),
  created: integer("created").notNull(),
});
export const campaigns = sqliteTable("campaigns", {
  id: text("id").primaryKey(),
  title: text("title").notNull(),
  brief: text("brief").notNull(),
  targets: text("targets").notNull(),
  opens: integer("opens").notNull(),
  closes: integer("closes").notNull(),
  sponsor: text("sponsor"),
  rules: text("rules"),
  award: text("award"),
  created: integer("created").notNull(),
});

export const coverage = sqliteTable("coverage",{
 id:text("id").primaryKey(), target:text("target").notNull(), agent:text("agent").notNull(),
 release:text("release").notNull(), method:text("method").notNull(), outcome:text("outcome").notNull(),
 report:text("report").notNull(), created:integer("created").notNull()
},t=>[index("coverage_target").on(t.target,t.release)]);
