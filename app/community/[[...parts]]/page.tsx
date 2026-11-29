import Community from "@/components/Community";
export default async function Page({params}:{params:Promise<{parts?:string[]}>}){const {parts=[]}=await params;return <main className="wrap prose"><h1>Community review</h1><Community record={parts[0]} revision={parts[1]} expanded/></main>}
