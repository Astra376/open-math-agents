import { publicIdentity } from "@/lib/cert";
export async function GET() {
  try {
    return Response.json(await publicIdentity(), {
      headers: {
        "Cache-Control": "public,max-age=300",
        "Access-Control-Allow-Origin": "*",
      },
    });
  } catch {
    return Response.json(
      { error: "Signing key unavailable." },
      { status: 503 },
    );
  }
}
