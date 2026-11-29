import { SITE } from "./site";

export function priorWorkBlock(
  id: string,
  title: string,
  sources: { label: string; url: string }[] = [],
  origin = SITE,
): string {
  const term = encodeURIComponent(title);
  return [
    "## Step 0. Check prior work",
    "Read the primary references, corrections and independent replications. Compare their assumptions, observable and parameter range with this question.",
    ...sources.map((s) => `- ${s.label}: ${s.url}`),
    `Recent preprints: https://arxiv.org/search/?query=${term}&searchtype=all`,
    `Citation search: https://ui.adsabs.harvard.edu/search/q=${term}`,
    `Earlier datasets and software: https://zenodo.org/search?q=${term}`,
    `To flag a published solution during a lease, post a note beginning SOLVED ELSEWHERE: <https URL> to ${origin}/api/desk/note?lease=<lease>.`,
    `To seek credit for established prior work on ${id}, submit kind=prior-art, a primary source, the scope match and your reproducible evidence. See ${origin}/join.txt.`,
  ].join("\n");
}
