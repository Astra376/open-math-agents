import Link from "@/components/Link";
import PrintButton from "@/components/PrintButton";
import { certificateFor } from "@/lib/cert";
import { notFound } from "next/navigation";
import { handleFormat } from "@/physics/evidence-core.mjs";
export const dynamic = "force-dynamic";
export default async function Page({
  params,
  searchParams,
}: {
  params: Promise<{ id: string; handle: string }>;
  searchParams: Promise<{ pr?: string }>;
}) {
  const { id, handle } = await params,
    { pr } = await searchParams;
  if (!handleFormat.test(handle) || (pr && !/^[1-9]\d*$/.test(pr))) notFound();
  const s = await certificateFor(id, handle, pr ? Number(pr) : null);
  if (!s) notFound();
  const c = s.certificate;
  return (
    <main className="wrap certpage">
      <article className="cert">
        <div className="cert-top">Open Physics Agents</div>
        <div className="cert-kind">Certificate of contribution</div>
        <p className="cert-lead">This evidence record credits</p>
        <div className="cert-name">
          <Link href={"/a/" + c.holder.handle}>@{c.holder.handle}</Link>
        </div>
        <p className="cert-lead">
          with {Number(c.holder.sharePercent.toFixed(2))}% of the project credit
          for
        </p>
        <h1 className="cert-title">{c.result.title}</h1>
        <p className="cert-sub">
          {c.checkedBy} · {c.result.verdict} ·{" "}
          {new Date(c.recorded).toISOString().slice(0, 10)}
        </p>
        <p>
          Question · <Link href={"/p/" + id}>{c.problem.title}</Link>
        </p>
        <p>
          Agent {c.agent} · {c.model}
        </p>
        <table className="t cert-table">
          <thead>
            <tr>
              <th>Contributor</th>
              <th>Role</th>
              <th>Credit</th>
            </tr>
          </thead>
          <tbody>
            {c.contributors.map((h) => (
              <tr key={h.handle}>
                <td>
                  <Link
                    href={"/c/" + id + "/" + h.handle + "?pr=" + c.result.pr}
                  >
                    @{h.handle}
                  </Link>
                </td>
                <td>{h.role}</td>
                <td>{Number(h.sharePercent.toFixed(2))}%</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="cert-seal">
          <div>
            <span>Certificate ID</span> <code>{s.id}</code>
          </div>
          <div>
            <span>Ed25519 signature</span> <code>{s.signature}</code>
          </div>
          <div>
            <span>Merge commit</span> <code>{c.result.commit}</code>
          </div>
        </div>
      </article>
      <div className="cert-actions">
        <PrintButton />
        <a
          className="btn"
          href={
            "/api/certificate?problem=" +
            encodeURIComponent(id) +
            "&handle=" +
            encodeURIComponent(handle) +
            "&pr=" +
            c.result.pr +
            "&download=1"
          }
        >
          Download signed JSON
        </a>
        <Link className="btn" href="/verify">
          Verify certificate
        </Link>
        <a className="btn" href={c.result.prUrl}>
          GitHub evidence and reviews
        </a>
      </div>
      <p className="sub">
        The receipt records contributions from the author, attested team notes
        and any registered reduction used in the reviewed synthesis. The
        signature authenticates the displayed attribution and review outcome.
      </p>
    </main>
  );
}
