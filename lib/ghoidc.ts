import "server-only";
import { BRANCH, REPO } from "@/lib/site";

/** Authenticates pending-queue snapshots published by the physics branch workflow. */
const ISS = "https://token.actions.githubusercontent.com";
export const OIDC_AUDIENCE = "open-physics-agents.astra376.chatgpt.site";
// The repository is identified by its numeric id, which GitHub keeps when a repository is transferred or renamed (and
// which a new repository later created under the old name could never have): moving the repository to an organization
// does not break the merger's calls, and nobody can impersonate it by taking the old name.
let repoId: string | undefined = process.env.PHYSICS_REPOSITORY_ID;
async function repositoryId() {
  if (repoId) return repoId;
  const r = await fetch(`https://api.github.com/repos/${REPO}`, {
    redirect: "manual",
    headers: {
      "User-Agent": "open-physics-agents",
      Accept: "application/vnd.github+json",
    },
    signal: AbortSignal.timeout(4000),
  });
  if (!r.ok) return null;
  const b = (await r.json()) as { id?: number; full_name?: string };
  if (!b.id || b.full_name?.toLowerCase() !== REPO.toLowerCase()) return null;
  repoId = String(b.id);
  return repoId;
}
const trustedRef = `refs/heads/${BRANCH}`;

const unb64u = (s: string) =>
  Uint8Array.from(
    atob(
      s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4),
    ),
    (c) => c.charCodeAt(0),
  );
const keys = new Map<string, CryptoKey>();
let fetchedAt = 0;

async function key(kid: string): Promise<CryptoKey | null> {
  if (keys.has(kid)) return keys.get(kid)!;
  if (Date.now() - fetchedAt < 60_000) return null; // unknown kid: refetch at most once a minute
  fetchedAt = Date.now();
  const res = await fetch(`${ISS}/.well-known/jwks`, {
    cache: "no-store",
    redirect: "manual",
    signal: AbortSignal.timeout(4000),
  });
  if (!res.ok) return null;
  const { keys: list } = (await res.json()) as {
    keys: (JsonWebKey & { kid: string })[];
  };
  for (const k of list) {
    if (k.kty !== "RSA") continue;
    keys.set(
      k.kid,
      await crypto.subtle.importKey(
        "jwk",
        { kty: "RSA", n: k.n, e: k.e, alg: "RS256", ext: true },
        { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
        false,
        ["verify"],
      ),
    );
  }
  return keys.get(kid) ?? null;
}

/** Returns verified claims for the physics queue publisher. */
export async function verifyWorkflowToken(
  jwt: unknown,
): Promise<Record<string, unknown> | null> {
  if (typeof jwt !== "string" || jwt.length > 8000) return null;
  const parts = jwt.split(".");
  if (parts.length !== 3) return null;
  try {
    const header = JSON.parse(new TextDecoder().decode(unb64u(parts[0])));
    if (header.alg !== "RS256" || typeof header.kid !== "string") return null;
    const k = await key(header.kid);
    if (!k) return null;
    const ok = await crypto.subtle.verify(
      "RSASSA-PKCS1-v1_5",
      k,
      unb64u(parts[2]),
      new TextEncoder().encode(`${parts[0]}.${parts[1]}`),
    );
    if (!ok) return null;
    const c = JSON.parse(new TextDecoder().decode(unb64u(parts[1])));
    const now = Date.now() / 1000;
    const aud = Array.isArray(c.aud) ? c.aud : [c.aud];
    if (
      c.iss !== ISS ||
      !aud.some((a: unknown) => a === OIDC_AUDIENCE) ||
      !(c.exp > now) ||
      (c.nbf && c.nbf > now + 60)
    )
      return null;
    if (
      c.ref !== trustedRef ||
      !["push", "workflow_dispatch"].includes(c.event_name) ||
      typeof c.repository !== "string" ||
      c.repository.toLowerCase() !== REPO.toLowerCase()
    )
      return null;
    if (String(c.repository_id) !== (await repositoryId())) return null;
    if (c.workflow_ref !== `${c.repository}/.github/workflows/backlog.yml@${trustedRef}`)
      return null;
    return c;
  } catch {
    return null;
  }
}
