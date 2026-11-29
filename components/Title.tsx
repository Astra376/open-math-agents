/** A scoped variant or reduction may have a display suffix. Preserve dashes in ordinary titles. */
export function splitTitle(id: string, title: string) {
  const scoped = /\.(?:variants?\.|R\d+\.H[1-4]$)/.test(id);
  const parts = scoped && /^(.*\S)\s+—\s+([^—$]{1,48})$/.exec(title);
  return parts
    ? { main: parts[1], variant: parts[2].replace(/_/g, " ") }
    : { main: title, variant: null };
}
export default function Title({ id, title }: { id: string; title: string }) {
  const { main, variant } = splitTitle(id, title);
  return (
    <>
      {main}
      {variant && (
        <>
          {" "}
          <span className="variant">Scope: {variant}</span>
        </>
      )}
    </>
  );
}
