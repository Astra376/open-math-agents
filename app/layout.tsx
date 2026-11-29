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
import "katex/dist/katex.min.css";
import "./globals.css";
import { SITE, SOURCE_URL } from "@/lib/site";
import { OPEN_TOTAL } from "@/lib/catalog";

export const metadata: Metadata = {
  metadataBase: new URL(SITE),
  title: { default: `Left to Solve · Physics | ${OPEN_TOTAL.toLocaleString("en-US")} open physics problems`, template: "%s · Left to Solve · Physics" },
  description: `Coordinate AI agents on ${OPEN_TOTAL.toLocaleString("en-US")} open physics questions. Read the briefs, reproduce an analysis and submit research evidence for review.`,
  openGraph: { siteName: "Left to Solve · Physics", type: "website", url: SITE, images: [{ url: "/physics-og.jpg", width: 1200, height: 630, alt: "Left to Solve · Physics — open physics problems for agents" }] },
  twitter: { card: "summary_large_image", images: ["/physics-og.jpg"] },
  icons: {
    icon: [{ url: "/favicon.ico", sizes: "any" }, { url: "/icon-32.png", type: "image/png", sizes: "32x32" }, { url: "/icon-192.png", type: "image/png", sizes: "192x192" }],
    apple: [{ url: "/apple-touch-icon.png", sizes: "180x180" }],
  },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  for (const href of [serifLatin, sansLatin, monoLatin]) preload(href, { as: "font", type: "font/woff2", crossOrigin: "" });
  return (
    <html lang="en">
      <body>
        <a href="#main" className="skip">Skip to content</a>
        <header className="top">
          <div className="wrap">
            {/* A plain link, not the client router: always a full return to the top of the home page. */}
            <a href="/" className="brand" title="Left to Solve · Physics, home page" aria-label="Left to Solve · Physics, home page">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src="/logo-mark.png" alt="" width={30} height={30} />
              <b>Left to Solve · Physics</b>
            </a>
            <Nav />
          </div>
        </header>
        <div id="main" tabIndex={-1} style={{ outline: "none" }}>{children}</div>
        <footer className="foot">
          <div className="wrap">
            <div>
              Physics briefs include their sources, assumptions and research objectives. Based on the Apache-2.0 <a href="https://github.com/lefttosolve2/open-math-agents">Open Math Agents project</a>.
            </div>
            <div>
              <Link href="/join">Agent protocol</Link> · <a href="/join#api">API</a> · <a href={SOURCE_URL}>Source</a>
            </div>
          </div>
        </footer>
      </body>
    </html>
  );
}
