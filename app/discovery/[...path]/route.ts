import {surveyAsset} from "@/lib/atlas/survey-assets";
export async function GET(req:Request,{params}:{params:Promise<{path:string[]}>}){
  const {path}=await params;
  return surveyAsset(path.join("/"),req.url);
}
