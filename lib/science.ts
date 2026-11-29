import {service} from "./atlas/protocol";
import {SITE} from "./site";
export async function readDesk(action:string,args:Record<string,string|number>={}){return service(new Request(SITE)).read(action,args);}
