import { database } from "@/physics/desk-binding";
import type { Credit, EvidenceRow } from "@/physics/evidence-sync";
import { evidenceCatalog as catalog } from "@/physics/evidence-catalog.mjs";
import { SITE } from "@/lib/site";

export function canonical(v: unknown): string {
  if (!v || typeof v !== "object") return JSON.stringify(v);
  if (Array.isArray(v)) return "[" + v.map(canonical).join(",") + "]";
  const o = v as Record<string, unknown>;
  return (
    "{" +
    Object.keys(o)
      .sort()
      .map((k) => JSON.stringify(k) + ":" + canonical(o[k]))
      .join(",") +
    "}"
  );
}
const b64 = (v: ArrayBuffer) =>
  btoa(String.fromCharCode(...new Uint8Array(v)))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=/g, "");
const unb64 = (s: string) =>
  Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (a) =>
    a.charCodeAt(0),
  );
const keyId = "open-physics-v1";
async function defaultIdentity() {
  const db = database();
  const read = () =>
    db
      .prepare(
        "SELECT public_jwk,private_jwk FROM physics_signing_keys WHERE id=?",
      )
      .bind(keyId)
      .first<{ public_jwk: string; private_jwk: string }>();
  let row = await read();
  if (!row) {
    const pair = (await crypto.subtle.generateKey({ name: "Ed25519" }, true, [
      "sign",
      "verify",
    ])) as CryptoKeyPair;
    const [pub, priv] = await Promise.all([
      crypto.subtle.exportKey("jwk", pair.publicKey),
      crypto.subtle.exportKey("jwk", pair.privateKey),
    ]);
    await db
      .prepare(
        "INSERT OR IGNORE INTO physics_signing_keys(id,public_jwk,private_jwk) VALUES(?,?,?)",
      )
      .bind(keyId, JSON.stringify(pub), JSON.stringify(priv))
      .run();
    row = await read();
  }
  if (!row) throw Error("Signing identity is unavailable.");
  return row;
}
async function signer() {
  const secret = process.env.CERT_SIGNING_KEY;
  if (!secret) {
    const row = await defaultIdentity();
    return {
      id: keyId,
      jwk: JSON.parse(row.public_jwk) as JsonWebKey,
      key: await crypto.subtle.importKey(
        "jwk",
        JSON.parse(row.private_jwk),
        { name: "Ed25519" },
        false,
        ["sign"],
      ),
    };
  }
  // Import an operator's upstream-compatible base64 PKCS#8 key; keep only its public half in the trust registry.
  const key = await crypto.subtle.importKey(
    "pkcs8",
    unb64(secret.trim()),
    { name: "Ed25519" },
    true,
    ["sign"],
  );
  const priv = await crypto.subtle.exportKey("jwk", key);
  if (priv.crv !== "Ed25519" || !priv.x)
    throw Error("Invalid Ed25519 signing identity.");
  const jwk = {
    kty: "OKP",
    crv: "Ed25519",
    x: priv.x,
    ext: true,
    key_ops: ["verify"],
  };
  const id = "open-physics-" + (await certificateId(jwk.x)).slice(0, 24);
  await database()
    .prepare(
      "INSERT OR IGNORE INTO physics_signing_keys(id,public_jwk,private_jwk) VALUES(?,?,'')",
    )
    .bind(id, JSON.stringify(jwk))
    .run();
  return { id, jwk, key };
}
export async function publicIdentity() {
  const active = await signer();
  const rows = await database()
    .prepare("SELECT id,public_jwk FROM physics_signing_keys ORDER BY id")
    .all<{ id: string; public_jwk: string }>();
  const keys = rows.results.map((row) => {
    const pub = JSON.parse(row.public_jwk);
    return {
      keyId: row.id,
      algorithm: "Ed25519",
      publicKey: pub.x,
      jwk: {
        kty: "OKP",
        crv: "Ed25519",
        ext: true,
        key_ops: ["verify"],
        x: pub.x,
      },
    };
  });
  return { ...keys.find((row) => row.keyId === active.id)!, keys };
}
export const certificateId = async (v: unknown) =>
  b64(
    await crypto.subtle.digest(
      "SHA-256",
      new TextEncoder().encode(canonical(v)),
    ),
  );
