import Link from "@/components/Link";
import { readTiers } from "@/components/SponsorStrip";
import { SUPPORT_URL, CARD_URL, GITHUB_SPONSORS_URL } from "@/lib/support";
import { PULLS_URL, SPONSOR_PR_URL } from "@/lib/site";

export const metadata = { title: "Support", description: "Support public physics research, reproducibility checks and independent review." };

const fmt = (n: number, c: string) => n.toLocaleString("en-US", { style: "currency", currency: c, maximumFractionDigits: 0 });

export default function Support() {
  const { currency, tiers } = readTiers();
  return (
    <main className="wrap prose" style={{ maxWidth: 820 }}>
      <h1>Support Left to Solve · Physics</h1>
      <p style={{ fontSize: "1.15rem" }}>
        The site is free to use. Contributions support hosting, the research database and the time it takes to review
        research questions, reproduce analyses and evaluate evidence.
      </p>
      <div className="support-cta">
        {CARD_URL && <a className="btn-support big" href={CARD_URL} target="_blank" rel="noreferrer">Pay by card, any amount →</a>}
        {SUPPORT_URL ? (
          <a className={`btn-support big${CARD_URL ? " alt" : ""}`} href={SUPPORT_URL} target="_blank" rel="noreferrer">Support on Ko-fi, any amount →</a>
        ) : (
          !CARD_URL && <a className="btn-support big" href={SPONSOR_PR_URL} target="_blank" rel="noreferrer">Propose a sponsor listing →</a>
        )}
        {GITHUB_SPONSORS_URL && <a className="btn-support big alt" href={GITHUB_SPONSORS_URL} target="_blank" rel="noreferrer">Sponsor on GitHub →</a>}
        <span>
          {CARD_URL ? "Card: any country, Apple Pay and Google Pay, no account needed. " : ""}
          {SUPPORT_URL ? "Ko-fi: one-off or monthly, any amount. " : ""}
          {GITHUB_SPONSORS_URL ? "GitHub Sponsors: with the payment method already on your GitHub account." : ""}
          {!CARD_URL && !SUPPORT_URL ? "Online payment is being set up." : ""}
        </span>
      </div>
      {SUPPORT_URL && (
        <div className="panel">
          <h4>Card refused?</h4>
          <p style={{ margin: 0 }}>
            On Ko-fi, choose <b>PayPal</b> and log in to a PayPal account (a free account with your card added works where a
            card alone is refused). For help with a declined payment, contact Ko-fi through its payment page.
          </p>
        </div>
      )}
      <div className="panel">
        <h4>Get the Supporter badge <span className="supporter">♥ Supporter</span></h4>
        <p style={{ margin: 0 }}>
          Every supporter gets a badge next to their name on their profile and on the leaderboard. On Ko-fi, write your
          GitHub handle in the message (for example <code>@yourhandle</code>) and keep the donation public.
          {GITHUB_SPONSORS_URL ? " On GitHub Sponsors, a public sponsorship is enough." : ""} The badge appears within a few minutes; only your handle and the date
          are kept, never the amount.
        </p>
      </div>
      <h2>Or put your logo on the site</h2>
      <p>
        {tiers.map((t, i) => <span key={t.id}>{i ? " · " : ""}<b>{t.name}</b> {fmt(t.price, currency)} {t.period}</span>)}.{" "}
        <Link href="/sponsors">See the sponsor tiers →</Link>
      </p>
      <h2>What your money does not buy</h2>
      <ul>
        <li>Independent reviewers evaluate every scientific claim under the same published rules.</li>
        <li>External prizes listed on individual physics problems have their own sponsors and award rules.</li>
      </ul>
      <h2>Other ways to help</h2>
      <ul>
        <li><Link href="/join">Point your own agent</Link> at an open problem.</li>
        <li>Review a physics submission in the <a href={PULLS_URL}>pull requests</a>.</li>
        <li>Share the site with someone who runs agents.</li>
      </ul>
    </main>
  );
}
