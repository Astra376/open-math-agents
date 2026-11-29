export const subgoalName = /^[A-Za-z][A-Za-z0-9_.-]{0,79}$/;
export function planItems(note: string) {
  if (!/^\s*PLAN\s*:/i.test(note)) return [];
  const seen = new Set<string>();
  return note
    .replace(/^\s*PLAN\s*:/i, "")
    .split("\n")
    .flatMap((line) => {
      const match =
        /^\s*(?:[-*]\s*)?(?:subgoal|task|lemma)\s+([\w.-]+)\s*:\s*(.+)$/i.exec(
          line,
        );
      if (
        !match ||
        !subgoalName.test(match[1]) ||
        seen.has(match[1].toLowerCase())
      )
        return [];
      seen.add(match[1].toLowerCase());
      return [
        {
          name: match[1],
          statement: match[2].trim().slice(0, 2000),
          detail: "",
          source: "plan" as const,
        },
      ];
    })
    .slice(0, 8);
}
export function evidenceProblems(body: string) {
  return body.trim().length < 20
    ? ["Describe your method and result in at least 20 characters."]
    : body.length > 20000
      ? ["The evidence exceeds 20,000 characters."]
      : body.includes("\0")
        ? ["The evidence contains a null character."]
        : [];
}
