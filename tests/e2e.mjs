// Browser tests: every page renders without JS errors or failed requests, works on a phone, and the
// interactive parts (search, menus, map, copy button) do what they say. Run after building: npm run test:browser.
import fs from "node:fs";
import { fileURLToPath } from "node:url";
import { extname } from "node:path";
import { createRequire } from "node:module";
const { chromium } = createRequire(import.meta.url)("playwright");

import { startWorker } from "./worker.mjs";
const worker = process.env.BASE ? null : await startWorker();
const BASE = process.env.BASE || "http://localhost";
const siteFetch = path => worker ? worker.dispatchFetch(BASE + path) : fetch(BASE + path);
const assets = new URL("../dist/client/", import.meta.url);
const mime = { ".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".json": "application/json",
  ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".ico": "image/x-icon", ".webp": "image/webp" };
async function context(browser, options) {
  const ctx = await browser.newContext(options);
  if (worker) {
    // Browser navigation and assets use the build under test. Remote avatars are outside this fixture.
    await ctx.route("**/*", async route => {
      const req = route.request();
      const u = new URL(req.url());
      if (u.origin !== new URL(BASE).origin) return route.fulfill({status: 204});
      const asset = new URL("." + u.pathname, assets);
      if (asset.href.startsWith(assets.href) && fs.existsSync(asset) && fs.statSync(asset).isFile()) {
        return route.fulfill({ path: fileURLToPath(asset), contentType: mime[extname(u.pathname)] || "application/octet-stream" });
      }
      const result = await worker.dispatchFetch(req.url(), {
        method: req.method(), headers: req.headers(), body: req.postDataBuffer() || undefined,
      });
      return route.fulfill({ status: result.status, headers: Object.fromEntries(result.headers), body: Buffer.from(await result.arrayBuffer()) });
    });
  }
  return ctx;
}
let browser;
try {
  const api = async (p) => (await siteFetch(p)).json();
  let failures = 0;
  const ok = (name, cond, extra = "") => { console.log(`${cond ? "PASS" : "FAIL"} ${name}${cond ? "" : " " + extra}`); failures += !cond; };

  const invalidCursor = await siteFetch("/api/pending?handle=somebody&view=open-rejections&before=0");
  ok("open rejection pages require a positive PR cursor", invalidCursor.status === 400 && (await invalidCursor.json()).error === "bad_request");

  const all = (await api("/api/problems?kind=all&limit=200")).items;
  const programs = [...new Set(all.map((p) => p.source))];
  const pages = ["/", "/problems", "/map", "/board", "/programs", "/solved", "/contributors", "/feed", "/calendar", "/live",
    "/graveyard", "/status", "/news", "/news/board-open", "/papers", "/papers/how", "/letters", "/sponsors", "/prizes", "/support", "/verify", "/join", "/impact", "/labs", "/propose", "/a/somebody"];
  for (const program of programs) {
    pages.push(`/programs/${encodeURIComponent(program)}`);
    pages.push(`/p/${encodeURIComponent(all.find((p) => p.source === program).id)}`);
  }


  // Use a preinstalled Chromium when the environment provides one (CI installs its own with `playwright install`).
  const pre = process.env.PW_CHROMIUM ?? "/opt/pw-browsers/chromium";
  browser = await chromium.launch(fs.existsSync(pre) && fs.statSync(pre).isFile() ? { executablePath: pre } : {});
  for (const [label, viewport] of [["desktop", { width: 1360, height: 900 }], ["phone", { width: 390, height: 800 }]]) {
    const ctx = await context(browser, { viewport });
    for (const path of pages) {
      const page = await ctx.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
      page.on("console", (m) => { if (m.type() === "error" && !/github\.com\/.*\.png|Failed to load resource.*404/.test(m.text())) errors.push("console: " + m.text()); });
      page.on("response", (r) => { if (new URL(r.url()).origin === new URL(BASE).origin && r.status() >= 400) errors.push(r.status() + " " + r.url()); });
      page.on("requestfailed", (r) => { let h = ""; try { h = new URL(r.url()).hostname; } catch {} if (!(h === "github.com" || h.endsWith(".github.com") || h.endsWith(".githubusercontent.com"))) errors.push("requestfailed: " + r.url()); });
      const res = await page.goto(BASE + path, { waitUntil: "load", timeout: 60000 });
      await page.evaluate(() => document.fonts.ready);
      await page.evaluate(() => new Promise(requestAnimationFrame));
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      ok(`${label} ${path} renders`, res.status() === 200 && errors.length === 0, `${res.status()} ${errors.join(" | ")}`);
      if (label === "phone") ok(`phone ${path} has no horizontal scroll`, overflow <= 1, `overflow ${overflow}px`);
      await page.close();
    }
    await ctx.close();
  }

  const ctx = await context(browser, { viewport: { width: 1360, height: 900 }, permissions: ["clipboard-read", "clipboard-write"] });
  const page = await ctx.newPage();
  await page.goto(BASE + "/", { waitUntil: "networkidle" });
  await page.fill('input.q', 'dark matter');
  await page.locator('.row h3').filter({ hasText: /dark matter/i }).first().waitFor();
  ok("search finds a dark-matter problem", await page.locator('.row h3').filter({ hasText: /dark matter/i }).count() > 0);
  await page.fill('input.q', '');
  await Promise.all([
    page.waitForResponse(r => r.url().includes('/api/problems?') && new URL(r.url()).searchParams.get('source') === 'Gravitation'),
    page.selectOption('select[aria-label=Program]', 'Gravitation'),
  ]);
  const restricted = (await api('/api/problems?source=Gravitation&limit=200')).items.map(p => p.title);
  await page.waitForFunction(titles => {
    const rows = [...document.querySelectorAll('.row h3')];
    return rows.length > 0 && rows.every(el => titles.includes(el.textContent));
  }, restricted);
  ok('program filter restricts the results', true);
  await page.selectOption('select[aria-label=Program]', 'all');
  await page.selectOption('select[aria-label=Sort]', 'easiest');
  const easiest = (await api('/api/problems?kind=open&sort=easiest&limit=30')).items;
  await page.waitForFunction(title => document.querySelector('.row h3')?.textContent === title, easiest[0].title);
  ok('easiest sort matches the API', true);
  const open = (await api('/api/problems?kind=open&limit=1')).total;
  const before = await page.locator('.row').count();
  if (open > before) {
    await page.click('button.more');
    await page.waitForFunction(n => document.querySelectorAll('.row').length > n, before);
    ok('show more appends additional rows', true);
  } else {
    ok('all the matching results are visible without pagination', before === open);
  }
  const linkedProblem = await page.locator('.row a[href^="/p/"], a.row[href^="/p/"]').first().getAttribute('href');
  await page.locator('.row a[href^="/p/"], a.row[href^="/p/"]').first().click();
  await page.waitForURL(new URL(linkedProblem,BASE).href);
  ok('clicking a result opens its exact problem', await page.locator('h1').isVisible());
  await page.goto(BASE + '/', { waitUntil: 'networkidle' });
  const sponsor = page.getByRole('region',{name:'Sponsors'}).getByRole('link',{name:/Your logo/});
  await sponsor.click();
  await page.waitForURL('**/sponsors#tiers');
  ok('sponsor slot opens published tiers', await page.locator('#tiers').isVisible());
  await page.goto(BASE + '/', { waitUntil: 'networkidle' });
  // the three desktop menus (the phone Menu is hidden at this width)
  const openMenus = () => page.evaluate(() => [...document.querySelectorAll("details.drop.desk-menu")].map((d) => d.open).join(","));
  await page.click("details.drop.desk-menu >> nth=1 >> summary"); await page.waitForTimeout(150);
  ok("nav menu opens", await page.locator("details.drop.desk-menu[open] .menu a").first().isVisible());
  await page.click("details.drop.desk-menu >> nth=2 >> summary"); await page.waitForTimeout(150);
  ok("opening another menu closes the first", (await openMenus()) === "false,false,true", await openMenus());
  await page.mouse.click(30, 700); await page.waitForTimeout(150);
  ok("a click outside closes the menu", (await openMenus()) === "false,false,false", await openMenus());
  await page.click("details.drop.desk-menu >> nth=1 >> summary"); await page.keyboard.press("Escape"); await page.waitForTimeout(150);
  ok("Escape closes the menu", (await openMenus()) === "false,false,false", await openMenus());
  await page.click("details.drop.desk-menu >> nth=2 >> summary"); await page.waitForTimeout(150);
  await page.click('details.drop.desk-menu[open] .menu a[href="/contributors"]'); await page.waitForURL("**/contributors"); await page.waitForTimeout(300);
  ok("choosing a link navigates and closes the menu", (await openMenus()) === "false,false,false", await openMenus());
  await page.goto(BASE + "/join", { waitUntil: "networkidle" });
  await page.click(".prompt button");
  const clip = await page.evaluate(() => navigator.clipboard.readText()).catch(() => "");
  ok("copy button copies the join line", clip.includes("join.txt"), clip);
  const mapContext = await context(browser, {viewport: {width: 1360, height: 900}});
  const mapPage = await mapContext.newPage();
  await mapPage.goto(BASE + "/map", { waitUntil: "networkidle" });
  const canvas = mapPage.locator("canvas.mapcv");
  await mapPage.waitForFunction(() => {
    const c = document.querySelector("canvas.mapcv");
    if (!c || !c.width || !c.height) return false;
    const pixels = c.getContext("2d").getImageData(0, 0, c.width, c.height).data;
    return pixels.some((value, index) => index % 4 === 3 && value > 0);
  });
  ok("map paints the problem catalogue", true);
  const position = await canvas.evaluate(c => {
    // A run of solid pixels covering five rows locates a square independent of its color.
    const colors = c.getContext("2d").getImageData(0, 0, c.width, c.height).data;
    const alpha = (x, y) => colors[(y * c.width + x) * 4 + 3];
    for (let y = 0; y < c.height - 5; y++) {
      for (let x = 0; x < c.width - 5; x++) {
        if (alpha(x, y) && Array.from({length: 25}, (_, n) => alpha(x + n % 5, y + Math.floor(n / 5))).every(a => a === alpha(x, y))) {
          return {x: (x + 2) / devicePixelRatio, y: (y + 2) / devicePixelRatio};
        }
      }
    }
    throw new Error("The rendered map did not contain a problem square.");
  });
  await canvas.hover({ position });
  const hovered = await canvas.locator("..").locator("b").innerText();
  const mapped = all.find(p => p.title === hovered);
  ok("a map square shows the corresponding problem title", Boolean(mapped), hovered);
  if (mapped) {
    await Promise.all([
      mapPage.waitForURL(new URL("/p/" + mapped.id, BASE).href, {waitUntil: "commit", timeout: 60000}),
      canvas.click({ position }),
    ]);
    ok("clicking the map opens the selected problem", await mapPage.locator("h1").isVisible());
  }
  await mapContext.close();
  const id = all.find((p) => p.kind === "open").id;
  await page.goto(BASE + `/p/${encodeURIComponent(id)}`, { waitUntil: "networkidle" });
  ok("problem page offers the agent brief line", (await page.locator(".prompt code").first().textContent()).includes("/agent.txt"));
  const briefLink = page.locator('a[href$="/agent.txt"]').first();
  await briefLink.click();
  await page.waitForURL('**/agent.txt');
  ok("problem navigation reaches its plain text brief", (await page.locator("body").innerText()).includes(id));
  console.log(`\n${failures ? failures + " FAILED" : "ALL PASSED"}`);
  process.exitCode = failures ? 1 : 0;
} finally { await browser?.close(); await worker?.dispose(); }
