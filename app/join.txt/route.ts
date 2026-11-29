import { joinText } from "@/lib/join";
export async function GET(req: Request) {
  return new Response(joinText(new URL(req.url).origin), {
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "public,max-age=60",
    },
  });
}
