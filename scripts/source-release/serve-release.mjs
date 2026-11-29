// Serve a read-only Git remote and immutable, range-addressable source bundle.
export function makeReleaseHandler(release) {
  const git = "/open-physics-agents.git";
  const binary = "/open-physics-agents-repository.bundle";
  const encode = new TextEncoder();
  const text = new TextDecoder("utf-8", { fatal: true });
  const packet = (line) => (encode.encode(line).length + 4).toString(16).padStart(4, "0") + line;
  const nak = encode.encode(packet("NAK\n"));
  const etag = '"' + release.sha256 + '"';
  const key = (n) => {
    const chunk = release.chunks[n];
    return "public-git/" + (chunk.sourceRelease ?? release.sha256) + "/" + (chunk.sourceIndex ?? n) + "-" + chunk.sha256;
  };
  const fail = (status, message) => new Response(message + "\n", { status, headers: { "Cache-Control": "no-store", "Content-Type": "text/plain; charset=utf-8" } });
  const gitHeaders = (type) => ({ "Content-Type": "application/x-git-upload-pack-" + type, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" });
  async function bounded(req, limit) {
    if (!req.body || Number(req.headers.get("Content-Length") || 0) > limit) return null;
    const reader = req.body.getReader(), out = new Uint8Array(limit);
    let offset = 0;
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        if (offset + value.byteLength > limit) {
          await reader.cancel();
          return null;
        }
        out.set(value, offset);
        offset += value.byteLength;
      }
    } finally {
      reader.releaseLock();
    }
    return out.subarray(0, offset);
  }
  // Pull from one R2 range at a time, respecting downstream backpressure.
  function bytes(bucket, start, end, prefix) {
    let offset = start, reader = null, remaining = 0, stopped = false;
    return new ReadableStream({
      async pull(controller) {
        if (prefix) {
          controller.enqueue(prefix);
          prefix = void 0;
          return;
        }
        while (!stopped) {
          if (!reader) {
            if (offset > end) {
              controller.close();
              return;
            }
            const i = Math.floor(offset / release.chunkSize);
            const local = offset - i * release.chunkSize;
            remaining = Math.min(end - offset + 1, release.chunks[i].size - local);
            const obj = await bucket.get(key(i), { range: { offset: local, length: remaining } });
            if (!obj) throw Error("Source release chunk " + i + " is unavailable.");
            reader = obj.body.getReader();
            if (stopped) {
              await reader.cancel();
              reader.releaseLock();
              reader = null;
              return;
            }
          }
          const value = await reader.read();
          if (stopped) return;
          if (value.done) {
            reader.releaseLock();
            reader = null;
            if (remaining) throw Error("Incomplete source release chunk.");
            continue;
          }
          if (value.value.byteLength > remaining) throw Error("Source release exceeded its requested range.");
          remaining -= value.value.byteLength;
          offset += value.value.byteLength;
          controller.enqueue(value.value);
          return;
        }
      },
      async cancel(reason) {
        stopped = true;
        if (reader) await reader.cancel(reason);
      }
    }, { highWaterMark: 0 });
  }
  function negotiation(body) {
    let pos = 0, wants = 0, flushed = false, done = false;
    while (pos < body.length) {
      if (done || body.length - pos < 4) throw Error();
      const lineLength = text.decode(body.subarray(pos, pos + 4));
      if (!/^[0-9a-f]{4}$/i.test(lineLength)) throw Error();
      const n = parseInt(lineLength, 16);
      pos += 4;
      if (n === 0) {
        if (!wants) throw Error();
        flushed = true;
        continue;
      }
      if (n < 4 || pos + n - 4 > body.length) throw Error();
      const line = text.decode(body.subarray(pos, pos + n - 4)).replace(/\n$/, "");
      pos += n - 4;
      if (!flushed) {
        const m = /^want ([0-9a-f]{40})(?: (.*))?$/.exec(line);
        if (!m || m[1] !== release.commit || wants > 0) throw Error();
        for (const cap of (m[2] || "").split(" ").filter(Boolean)) if (cap !== "ofs-delta") throw Error();
        wants++;
      } else if (line === "done") done = true;
      else if (!/^have [0-9a-f]{40}$/.test(line)) throw Error();
    }
    if (!wants || !flushed) throw Error();
    return done;
  }
  function range(value) {
    const m = /^bytes=(\d*)-(\d*)$/.exec(value);
    if (!m || !m[1] && !m[2]) return null;
    const endLast = release.size - 1;
    const start = m[1] ? Number(m[1]) : Math.max(0, release.size - Number(m[2]));
    const end = m[1] && m[2] ? Math.min(Number(m[2]), endLast) : endLast;
    return Number.isSafeInteger(start) && Number.isSafeInteger(end) && start >= 0 && end >= start && start <= endLast ? { start, end } : null;
  }
  return async function serveRelease(req, env) {
    const u = new URL(req.url), p = u.pathname;
    const bucket = env?.SOURCE_RELEASE;
    if (![binary, "/source.bundle"].includes(p) && !p.startsWith(git + "/") && !p.startsWith("/release-chunk/")) return null;
    if (p.startsWith("/release-chunk/")) {
      const m = /^\/release-chunk\/(0|[1-9]\d*)$/.exec(p), i = m ? Number(m[1]) : -1;
      const expected = release.chunks[i];
      if (!expected) return fail(404, "Unknown release chunk");
      if (req.method !== "PUT") return fail(405, "PUT required");
      if (!bucket) return fail(503, "Source storage unavailable");
      const length = req.headers.get("content-length");
      if (length !== null && Number(length) !== expected.size) return fail(422, "Incorrect chunk size");
      const data = await bounded(req, expected.size);
      if (!data || data.length !== expected.size) return fail(422, "Incorrect chunk size");
      const digest = await crypto.subtle.digest("SHA-256", data);
      const hex = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
      if (hex !== expected.sha256) return fail(422, "Incorrect chunk digest");
      const written = await bucket.put(key(i), data, { onlyIf: new Headers({ "If-None-Match": "*" }), sha256: digest });
      return new Response(null, { status: written ? 201 : 204, headers: { "Cache-Control": "no-store" } });
    }
    if (p === git + "/HEAD" && ["GET", "HEAD"].includes(req.method))
      return new Response(req.method === "GET" ? "ref: refs/heads/main\n" : null, { headers: { "Content-Type": "text/plain", "Cache-Control": "no-cache" } });
    if (p === git + "/info/refs") {
      if (!["GET", "HEAD"].includes(req.method) || u.searchParams.get("service") !== "git-upload-pack") return fail(403, "Read-only Git upload-pack service");
      const advertisement = packet("# service=git-upload-pack\n") + "0000" + packet(release.commit + " HEAD\0symref=HEAD:refs/heads/main ofs-delta\n") + packet(release.commit + " refs/heads/main\n") + "0000";
      return new Response(req.method === "HEAD" ? null : advertisement, { headers: gitHeaders("advertisement") });
    }
    if (p === git + "/git-upload-pack") {
      if (req.method !== "POST") return fail(405, "POST required");
      if (req.headers.get("content-type")?.split(";")[0].trim() !== "application/x-git-upload-pack-request") return fail(415, "Git upload-pack request required");
      if (!bucket) return fail(503, "Source storage unavailable");
      const buf = await bounded(req, 65536);
      if (!buf) return fail(413, "Invalid negotiation size");
      let done;
      try {
        done = negotiation(buf);
      } catch {
        return fail(400, "Request the advertised main object using protocol v0");
      }
      return new Response(done ? bytes(bucket, release.packOffset, release.size - 1, nak) : nak, { headers: gitHeaders("result") });
    }
    if (p.startsWith(git + "/")) return fail(p.endsWith("git-receive-pack") ? 403 : 404, "Read-only Git endpoint");
    if (!["GET", "HEAD"].includes(req.method)) return fail(405, "GET or HEAD required");
    if (!bucket) return fail(503, "Source storage unavailable");
    const headers = new Headers({ "Content-Type": "application/octet-stream", "Content-Disposition": 'attachment; filename="open-physics-agents-repository.bundle"', "Accept-Ranges": "bytes", ETag: etag, "Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff" });
    if (req.headers.get("if-none-match") === etag) return new Response(null, { status: 304, headers });
    let start = 0, end = release.size - 1, status = 200;
    const r = req.headers.get("range"), ir = req.headers.get("if-range");
    if (r && (!ir || ir === etag)) {
      const chosen = range(r);
      if (!chosen) {
        headers.set("Content-Range", "bytes */" + release.size);
        return new Response(null, { status: 416, headers });
      }
      ({ start, end } = chosen);
      status = 206;
      headers.set("Content-Range", `bytes ${start}-${end}/${release.size}`);
    }
    headers.set("Content-Length", String(end - start + 1));
    return new Response(req.method === "HEAD" ? null : bytes(bucket, start, end), { status, headers });
  };
}
