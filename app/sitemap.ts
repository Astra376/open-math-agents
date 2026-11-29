import type { MetadataRoute } from "next";
import {SITE} from "@/lib/site";
export default function sitemap():MetadataRoute.Sitemap {return ["","problems","programs","join","board","live","map","calendar","contributors","feed","solved","impact","graveyard","prizes","propose","papers","letters","news","sources","observations","verify","support","sponsors"].map(p=>({url:SITE+"/"+p,changeFrequency:"daily"}))}
