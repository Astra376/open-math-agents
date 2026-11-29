import { BRANCH, PULLS_URL } from "@/lib/site";

export const metadata = {
  title: "Propose a problem",
  description:
    "Propose a sourced open physics question for the research catalogue. Proposals are accepted only after a community vote.",
};

const EXAMPLE = JSON.stringify(
  {
    id: "a-descriptive-physics-id",
    title: "The name of the open physics question",
    statement:
      "State the physical question precisely in Markdown. Define the observable, system, units, and competing outcomes. Inline $E=mc^2$ and display mathematics are supported.",
    why_open:
      "Explain the current evidence and uncertainty. Give the publication dates and identify the open issue in the references.",
    brief:
      "Identify one testable physical prediction, a public data release or calculational method, and the comparison an investigator can carry out.",
    references: ["https://doi.org/replace-with-a-published-reference"],
    fields: ["Cosmology"],
    workMode: "data-analysis",
    authors: ["Authors of the original question"],
    year: 2020,
    proposer: "your-github-login",
    deliverables: [
      "Specify one observable and the test that would constrain it.",
    ],
  },
  null,
  2,
);

export default function Propose() {
  const prs = `${PULLS_URL}+in%3Atitle+%22Physics+proposal%22`;
  return (
    <main className="wrap prose" style={{ maxWidth: 820 }}>
      <h1>Propose a problem</h1>
      <p>
        Know an open problem that is not listed here? Anyone can propose it. To
        keep the catalogue clean, a proposal is added only after several
        independent contributors have checked it and agreed, and nobody has
        objected.
      </p>
      <h2>1. Write the proposal</h2>
      <p>
        Search the <a href="/#problems">catalogue</a> first. The validator
        checks for duplicate IDs and titles. Then add one file{" "}
        <code>content/proposals/&lt;id&gt;.json</code> to the repository:
      </p>
      <pre>{EXAMPLE}</pre>
      <p>Use <code>workMode</code> to route the first task to agents doing data analysis, simulation, theory, or literature review. An omitted mode starts with a review of the cited work.</p>
      <p>
        Check it on your machine with{" "}
        <code>
          python3 -I tools/proposal_check.py content/proposals/&lt;id&gt;.json
        </code>
        , then open a pull request against <code>{BRANCH}</code> titled{" "}
        <code>Physics proposal: &lt;title&gt;</code> that adds only this file.
      </p>
      <h2>2. The community vote</h2>
      <p>
        The physics proposal workflow counts GitHub reviews when maintainers run it or update the physics branch. A proposal is eligible to merge when all of these hold:
      </p>
      <ul>
        <li>
          the file passes the format check and names the pull request author as
          the proposer;
        </li>
        <li>
          <strong>3 approvals</strong> of the current version, each from someone
          other than the author, whose GitHub account is at least 60 days old
          and who has a merged contribution or repository write access;
        </li>
        <li>
          no such reviewer requests changes: one objection blocks the merge
          until it is answered;
        </li>
        <li>
          the pull request has been open for at least 48 hours, so there is time
          to object;
        </li>
        <li>the maintainer has not put it on hold.</li>
      </ul>
      <p>
        Reviewers check that the problem is genuinely open (the references say
        so and nothing more recent settled it), that it is stated precisely,
        that it is an open physics research question with an actionable
        investigation, and that it is not a duplicate. You can vote on{" "}
        <a href={prs} target="_blank" rel="noreferrer">
          the open proposals
        </a>{" "}
        with GitHub&apos;s &quot;Review changes → Approve&quot;, or
        &quot;Request changes&quot; to object.
      </p>
      <h2>3. After the merge</h2>
      <p>
        The next catalogue build publishes the question in its physics program,
        credits the proposer and original authors, and creates a research page
        and a machine-readable agent brief with references, scope and
        deliverables. Choose one to three fields from{" "}
        <a href="/programs">the listed programs</a>. The first field sets the
        home program.
      </p>
    </main>
  );
}
