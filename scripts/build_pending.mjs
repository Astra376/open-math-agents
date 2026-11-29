#!/usr/bin/env node
// Keep a build-time fallback for problem pages when the live queue is unavailable.
import { writeFile, rename } from "node:fs/promises";
import { repository, branch } from "../physics/evidence-core.mjs";
import { readQueue } from "../tools/physics-queue.mjs";

try {
  const { prs } = await readQueue();
  const items = {};
  for (const pr of prs) {
    if (pr.st !== "review") continue;
    (items[pr.id] ??= []).push({ pr: pr.pr, user: pr.by, at: pr.since.slice(0, 10) });
  }
  const output = new URL("../content/pending.json", import.meta.url);
  const next = new URL("../content/pending.json.tmp", import.meta.url);
  await writeFile(next, JSON.stringify({ repository, branch, generated: new Date().toISOString(), items }, null, 2) + "\n");
  await rename(next, output);
  console.log("Snapshot contains", Object.values(items).flat().length, "evidence pull requests awaiting review.");
} catch (error) {
  console.warn("Using the existing pending snapshot:", error.message);
}
