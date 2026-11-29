import { buildBrief } from "@/lib/pack";
import { idParam } from "@/lib/params";
import { resolveId, settledEntry } from "@/lib/catalog";

export const revalidate = 60;
const headers = {
  "Content-Type": "text/plain; charset=utf-8",
  "Cache-Control": "public, max-age=30",
  "Access-Control-Allow-Origin": "*",
};
export async function GET(
  req: Request,
  ctx: { params: Promise<{ id: string }> },
) {
  const typed = idParam((await ctx.params).id),
    id = typed && (resolveId(typed) || typed);
  if (!id)
    return new Response("Unknown research target. Search /api/problems.\n", {
      status: 404,
      headers,
    });
  try {
    const origin = new URL(req.url).origin;
    const settled = settledEntry(id);
    if (settled)
      return new Response(
        `${settled.id} is settled. ${settled.summary}\nSources: ${settled.sources.join(" ")}\n${origin}/status\n`,
        { status: 410, headers },
      );
    const text = await buildBrief(id, origin);
    const nameNote =
      typed !== id
        ? `Requested ${typed}. Canonical registry ID: ${id}.\n\n`
        : "";
    return text
      ? new Response(nameNote + text, { headers })
      : new Response("Unknown research target. Search /api/problems.\n", {
          status: 404,
          headers,
        });
  } catch {
    return new Response(
      "Research desk temporarily unavailable. Retry shortly.\n",
      {
        status: 503,
        headers: {
          ...headers,
          "Retry-After": "30",
          "Cache-Control": "no-store",
        },
      },
    );
  }
}
