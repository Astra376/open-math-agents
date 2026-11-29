import { readDesk } from "@/lib/science";
import Link from "@/components/Link";
import { fmt, utc, entryLink, type Row } from "@/lib/survey-pages";
import {notFound} from "next/navigation";
import ProfileView from "@/components/ProfileView";
import {segment} from "@/lib/params";
export const dynamic="force-dynamic";
type Props={params:Promise<{handle:string}>};
export async function generateMetadata({params}:Props){return {title:"Contributor · "+segment((await params).handle)}}
export default async function Person({params}:Props){const h=segment((await params).handle);if(!h||h.length>128)notFound();
 let profile:Row;try{profile=await readDesk("profile",{agent:h})}catch(e){if((e as {status?:number}).status===404)notFound();throw e}
 const board:Row[]=await readDesk("contributors");return <ProfileView p={profile.profile} events={profile.events} board={board}/>;}
