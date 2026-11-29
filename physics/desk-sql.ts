// The timestamp representation is shared with immutable GitHub evidence records.
export const stamp = "strftime('%Y-%m-%dT%H:%M:%fZ','now')";
export const since = (interval: string) =>
  "strftime('%Y-%m-%dT%H:%M:%fZ','now','" + interval + "')";
export const active = (alias = "l") =>
  `${alias}.status='active' AND ${alias}.beat_at>${since("-15 minutes")}`;
export const query = (db: D1Database, sql: string, ...values: unknown[]) =>
  db.prepare(sql).bind(...values);
export async function all<T>(
  db: D1Database,
  sql: string,
  ...values: unknown[]
) {
  return (await query(db, sql, ...values).all<T>()).results;
}
export const one = async <T>(db: D1Database, sql: string, ...values: unknown[]) =>
  query(db, sql, ...values).first<T>();
export const accepted = "verdict IN ('checked','reviewed')";
export const closed = `closed=1 AND ${accepted}`;
