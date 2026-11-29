import type { Metadata } from "next";
import Search from "@/components/Search";
import { readDesk } from "@/lib/science";
import { type Program } from "@/lib/scientific-target";

export const metadata: Metadata = { title:"Search assignments",description:"Find an exoplanet discovery assignment by survey, catalog identifier or observing technique." };
export const dynamic="force-dynamic";
type Query=Promise<Record<string,string|string[]|undefined>>;
export default async function CatalogPage({searchParams}:{searchParams:Query}) {
  const values=await searchParams;
  const get=(k:string)=>typeof values[k]==="string"?String(values[k]):"";
  const programs:Program[]=await readDesk("programs");
  const src=get("mission")||get("source");
  const mission=programs.find(p=>p.key===src||p.mission===src)?.mission||"";
  const kind=["blind","blind_field","radial_velocity","sky_position","sky_region"].includes(get("kind"))?get("kind"):"";
  const page=await readDesk("targets",{limit:30,page:1,q:get("q"),mission,kind,collection:"discovery"});
  return <main className="wrap"><div className="section-head"><h1>Research assignments</h1></div>
    <Search sources={programs} initial={page} initialSource={mission} initialKind={kind} initialQuery={get("q")}/>
  </main>;
}
