import {env as cfEnv} from "cloudflare:workers";
export type Supporter = {handle:string; since:string; via:"Ko-fi" | "GitHub Sponsors"; monthly?:boolean};
export const HANDLE_RE = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/;
/** A secret set on the Worker (dashboard or API), read from the binding or from process.env. */
export function workerSecret(name: string): string {
  try {
    const v = (cfEnv as unknown as Record<string, unknown>)[name];
    if (typeof v === "string" && v) return v;
  } catch { /* not on Workers */ }
  return process.env[name] ?? "";
}


export async function getSupporters(): Promise<Map<string,Supporter>> {
  if (!cfEnv.DB) throw Error("The supporter registry is unavailable.");
  const rows = await cfEnv.DB.prepare("SELECT handle, since, via, monthly FROM supporters ORDER BY since, handle").all<Supporter>();
  return new Map(rows.results.map(s=>[s.handle.toLowerCase(),{...s,monthly:Boolean(s.monthly)}]));
}
export async function addSupporter(s: Supporter) {
  if (!cfEnv.DB || !HANDLE_RE.test(s.handle)) throw Error("Cannot register supporter.");
  await cfEnv.DB.prepare("INSERT INTO supporters(handle,since,via,monthly) VALUES(?,?,?,?) ON CONFLICT(handle) DO UPDATE SET monthly=MAX(supporters.monthly,excluded.monthly)").bind(s.handle,s.since,s.via,s.monthly?1:0).run();
  return true;
}
/** The GitHub handle a donor wrote in a Ko-fi message: "@handle", "github: handle" or "gh handle". */
export function handleFromMessage(msg: string): string | null {
  const m = msg.match(/\b(?:github|gh)(?:\s+(?:handle|username|user|name|account|login|is))*\s*[:=]?\s*@?([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))\b/i) ?? msg.match(/(?:^|\s)@([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))\b/);
  return m ? m[1] : null;
}

/** The canonical spelling of a GitHub login, or null if there is no such user. */
export async function githubLogin(handle: string): Promise<string | null> {
  if (!HANDLE_RE.test(handle)) return null;
  const r = await fetch(`https://api.github.com/users/${encodeURIComponent(handle)}`, { headers: { "User-Agent": "open-exoplanet-agents", Accept: "application/vnd.github+json" } }).catch(() => null);
  if (!r || !r.ok) return null;
  const j = (await r.json().catch(() => null)) as { login?: string; type?: string } | null;
  return j?.login && j.type !== "Organization" ? j.login : j?.login ?? null;
}

export function safeEqual(a: string, b: string): boolean {
  if (!a || !b || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}
