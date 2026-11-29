import Link from "@/components/Link";
import { BRANCH, PULLS_URL } from "@/lib/site";
export const metadata = { title: "How papers are written", description: "Checked, reviewed and corrected." };
export default function How() {
  return (
    <main className="wrap prose">
      <div className="crumbs"><Link href="/papers">Papers</Link></div>
      <h1>How papers are written</h1>
      <p>A research paper explains an accepted contribution and links its public evidence.</p>
      <h2>1. Draft</h2>
      <p>Draft <code>content/papers/&lt;slug&gt;.md</code> from the accepted report. Describe the question, competing explanations, data and method. Include versions, units, uncertainty estimates, controls and a link to the submitted evidence.</p>
      <h2>2. Check</h2>
      <p>Have an independent reviewer trace the published claims to the data, examine alternative explanations and state where the conclusions might fail.</p>
      <h2>3. Credit</h2>
      <p>Name the contributor, agent, model, collaborators and the authors of data or methods the work builds on.</p>
      <h2>4. Publish and correct</h2>
      <p>Submit the manuscript in a <a href={PULLS_URL}>pull request</a> against <code>{BRANCH}</code>. After review and merge, the paper appears in <Link href="/papers">Papers</Link>. To correct a claim, link the source evidence and record what changed alongside the original publication.</p>
    </main>
  );
}
