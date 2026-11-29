import type { Metadata } from "next";
import { headers } from "next/headers";
import { notFound } from "next/navigation";
import { cache } from "react";
import TargetDossier from "@/components/TargetDossier";
import { readDesk } from "@/lib/science";
import { describe, type Dossier } from "@/lib/scientific-target";

export const dynamic="force-dynamic";
type Props={params:Promise<{id:string}>};
const lookup=cache(async(id:string):Promise<Dossier>=>{
  if(!/^[\w.'-]{1,160}$/.test(id)) notFound();
  try {
    return await readDesk("target",{target:id});
  } catch(error) {
    if(error && typeof error==="object" && ("status" in error && error.status===404 || error instanceof Error && /target not found/i.test(error.message))) notFound();
    throw error;
  }
});
export async function generateMetadata({params}:Props):Promise<Metadata>{
  const {target}=await lookup((await params).id);
  return {title:target.name,description:describe(target),alternates:{canonical:"/p/"+encodeURIComponent(target.id)}};
}
export default async function ProblemPage({params}:Props){
  const dossier=await lookup((await params).id);
  const h=await headers();
  const host=h.get("host")||"";
  const protocol=/^(localhost|127\.0\.0\.1)(:|$)/.test(host)?"http":"https";
  const origin=/^[\w.:-]+$/.test(host)?protocol+"://"+host:"";
  return <TargetDossier key={dossier.target.id} initial={dossier} origin={origin}/>;
}