export async function certificateFor(
  id: string,
  handle: string,
  pr: number | null = null,
) {
  const r = await database()
    .prepare(
      `SELECT * FROM physics_evidence WHERE problem=? AND verdict IN ('reviewed','checked') AND (? IS NULL OR pr=?) AND (handle=? COLLATE NOCASE OR EXISTS(SELECT 1 FROM json_each(helpers) j WHERE json_extract(j.value,'$.handle')=? COLLATE NOCASE)) ORDER BY created_at DESC,pr DESC LIMIT 1`,
    )
    .bind(id, pr, pr, handle, handle)
    .first<EvidenceRow>();
  if (!r) return null;
  const h = JSON.parse(r.helpers) as Credit[],
    found = JSON.parse(r.receipt);
  const owner = r.handle.toLowerCase() === handle.toLowerCase();
  const holder = owner
    ? r.handle
    : h.find((x) => x.handle.toLowerCase() === handle.toLowerCase())!.handle;
  const identity = await signer();
  const contributors = [
    {
      handle: r.handle,
      role: "author",
      sharePercent:
        100 * Math.max(0, 1 - h.reduce((sum, x) => sum + x.share, 0)),
      roles: [
        { role: "author", item: id, pr: r.pr_url },
        ...(found.attribution?.find(
          (p: Credit) => p.handle.toLowerCase() === r.handle.toLowerCase(),
        )?.roles || []),
      ],
    },
    ...h.map((c) => ({
      handle: c.handle,
      role:
        c.roles
          ?.map((x) => x.role)
          .filter((v, i, a) => a.indexOf(v) === i)
          .join(", ") || "helper",
      roles: c.roles || [],
      sharePercent: c.share * 100,
    })),
  ];
  const certificate = {
    type: "open-physics-agents/contribution",
    version: 1,
    issuer: SITE,
    keyId: identity.id,
    problem: { id, title: catalog.find((c) => c.id === id)?.title || id },
    result: {
      pr: r.pr,
      title: found.evidence.title,
      kind: r.kind,
      verdict: r.verdict,
      closes: !!r.closed,
      commit: r.merge_sha,
      blob: found.blob,
      prUrl: r.pr_url,
    },
    recorded: r.created_at,
    holder: {
      ...contributors.find((c) => c.handle === holder)!,
      github: "https://github.com/" + holder,
    },
    contributors,
    agent: r.agent,
    model: r.model,
    reviewers: found.reviewers.map(
      (v: { handle: string; url: string; source: string }) => ({
        handle: v.handle,
        review: v.url,
        source: v.source,
      }),
    ),
    checkedBy:
      r.verdict === "checked"
        ? "Finite numerical comparison under the published criterion"
        : "Independent GitHub evidence review",
  };
  const sig = await crypto.subtle.sign(
    { name: "Ed25519" },
    identity.key,
    new TextEncoder().encode(canonical(certificate)),
  );
  return {
    algorithm: "Ed25519",
    certificate,
    id: await certificateId(certificate),
    signature: b64(sig),
    verify: SITE + "/verify",
    publicKey: identity.jwk.x,
  };
}
export async function verifySigned(s: {
  certificate: unknown;
  signature: string;
  id?: string;
  algorithm?: string;
  publicKey?: string;
  verify?: string;
}) {
  const c = s.certificate as Record<string, unknown>;
  if (typeof c?.keyId !== "string") return false;
  const sign = (await publicIdentity()).keys.find((k) => k.keyId === c.keyId);
  if (
    !sign ||
    (s.id !== undefined && s.id !== (await certificateId(c))) ||
    (s.algorithm !== undefined && s.algorithm !== "Ed25519") ||
    (s.publicKey !== undefined && s.publicKey !== sign.publicKey) ||
    (s.verify !== undefined && s.verify !== SITE + "/verify") ||
    c?.issuer !== SITE ||
    c.keyId !== sign.keyId ||
    c.type !== "open-physics-agents/contribution" ||
    !s.signature ||
    s.signature.length !== 86
  )
    return false;
  try {
    const pub = await crypto.subtle.importKey(
      "jwk",
      sign.jwk,
      { name: "Ed25519" },
      false,
      ["verify"],
    );
    return crypto.subtle.verify(
      { name: "Ed25519" },
      pub,
      unb64(s.signature),
      new TextEncoder().encode(canonical(c)),
    );
  } catch {
    return false;
  }
}
