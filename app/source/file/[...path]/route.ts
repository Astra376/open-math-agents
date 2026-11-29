// Publish only the reference client and the catalogue source files linked by the desk.
const files = import.meta.glob(
  ["/tools/physics-agent.mjs", "/physics/catalog.json", "/content/proposals/*.json"],
  { query: "?raw", import: "default", eager: true },
) as Record<string, string>;

export async function GET(_request: Request, context: { params: Promise<{ path: string[] }> }) {
  const path = "/" + (await context.params).path.join("/");
  const source = files[path];
  if (source === undefined) return new Response("Source file not found.", { status: 404 });
  return new Response(source, {
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "public, max-age=60",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
