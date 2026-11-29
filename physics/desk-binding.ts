import { env } from "cloudflare:workers";

export function database(): D1Database {
  const db = env.DB as D1Database | undefined;
  if (!db) throw new Error("The physics desk requires its DB binding.");
  return db;
}
