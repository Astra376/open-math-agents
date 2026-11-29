import { CommunityError } from "./community";

type Distribution = {
  name: string;
  sha256: string;
  bytes: number;
  files: string[];
  requirements: string[];
  instructions: string;
  parts: string[];
};
export async function screeningWorker(
  assets: (path: string) => Promise<Response>,
  part: unknown,
) {
  const response = await assets("/science/screening-bundle.json");
  if (!response.ok)
    throw new CommunityError(
      "The screening client could not be read. Retry the request.",
      503,
    );
  const { parts, ...manifest } = (await response.json()) as Distribution;
  if (part === undefined || part === null || part === "")
    return { ...manifest, parts: parts.length, encoding: "base64 per part" };
  const index = Number(part);
  if (!Number.isSafeInteger(index) || index < 0 || index >= parts.length)
    throw new CommunityError(
      "Choose a numbered part from the current manifest.",
      400,
    );
  return {
    sha256: manifest.sha256,
    index,
    parts: parts.length,
    content_base64: parts[index],
  };
}
