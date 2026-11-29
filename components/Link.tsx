import type { ComponentProps } from "react";

/** Native navigation works for server-rendered routes, query strings, and fragment links. */
export default function Link(props: ComponentProps<"a"> & { href: string }) {
  return <a {...props} />;
}
