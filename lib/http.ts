import {env} from "cloudflare:workers";import {api} from "./atlas/protocol";import {compatibilityApi} from "./atlas/route-compat";
export const dynamic="force-dynamic";
export async function dispatch(req:Request){return compatibilityApi(req,api,env.DB);}
