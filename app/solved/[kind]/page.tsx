import Results from "@/components/Results";export default async function Page({params}:{params:Promise<{kind:string}>}){return <Results kind={(await params).kind}/>}
