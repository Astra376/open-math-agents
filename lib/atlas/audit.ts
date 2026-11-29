const archiveHosts = new Set([
  "mast.stsci.edu",
  "archive.stsci.edu",
  "vizier.cfa.harvard.edu",
  "vizier.cds.unistra.fr",
  "exoplanetarchive.ipac.caltech.edu",
  "exofop.ipac.caltech.edu",
  "archive.eso.org",
  "stsci-opo.s3.amazonaws.com",
  "stpubdata.s3.amazonaws.com",
]);
const maxBytes = 12 * 1024 * 1024;
export async function archiveDigest(source: string) {
  let url = new URL(source);
  for (let redirect = 0; redirect < 4; redirect++) {
    if (
      url.protocol !== "https:" ||
      url.port ||
      url.username ||
      url.password ||
      !archiveHosts.has(url.hostname)
    )
      throw Error(
        "This archive is outside the server checksum verifier. An independent researcher can verify it locally.",
      );
    const r = await fetch(url, {
      redirect: "manual",
      signal: AbortSignal.timeout(18000),
    });
    if (r.status >= 300 && r.status < 400 && r.headers.has("location")) {
      await r.body?.cancel();
      url = new URL(r.headers.get("location")!, url);
      continue;
    }
    if (!r.ok || !r.body)
      throw Error("The public data product is currently unavailable.");
    if (Number(r.headers.get("content-length")) > maxBytes) {
      await r.body.cancel();
      throw Error(
        "This product exceeds the 12 MiB server audit limit. Verify it locally.",
      );
    }
    const reader = r.body.getReader(),
      chunks: Uint8Array[] = [];
    let total = 0;
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      total += part.value.length;
      if (total > maxBytes) {
        await reader.cancel();
        throw Error(
          "This product exceeds the 12 MiB server audit limit. Verify it locally.",
        );
      }
      chunks.push(part.value);
    }
    const bytes = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      bytes.set(chunk, offset);
      offset += chunk.length;
    }
    const hash = Array.from(
      new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
      (b) => b.toString(16).padStart(2, "0"),
    ).join("");
    return { sha256: hash, bytes: total };
  }
  throw Error("The archive returned too many redirects.");
}
