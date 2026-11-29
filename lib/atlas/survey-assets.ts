import list from "../../data/discovery-ranges.json";
import release from "../../data/release.json";
import { env } from "cloudflare:workers";

const ranges: Record<string, number[]> = list;

/** Return the exact archived bytes of one release shard. Some asset hosts ignore Range. */
export async function surveyAsset(path: string, origin: string) {
  if (/^\/research\/corot\/hosts\/(?:0[0-9]|1[0-9])\.json\.gz$/.test(path)) {
    const request = new Request(new URL(path, origin));
    return env.ASSETS ? env.ASSETS.fetch(request) : fetch(request);
  }
  const key = path.replace(/^\/discovery\//, "");
  if (!Object.hasOwn(ranges, key)) return new Response("Unknown release file", {status: 404});
  const [pack, start, bytes] = ranges[key];
  const url = new URL("/"+release.parts[pack].path.slice("public/".length), origin);
  const request = new Request(url, {headers: {Range: "bytes="+start+"-"+(start+bytes-1)}});
  const source = env.ASSETS ? await env.ASSETS.fetch(request) : await fetch(request);
  if (!source.ok) return new Response("Unable to read archive index", {status: 503});
  let data = new Uint8Array(await source.arrayBuffer());
  if (source.status === 200) data = data.slice(start, start+bytes);
  if (data.length !== bytes) return new Response("Incomplete archive index", {status: 502});
  return new Response(data, {headers: {"Content-Type": key.endsWith(".gz") ? "application/gzip" : "application/json", "Cache-Control": "public, max-age=86400"}});
}
