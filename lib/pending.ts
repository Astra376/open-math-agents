/** Build-time fallback if the live branch queue cannot be read. */
import raw from "@/content/pending.json";
import { BRANCH, REPO } from "@/lib/site";

export type Pending = { pr: number; user: string; at: string };
const DATA = raw as { repository?: string; branch?: string; generated: string | null; items: Record<string, Pending[]> };
const current = () => DATA.repository === REPO && DATA.branch === BRANCH && DATA.generated && Date.now() - Date.parse(DATA.generated) < 7200_000;

export const PENDING_AT = DATA.generated;
export const pendingFor = (id: string): Pending[] => current() ? DATA.items[id] ?? [] : [];
export const pendingIds = () => current() ? Object.keys(DATA.items) : [];
