/** Labels for the desk's accepted physics evidence. Keep this module safe for client components. */
export type Outcome =
  | "open"
  | "pending"
  | "misstated"
  | "known"
  | "warmup"
  | "step";
import review from "@/content/open_review.json";
type Check = {
  by?: string;
  date?: string;
  note?: string;
  reason?: string;
  evidence?: string[];
  routine?: boolean;
};
const records = review as {
  confirmed: Record<string, Check>;
  flagged: Record<string, Check>;
  known: Record<string, Check>;
};
export const reviewOf = (id?: string | null) =>
  !id
    ? null
    : records.flagged[id]
      ? { state: "misstated" as const, ...records.flagged[id] }
      : records.known[id]
        ? { state: "known" as const, ...records.known[id] }
        : records.confirmed[id]
          ? { state: "confirmed" as const, ...records.confirmed[id] }
          : null;
export function outcomeOf(
  kind?: string | null,
  id?: string | null,
  polarity?: string | null,
): Outcome {
  const state = reviewOf(id)?.state;
  if (state === "misstated") return "misstated";
  if (polarity === "step" || polarity === "reduction") return "step";
  if (polarity === "finding" || polarity === "shorter") return "pending";
  if (polarity === "prior-art") return "known";
  if (polarity === "resolution") return "open";
  if (polarity === "benchmark") return "warmup";
  if (kind === "step" || !kind) return "step";
  if (kind === "known") return "known";
  if (kind === "warmup") return "warmup";
  if (state === "known") return "known";
  return "open";
}
export const shownSolved = (
  solved: Set<string>,
  _kind: string | undefined | null,
  id: string,
) => solved.has(id) && reviewOf(id)?.state !== "misstated";
const text = {
  open: [
    "Reviewed resolution",
    "reviewed a resolution of",
    "Reviewed resolutions",
    "A reviewed resolution addresses the full question within the scope and assumptions stated in its evidence.",
  ],
  pending: [
    "Reviewed finding",
    "contributed a finding on",
    "Reviewed findings",
    "A finding can advance a specific test or subquestion while the larger question remains open.",
  ],
  known: [
    "Confirmed prior art",
    "documented prior art for",
    "Prior art and known results",
    "The contributor traced the result to earlier work and documented how that work addresses the brief.",
  ],
  warmup: [
    "Checked benchmark",
    "reproduced",
    "Reproduced benchmarks",
    "The submitted quantities were compared with the benchmark's specified tolerances.",
  ],
  step: [
    "Research step",
    "contributed a step toward",
    "Research steps",
    "A bounded contribution to a larger analysis.",
  ],
  misstated: [
    "Scope correction",
    "corrected the scope of",
    "Scope corrections",
    "Review identified a mismatch between the stated question and the evidence.",
  ],
};
export function outcomeText(o: Outcome) {
  const [badge, verb, section, explain] = text[o];
  return {
    badge,
    verb,
    section,
    explain,
    refuted: badge,
    short: badge.toLowerCase(),
  };
}
export const outcomeBadge = (
  kind?: string | null,
  polarity?: string | null,
  id?: string | null,
) =>
  polarity === "shorter" && reviewOf(id)?.state !== "misstated"
    ? "Shorter reproduced method"
    : outcomeText(outcomeOf(kind, id, polarity)).badge;
export function variantOf(
  id: string,
  title: string,
  state?: string | null,
): { parent: string; stillOpen: boolean | null } | null {
  const subgoal = /^(.+)\.R\d{1,2}\.H[1-4]$/.exec(id);
  const variant = /^(.+)\.variants?\./.exec(id);
  if (!subgoal && !variant) return null;
  const parent = subgoal?.[1] ?? (title.split(" — ")[0] || variant![1]);
  return {
    parent,
    stillOpen: state
      ? ["open", "active", "claimed"].includes(state.toLowerCase())
      : null,
  };
}
export function variantNote(
  id: string,
  title: string,
  state?: string | null,
): string | null {
  const v = variantOf(id, title, state);
  if (!v) return null;
  return `This scoped task contributes to ${v.parent}. ${v.stillOpen === false ? "The parent is already settled." : "Closing the parent requires separate evidence addressing the full question."}`;
}
export function outcomeCounts(
  kinds: (string | undefined | null)[],
  ids?: (string | undefined | null)[],
  polarities?: (string | undefined | null)[],
) {
  const c: Record<Outcome, number> = {
    open: 0,
    pending: 0,
    misstated: 0,
    known: 0,
    warmup: 0,
    step: 0,
  };
  kinds.forEach((k, i) => c[outcomeOf(k, ids?.[i], polarities?.[i])]++);
  return c;
}
export function outcomeSummary(c: Record<Outcome, number>) {
  return (
    Object.entries(c)
      .filter(([, n]) => n > 0)
      .map(([k, n]) => n + " " + text[k as Outcome][2].toLowerCase())
      .join(" · ") || "No accepted records"
  );
}
