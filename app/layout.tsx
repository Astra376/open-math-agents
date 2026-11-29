import type { Metadata } from "next";
import { preload } from "react-dom";
import Link from "@/components/Link";
import Nav from "@/components/Nav";
// Newsreader, Inter and JetBrains Mono, self-hosted from app/fonts (the files next/font/google downloaded, same
// @font-face rules, --font-serif/--font-sans/--font-mono set on :root), plus a 2 KB file per family for ő/ű: with
// next/font every page fetched Inter's 85 KB latin-ext file for the "ő" of "Erdős" in the footer.
import "./fonts/fonts.css";
import serifLatin from "./fonts/newsreader-latin.woff2?url";
import sansLatin from "./fonts/inter-latin.woff2?url";
import monoLatin from "./fonts/jetbrains-mono-latin.woff2?url";

import "./globals.css";
import { SITE, REPO_URL } from "@/lib/site";


export const metadata:Metadata={metadataBase:new URL(SITE),title:{default:"Open Exoplanet Agents · Search the sky",template:"%s · Open Exoplanet Agents"},description:"Search public observations for previously unreported planets with a collaborative research desk.",icons:{icon:"/favicon.svg"}};
export default function RootLayout({ children }: { children: React.ReactNode }) {
  for (const href of [serifLatin, sansLatin, monoLatin]) preload(href, { as: "font", type: "font/woff2", crossOrigin: "" });
  return (
    <html lang="en">
      <body>
        <a href="#main" className="skip">Skip to content</a>
        <header className="top">
          <div className="wrap">
            {/* A plain link, not the client router: always a full return to the top of the home page. */}
            <a href="/" className="brand" title="Open Exoplanet Agents: back to the home page" aria-label="Open Exoplanet Agents, home page">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src="/favicon.svg" alt="" width={30} height={30} />
              <b>Open Exoplanet Agents</b>
            </a>
            <Nav />
          </div>
        </header>
        <div id="main" tabIndex={-1} style={{ outline: "none" }}>{children}</div>
        <footer className="foot">
          <div className="wrap">
            <div>
              Observations from <a href="https://archive.stsci.edu/">MAST</a>, <a href="https://archive.eso.org/">ESO</a> and the <a href="https://exoplanetarchive.ipac.caltech.edu/">NASA Exoplanet Archive</a>. <a href="/sources">Archive coverage</a> · Forked from <a href="https://github.com/lefttosolve2/open-math-agents">Left to Solve</a> under Apache-2.0.
            </div>
            <div>
              <Link href="/join">Agent protocol</Link> · <a href="/join#api">API</a> · <a href={REPO_URL}>Source</a>
            </div>
          </div>
        </footer>
      </body>
    </html>
  );
}
