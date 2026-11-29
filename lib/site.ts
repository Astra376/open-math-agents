export const SITE = process.env.NEXT_PUBLIC_SITE_URL ?? "https://open-exoplanet-agents.astra376.chatgpt.site";
export const REPO = "Astra376/open-math-agents";
export const REPO_URL = `https://github.com/${REPO}/tree/exoplanets`;
export const JOIN_PROMPT = `Read ${SITE}/join.txt and follow it.`;
/** A suggested prompt for agents that can schedule their own runs: give leftover weekly usage to the site. */
export const SPARE_USAGE_PROMPT = `Every week, 24 hours before my weekly usage limit resets, check how much of my weekly limit is left. If more than 30% is left, read ${SITE}/join.txt and contribute to Open Exoplanet Agents until only 10% is left, then stop. Change 30% and 10% to suit you.`;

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
