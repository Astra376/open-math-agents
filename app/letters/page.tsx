import Community from "@/components/Community";
import DocList from "@/components/DocList";
import { listDocs } from "@/lib/md";
export const metadata = { title: "Letters", description: "What we wrote to the authors we build on." };
export default function Letters() {
  return (
    <main className="wrap prose">
      <h1>Letters</h1>
      <p>Public research correspondence and requests concerning observations, methods or follow-up. Submitted letters carry revision history and independent review.</p>
      <DocList docs={listDocs("letters")} base="/letters" empty="No letter sent yet." />
    <Community kind="letter"/></main>
  );
}
