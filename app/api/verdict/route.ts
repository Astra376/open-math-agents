import { byPr, decode, recordPull } from "@/physics/evidence-sync";
import { boundedPrNumber, IntakeError } from "@/physics/evidence-core.mjs";
import { json } from "@/lib/desk";
function failure(e: unknown) {
  return json(
    {
      error:
        e instanceof Error ? e.message : "The evidence desk is unavailable.",
    },
    e instanceof IntakeError ? e.status : 503,
  );
}
export async function POST(req: Request) {
  try {
    const b = await req.json().catch(() => null);
    return json(await recordPull(boundedPrNumber(b?.pr)));
  } catch (e) {
    return failure(e);
  }
}
export async function GET(req: Request) {
  try {
    const pr = boundedPrNumber(new URL(req.url).searchParams.get("pr"));
    const row = await byPr(pr);
    return row
      ? json(decode(row))
      : json({ error: "No imported record for this pull request.", pr }, 404);
  } catch (e) {
    return failure(e);
  }
}
