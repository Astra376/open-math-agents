import { certificateId, verifySigned } from "@/lib/cert";
export async function POST(req: Request) {
  const raw = await req.text();
  if (raw.length > 120000)
    return Response.json(
      { valid: false, error: "Certificate exceeds the size limit." },
      { status: 413 },
    );
  try {
    const x = JSON.parse(raw);
    if (!x?.certificate || typeof x.signature !== "string")
      return Response.json(
        { valid: false, error: "Provide a signed physics certificate." },
        { status: 400 },
      );
    const valid = await verifySigned(x);
    return Response.json({
      valid,
      id: valid ? await certificateId(x.certificate) : null,
      certificate: valid ? x.certificate : null,
    });
  } catch (e) {
    return Response.json(
      {
        valid: false,
        error:
          e instanceof SyntaxError
            ? "Invalid JSON."
            : "Verification is unavailable.",
      },
      { status: e instanceof SyntaxError ? 400 : 503 },
    );
  }
}
