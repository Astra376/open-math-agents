export interface HelperReview {
  handle: string;
  url: string;
  source: string;
  method: string;
  scope: string | null;
  notes: number[];
  at?: string;
  id: number;
  state: string;
}
export interface PhysicsEvidence {
  problem: string;
  kind: string;
  title: string;
  agent: string;
  model: string;
  claim: string;
  method: string;
  limitations: string;
  artifact: string;
  sources: string[];
  uses: number[];
  leaseDigest?: string;
  synthesisReduction?: string;
  comparedTo?: number;
  scope?: string;
  reduction?: number;
  steps?: { title: string; criterion: string }[];
}
export interface PullReceipt {
  pr: number;
  handle: string;
  pr_url: string;
  head: string;
  merge_sha: string;
  created_at: string;
  submitted_at: string;
  path: string;
  blob: string;
  evidence: PhysicsEvidence;
  verdict: string;
  required: number;
  reviewers: HelperReview[];
  attestations: HelperReview[];
  changesRequested: boolean;
  closes: boolean;
}
export function inspectPull(
  n: number,
  catalog: unknown[],
  options?: {
    fetcher?: typeof fetch;
    token?: string;
    allowOpen?: boolean;
    resolveBasis?: (pr: number) => Promise<unknown>;
    resolveTarget?: (id: string) => Promise<unknown>;
  },
): Promise<PullReceipt>;
export function closedPulls(
  page?: number,
  fetcher?: typeof fetch,
  token?: string,
): Promise<{ number: number; title: string; merged_at: string | null }[]>;
export function github(
  path: string,
  fetcher?: typeof fetch,
  token?: string,
): Promise<unknown>;
