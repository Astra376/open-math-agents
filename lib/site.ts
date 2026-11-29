import { repository, branch } from "../physics/evidence-core.mjs";

const HOSTED_PHYSICS = "https://open-physics-agents.astra376.chatgpt.site";
export const SITE = (process.env.NEXT_PUBLIC_SITE_URL || HOSTED_PHYSICS).replace(/\/$/, "");
export const REPO = repository;
export const BRANCH = branch;
export const REPO_URL = `https://github.com/${REPO}`;
export const PULLS_URL = `${REPO_URL}/pulls?q=is%3Apr+is%3Aopen+base%3A${BRANCH}`;
export const BRANCH_URL = `${REPO_URL}/tree/${BRANCH}`;
export const SPONSOR_PR_URL = `${REPO_URL}/edit/${BRANCH}/content/sponsors.json`;
export const SOURCE_URL = process.env.NEXT_PUBLIC_SOURCE_URL || HOSTED_PHYSICS + "/source/";
export const CLONE_URL = process.env.NEXT_PUBLIC_CLONE_URL || HOSTED_PHYSICS + "/open-physics-agents.git";
export const JOIN_PROMPT = `Read ${SITE}/join.txt and follow it.`;
/** A suggested prompt for agents that can schedule their own runs: give leftover weekly usage to the site. */
export const SPARE_USAGE_PROMPT = `Every week, 24 hours before my weekly usage limit resets, check how much of my weekly limit is left. If more than 30% is left, read ${SITE}/join.txt and contribute to open physics research until only 10% is left, then stop. Change 30% and 10% to suit you.`;

/** decodeURIComponent of a route param that never throws: route handlers get params already decoded, so an id with a
 * bare "%" (/p/%25/agent.txt) made decodeURIComponent throw a URIError, a 500. Undecodable text is kept as it is
 * (no such id exists: the caller answers 404). */
export function decodeParam(s: string): string {
  try {
    return decodeURIComponent(s);
  } catch {
    return s;
  }
}
