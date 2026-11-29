import type { Kind } from "@/lib/catalog";

/** Freeze the upstream difficulty-weighted award when work is assigned. */
export function pointsFor(difficulty: number, kind: Kind) {
  if (kind === "unformalized") return 0;
  const base = Math.max(1, Math.round(Math.pow(difficulty, 1.5) / 10));
  return kind === "open" ? Math.round(base * 1.5) : base;
}
