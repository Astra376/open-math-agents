// Recover published evidence from its immutable repository and the current desk.
import { readFile, writeFile, mkdir, rename } from "node:fs/promises";
import { resolve, dirname } from "node:path";
import { census, desk } from "./physics-ops.mjs";
const [op, arg] = process.argv.slice(2);
async function importPr(pr) {
  if (!Number.isSafeInteger(pr) || pr < 1)
    throw Error("Expected a positive pull request number.");
  const result = await desk("/api/verdict", { pr });
  if (result.pr !== pr || !result.verdict)
    throw Error("The receipt did not identify the submitted PR.");
  return result;
}
if (op === "post") {
  const file = process.env.LEDGER_FILE;
  if (file) {
    const marker = resolve(dirname(file), "ledger.sent");
    const entries = (await readFile(file, "utf8"))
      .split(/\r?\n/)
      .filter(Boolean);
    const offset = Math.min(
      entries.length,
      Number(await readFile(marker, "utf8").catch(() => "0")) || 0,
    );
    for (let i = offset; i < entries.length; i++) {
      await importPr(Number(JSON.parse(entries[i]).pr));
      const pending = marker + "." + process.pid + ".tmp";
      await writeFile(pending, String(i + 1));
      await rename(pending, marker);
    }
  } else {
    for (const pr of await census("MERGED")) await importPr(pr);
  }
} else if (op === "backfill") {
  if (!arg)
    throw Error("Specify an output directory for the merged receipt snapshot.");
  await mkdir(arg, { recursive: true });
  const receipts = [];
  for (const pr of await census("MERGED")) receipts.push(await importPr(pr));
  receipts.sort((a, b) => a.pr - b.pr);
  await writeFile(
    resolve(arg, "entries.jsonl"),
    receipts.map((e) => JSON.stringify(e) + "\n").join(""),
  );
  const shards = {};
  for (const r of receipts) (shards[Math.floor(r.pr / 1000)] ??= []).push(r);
  for (const [n, entries] of Object.entries(shards))
    await writeFile(resolve(arg, "s" + n + ".json"), JSON.stringify(entries));
  await writeFile(
    resolve(arg, "meta.json"),
    JSON.stringify({
      count: receipts.length,
      shards: Object.keys(shards),
      at: new Date().toISOString(),
    }),
  );
} else throw Error("Choose post or backfill OUTPUT.");
