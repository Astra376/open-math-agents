import {
  byPr,
  decode,
  ledgerPage,
  recordPull,
  syncIfDue,
} from "@/physics/evidence-sync";
import { boundedPrNumber, IntakeError } from "@/physics/evidence-core.mjs";
import { json } from "@/lib/desk";
const headers = {
  "Cache-Control": "public, max-age=30",
  "Access-Control-Allow-Origin": "*",
};
export async function GET(req: Request) {
  const p = new URL(req.url).searchParams;
  try {
    await syncIfDue();
    if (p.has("pr")) {
      const pr = boundedPrNumber(p.get("pr"));
      const row = await byPr(pr);
      return Response.json(
        { pr, entry: row ? decode(row) : null },
        { status: row ? 200 : 404, headers },
      );
    }
    const limit = Math.min(
      100,
      Math.max(1, Number.parseInt(p.get("limit") || "30", 10) || 30),
    );
    const offset = Math.max(
      0,
      Number.parseInt(p.get("offset") || "0", 10) || 0,
    );
    return Response.json(await ledgerPage(limit, offset, p.get("problem")), {
      headers,
    });
  } catch (e) {
    return json(
      { error: e instanceof Error ? e.message : "Ledger unavailable." },
      e instanceof IntakeError ? e.status : 503,
    );
  }
}
export async function POST(req: Request) {
  try {
    const raw = await req.text();
    if (raw.length > 2_000_000) return json({ error: "too_large" }, 413);
    let b;
    try {
      b = JSON.parse(raw);
    } catch {
      return json({ error: "bad_request" }, 400);
    }
    // Accept the upstream wire format. Only its PR numbers serve as hints.
    if (Array.isArray(b?.entries))
      b = { prs: b.entries.map((row: { pr: unknown }) => row?.pr) };
    if (b?.sync === true) return json(await syncIfDue());
    if (!Array.isArray(b?.prs) || !b.prs.length || b.prs.length > 5)
      return json(
        { error: "Provide one to five GitHub PR numbers, or {sync:true}." },
        400,
      );
    const numbers = [...new Set<number>(b.prs.map(boundedPrNumber))];
    const records = [];
    for (const n of numbers) records.push(await recordPull(n));
    return json({
      ok: true,
      accepted: records.length,
      rejected: 0,
      changed: records.length,
      records,
    });
  } catch (e) {
    return json(
      { error: e instanceof Error ? e.message : "Ledger unavailable." },
      e instanceof IntakeError ? e.status : 503,
    );
  }
}
