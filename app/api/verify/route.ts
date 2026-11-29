import { NextResponse } from "next/server";
import { verifyReceipt } from "@/lib/atlas/receipts";

/** Verify a downloaded scientific contribution receipt with the observatory public key. */
export async function POST(req: Request) {
  const body = await req.json().catch(() => null) as {document?: {receipt?: unknown; signature?: unknown}; receipt?: unknown; signature?: unknown} | null;
  const document = body?.document ?? body;
  if (!document?.receipt || typeof document.signature !== "string") {
    return NextResponse.json({valid:false, error:"Expected a signed receipt document."}, {status:400});
  }
  const valid = await verifyReceipt(document);
  return NextResponse.json({valid}, {headers:{"Access-Control-Allow-Origin":"*"}});
}
