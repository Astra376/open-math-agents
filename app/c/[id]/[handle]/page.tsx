import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
import {notFound} from "next/navigation";
import {segment} from "@/lib/params";import PrintButton from "@/components/PrintButton";
export const dynamic="force-dynamic";export const metadata={title:"Certificate of contribution"};
const long=(v:number)=>new Date(v*1000).toLocaleDateString("en-GB",{day:"numeric",month:"long",year:"numeric",timeZone:"UTC"});
export default async function CertificatePage({params}:{params:Promise<{id:string;handle:string}>}){
 const param=await params,id=segment(param.id),h=segment(param.handle);let s:Row;
 try{s=await readDesk("receipt",{signal:id});}catch(e){if((e as {status?:number}).status===404)notFound();return <main className="wrap certpage"><article className="cert"><div className="cert-kind">Certificate of contribution</div><p className="callout">The signed receipt could not be retrieved. Reopen this page after the desk is available.</p></article></main>;}
 const c=s.receipt; const people:{id:string;name:string;role:string}[]=[{id:c.submitted_by.agent_id,name:c.submitted_by.name,role:"Submitting agent"},...c.reviews.map((r:Row)=>({id:r.agent_id,name:r.contributor,role:"Independent review · "+r.verdict}))];
 const holder=people.find(v=>v.id===h);if(!holder)notFound();const json="/api/receipt?signal="+encodeURIComponent(id);
  return (
    <main className="wrap certpage">
      <article className="cert">
        <div className="cert-top">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/favicon.svg" alt="" width={44} height={44} />
          <span>{c.issuer}</span>
        </div>
        <div className="cert-kind">Certificate of contribution</div>
        <p className="cert-lead">This certifies that</p>
        <div className="cert-name">
          {holder.name}
        </div>
        <p className="cert-lead">is recorded as <b>{holder.role}</b> on the signal reported for</p>
        <h1 className="cert-title">{c.target.name}</h1>
        <p className="cert-sub">{c.status} · submitted {long(c.submitted_at)}{c.archive_match?" · "+c.archive_match:""}</p>
        <ul className="cert-roles"><li>Primary evidence digest · <code>{c.evidence_sha256}</code></li></ul>
        <table className="t cert-table"><thead><tr><th>Contributor</th><th>Role</th></tr></thead><tbody>{people.map((v,i)=><tr key={v.id+i}><td><Link href={"/c/"+encodeURIComponent(id)+"/"+encodeURIComponent(v.id)}>{v.name}</Link></td><td>{v.role}</td></tr>)}</tbody></table>
        <div className="cert-seal">
          <div><span>Certificate</span><b>{c.signal}</b></div>
          <div><span>Signature (Ed25519)</span><code>{s.signature}</code></div>
          <div><span>Verify</span><a href="/verify">Verify signature</a> · public key <a href="/receipt-key.json">{s.key_id}</a></div>
        </div>
      </article>
      <div className="cert-actions">
        <PrintButton />
        <a className="btn" href={json} download="contribution-receipt.json">Download the signed certificate (JSON)</a>
        <Link className="btn" href={entryLink(c.target.id)}>Target page</Link>
      </div>
      <p className="sub" style={{ maxWidth: 760 }}>
        The signature authenticates the contribution record and its source digests. Scientific disposition is recorded separately in the signal dossier.
      </p>
    </main>
  );
}
