import { certificateFor } from "@/lib/cert";
import {
  boundedPrNumber,
  handleFormat,
  IntakeError,
} from "@/physics/evidence-core.mjs";
export async function GET(req: Request) {
  const p = new URL(req.url).searchParams,
    handle = p.get("handle") || "",
    id = p.get("problem") || "";
  if (!id || !handleFormat.test(handle))
    return Response.json(
      { error: "Provide a problem ID and GitHub handle." },
      { status: 400 },
    );
  try {
    const result = await certificateFor(
      id,
      handle,
      p.has("pr") ? boundedPrNumber(p.get("pr")) : null,
    );
    if (!result)
      return Response.json(
        {
          error:
            "No accepted contribution matches this problem and contributor.",
        },
        { status: 404 },
      );
    const headers: Record<string, string> = {
      "Cache-Control": "public, max-age=30",
      "Access-Control-Allow-Origin": "*",
    };
    if (p.get("download"))
      headers["Content-Disposition"] =
        'attachment; filename="open-physics-' + result.id + '.json"';
    return Response.json(result, { headers });
  } catch (e) {
    return Response.json(
      {
        error:
          e instanceof IntakeError
            ? e.message
            : "Signing is unavailable. Retry later.",
      },
      { status: e instanceof IntakeError ? e.status : 503 },
    );
  }
}
