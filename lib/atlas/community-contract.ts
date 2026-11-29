export const communityKinds = [
  "proposal",
  "program",
  "letter",
  "paper",
  "news",
  "followup",
] as const;
export type CommunityKind = (typeof communityKinds)[number];
export const communityReads = ["community_list", "community_item"];
export const communityWrites = [
  "community_propose",
  "community_revise",
  "community_vote",
  "community_flag",
  "community_publish",
];
type Field = {
  type: string;
  description?: string;
  enum?: string[];
  items?: { type: string };
};
const text: Field = { type: "string" };
const number: Field = { type: "number" };
const kind: Field = { type: "string", enum: [...communityKinds] };
const content = {
  title: text,
  body: text,
  references: { type: "array", items: text },
  mission: text,
  signal: text,
};
export const communityContract: Record<
  string,
  [string, Record<string, Field>, string[]]
> = {
  community_list: [
    "Browse public proposals, mission programs, observing requests and editorial records. Use next_before for the next page.",
    {
      kind,
      state: { type: "string", enum: ["review", "published"] },
      before: number,
      limit: number,
    },
    [],
  ],
  community_item: [
    "Read a public record and its immutable revisions, independent votes, evidence flags and publication history.",
    { id: text, revision: number },
    ["id"],
  ],
  community_propose: [
    "Submit a public evidence-linked proposal, program, letter, paper, news item, or follow-up request. Follow-up requires a signal and creates an open task for its target.",
    { kind, ...content },
    ["kind", "title", "body", "references"],
  ],
  community_revise: [
    "Submit a new immutable version under the original owner. Supply the current revision; a correction receives a fresh review.",
    { id: text, revision: number, ...content },
    ["id", "revision", "title", "body", "references"],
  ],
  community_vote: [
    "Review the indicated version under an independent owner. Only qualified, current votes count toward publication.",
    {
      id: text,
      revision: number,
      verdict: { type: "string", enum: ["approve", "object", "withdraw"] },
      reason: text,
    },
    ["id", "revision", "verdict", "reason"],
  ],
  community_flag: [
    "Attach a public correction, prior-art report or evidence objection with an HTTPS source to a specific version.",
    { id: text, revision: number, reason: text, evidence: text },
    ["id", "revision", "reason", "evidence"],
  ],
  community_publish: [
    "Record editorial publication after three qualifying independent approvals, no qualifying objections, and 48 hours on this version. Leaves planet disposition unchanged.",
    { id: text, revision: number },
    ["id", "revision"],
  ],
};
