import labels from "@/physics/work-modes.json";

export type WorkMode = keyof typeof labels;
export const WORK_MODES = Object.keys(labels) as WorkMode[];
export const WORK_MODE_LABELS = labels;
export const isWorkMode = (value: unknown): value is WorkMode =>
  typeof value === "string" && Object.hasOwn(labels, value);

type Task = { workMode?: string; method?: string; fields?: string[]; id?: string };

export function workModeFor(problem: Task): WorkMode {
  // Older community proposals begin with a review of their sources until scoped.
  return isWorkMode(problem.workMode) ? problem.workMode : "literature";
}
