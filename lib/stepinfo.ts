import "server-only";
import { getProblem } from "@/lib/catalog";
import { getSteps, type Step } from "@/lib/db";
import { cachedJSON } from "@/lib/edgecache";
import { database } from "@/physics/desk-binding";
import { parseStep } from "@/lib/steps";
import { pointsFor } from "@/lib/points";

export type StepFound = {
  step: Step;
  subtree: Step[];
  source: "db" | "list" | "receipt";
};

export function rootProblem(id: string) {
  let top = id;
  for (let step = parseStep(top); step; step = parseStep(top))
    top = step.parent;
  return getProblem(top);
}

/** The reviewed evidence is the source of the ordered criteria, even when the step index is stale. */
async function receiptStep(id: string): Promise<Step | null> {
  const key = parseStep(id);
  if (!key) return null;
  return cachedJSON(`reviewed-step/${id}`, 30, async () => {
    const row = await database()
      .prepare(
        `SELECT receipt, handle, pr_url, created_at FROM physics_evidence
      WHERE problem=? AND kind='reduction' AND verdict IN ('reviewed','checked')
      AND json_extract(receipt,'$.evidence.reduction')=? ORDER BY pr LIMIT 1`,
      )
      .bind(key.parent, key.n)
      .first<{
        receipt: string;
        handle: string;
        pr_url: string;
        created_at: string;
      }>();
    if (!row) return null;
    const receipt = JSON.parse(row.receipt);
    const children = receipt.evidence?.steps;
    const child = children?.[key.k - 1];
    if (!child?.criterion) return null;
    let face = receipt.faceValue;
    if (typeof face !== "number" || !Number.isFinite(face)) {
      const parent = getProblem(key.parent);
      face = parent ? pointsFor(parent.difficulty, parent.kind) : (await findStep(key.parent))?.step.points;
    }
    // Old receipts predate frozen awards. If the archived parent is also unavailable, its first-generation steps earned five.
    const points = typeof face === "number" ? Math.max(1, Math.floor(face / children.length)) : 5;
    return {
      id,
      parent: key.parent,
      reduction: key.reduction,
      k: key.k,
      statement: `${child.title} — ${child.criterion}`,
      module: "",
      points,
      created_at: row.created_at,
      solved: false,
      reduction_pr: row.pr_url,
      reduction_by: row.handle,
    };
  });
}

/** The compact list contains every registered generation, including reductions of earlier steps. */
export async function subtreeSteps(id: string): Promise<Step[]> {
  return (await getSteps()).filter(
    (s) => s.id === id || s.id.startsWith(id + ".R"),
  );
}

export async function findStep(id: string): Promise<StepFound | null> {
  if (!parseStep(id) || !rootProblem(id)) return null;
  const subtree = await subtreeSteps(id);
  const own = subtree.find((s) => s.id === id);
  if (own?.statement) return { step: own, subtree, source: "db" };
  const listed = own || (await getSteps(id)).find((s) => s.id === id);
  const step = listed?.statement ? listed : ((await receiptStep(id)) ?? listed);
  if (!step) return null;
  return {
    step,
    subtree: [step, ...subtree.filter((s) => s.id !== id)],
    source: listed ? "list" : "receipt",
  };
}
