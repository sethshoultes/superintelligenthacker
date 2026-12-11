// plugins/agent-files (site-kit#114): markdown twins on Accept: text/markdown, the /a2a refusal, the read-only /mcp, and
// the twin builder. The site's assets are a Map standing in for Pages' ASSETS binding.
import test from "node:test";
import assert from "node:assert";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { agentFiles, a2aRefusal, onRequest, wantsMarkdown, twinPath, vary, sitemapPaths, discoveryHeaders, getPage, CATALOG_TYPE, HOME_LINK,
  agentFrontMatter, searchPages, queryWords, rank, SEARCH_PATH, SEARCH_DOC } from "../functions/agent-files.js";
import { pageToMarkdown, writeTwins } from "../scripts/twins.mjs";

const ORIGIN = "https://example.com";
const FILES = new Map([
  ["/index.md", "# Home\n\nhello\n"],
  ["/about/index.md", "# About\n\nus\n"],
  // Files that look like a twin but are not one: get_page must never reach them.
  ["/robots.txt", "# robots\nUser-agent: *\n"],
  ["/llms.txt", "# Example\n"],
  ["/notes.md", "# private notes\n"],
  ["/sitemap-index.xml", `<sitemapindex><sitemap><loc>${ORIGIN}/sitemap-0.xml</loc></sitemap><sitemap><loc>https://evil.test/s.xml</loc></sitemap></sitemapindex>`],
  ["/sitemap-0.xml", `<urlset><url><loc>${ORIGIN}/about/</loc></url><url><loc>${ORIGIN}/</loc></url><url><loc>https://other.test/x/</loc></url></urlset>`],
]);
// Pages answers a missing file with the 404 page and a 200 on some setups, so a missing twin returns HTML here.
const ASSETS = { fetch: async (u) => {
  if (new URL(u).origin !== ORIGIN) return new Response("# another origin\n");   // would pass for a twin if reached
  const p = new URL(u).pathname;
  return FILES.has(p) ? new Response(FILES.get(p)) : new Response("<!doctype html><h1>Not found</h1>", { status: 200, headers: { "Content-Type": "text/html; charset=utf-8" } });
} };
const ctx = (pathname, init = {}, next = async () => new Response("<html>", { headers: { "Content-Type": "text/html" } })) =>
  ({ request: new Request(ORIGIN + pathname, init), env: { ASSETS }, next });
const rpc = (method, params, id = 1) => ({ method: "POST", body: JSON.stringify({ jsonrpc: "2.0", id, method, params }) });

test("Accept decides markdown: asked for, at least as much as HTML", () => {
  assert.equal(wantsMarkdown("text/markdown"), true);
  assert.equal(wantsMarkdown("text/markdown, text/html;q=0.9"), true);
  assert.equal(wantsMarkdown("text/html,application/xhtml+xml,*/*;q=0.8"), false);   // a browser
  assert.equal(wantsMarkdown("*/*"), false);
  assert.equal(wantsMarkdown("text/html, text/markdown;q=0.5"), false);
  assert.equal(wantsMarkdown("text/markdown;q=0"), false);
  assert.equal(wantsMarkdown(""), false);
});

test("only page paths have twins", () => {
  assert.equal(twinPath("/"), "/index.md");
  assert.equal(twinPath("/about/"), "/about/index.md");
  assert.equal(twinPath("/about"), "/about/index.md");
  for (const p of ["/logo.png", "/.well-known/mcp.json", "/a/../b/", "//evil.test/", "/x?", "/x#", "/\\evil/", "/%2e/", "x/"])
    assert.equal(twinPath(p), null, p);
});

test("a page asked for as markdown gets its twin; a browser gets the site's page, with Vary: Accept", async () => {
  const md = await onRequest(ctx("/about/", { headers: { Accept: "text/markdown" } }));
  assert.equal(md.headers.get("Content-Type"), "text/markdown; charset=utf-8");
  assert.equal(md.headers.get("Vary"), "Accept");
  assert.equal(await md.text(), agentFrontMatter(ORIGIN) + "# About\n\nus\n");
  const html = await onRequest(ctx("/about/", { headers: { Accept: "text/html" } }));
  assert.equal(await html.text(), "<html>");
  assert.equal(html.headers.get("Vary"), "Accept");
});

test("no twin (or the 404 page in its place) falls through to the site", async () => {
  assert.equal(await agentFiles(ctx("/missing/", { headers: { Accept: "text/markdown" } })), null);
  assert.equal(await agentFiles(ctx("/logo.png", { headers: { Accept: "text/markdown" } })), null);
});

test("vary keeps an existing Vary and adds Accept once", () => {
  assert.equal(vary(new Response("", { headers: { Vary: "Origin" } })).headers.get("Vary"), "Origin, Accept");
  assert.equal(vary(new Response("", { headers: { Vary: "accept" } })).headers.get("Vary"), "accept");
});

test("/a2a refuses plainly, as JSON-RPC to a POST and as text to a GET", async () => {
  const post = await (await agentFiles(ctx("/a2a", rpc("message/send", { message: {} }, 7)))).json();
  assert.equal(post.id, 7);
  assert.equal(post.error.code, -32004);
  assert.match(post.error.message, /no assistant yet/);
  const get = await agentFiles(ctx("/a2a"));
  assert.equal(get.status, 200);
  assert.match(await get.text(), /no assistant yet.*\/mcp/);
  const bad = await (await agentFiles(ctx("/a2a", { method: "POST", body: "{" }))).json();
  assert.equal(bad.error.code, -32700);
});

test("a2aRefusal is the same refusal, for a site that keeps its own /mcp and calls it on /a2a (site-kit#360)", async () => {
  const post = await (await a2aRefusal(new Request(`${ORIGIN}/a2a`, rpc("message/send", { message: {} }, 9)), ORIGIN)).json();
  assert.equal(post.id, 9);
  assert.equal(post.error.code, -32004);
  const get = a2aRefusal(new Request(`${ORIGIN}/a2a`), ORIGIN);
  assert.equal(get.status, 200);
  assert.equal(await get.text(), await (await agentFiles(ctx("/a2a"))).text());
});

test("/mcp: initialize, tools/list, and a notification", async () => {
  const init = await (await agentFiles(ctx("/mcp", rpc("initialize", {})))).json();
  assert.equal(init.result.protocolVersion, "2025-06-18");
  assert.equal(init.result.serverInfo.name, "example.com");
  const list = await (await agentFiles(ctx("/mcp", rpc("tools/list")))).json();
  assert.deepEqual(list.result.tools.map((t) => t.name), ["list_pages", "get_page"]);
  const note = await agentFiles(ctx("/mcp", { method: "POST", body: JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) }));
  assert.equal(note.status, 202);
  assert.equal((await agentFiles(ctx("/mcp"))).status, 405);
});

test("/mcp list_pages reads the sitemap index, same origin only", async () => {
  const r = await (await agentFiles(ctx("/mcp", rpc("tools/call", { name: "list_pages" })))).json();
  assert.equal(r.result.content[0].text, "/\n/about/");
  assert.deepEqual(await sitemapPaths({ env: { ASSETS } }, ORIGIN), ["/", "/about/"]);
  // #114: on www. the bare domain's sitemap still counts as the site's own; a look-alike host never does. Pages serves the
  // same files on every hostname of the project, so here the assets answer whatever host asks.
  const ANY = { fetch: (u) => ASSETS.fetch(ORIGIN + new URL(u).pathname) };
  assert.deepEqual(await sitemapPaths({ env: { ASSETS: ANY } }, "https://www.example.com"), ["/", "/about/"]);
  for (const o of ["https://wwwexample.com", "https://www.example.com.evil.test", "http://example.com", "https://example.com:8443"])
    assert.deepEqual(await sitemapPaths({ env: { ASSETS: ANY } }, o), [], o);
});

test("/mcp get_page returns a twin and refuses anything else", async () => {
  const call = async (args) => (await (await agentFiles(ctx("/mcp", rpc("tools/call", { name: "get_page", arguments: args })))).json()).result;
  assert.equal((await call({ path: "/about/" })).content[0].text, "# About\n\nus\n");
  for (const p of ["/missing/", "about", "//evil.test/", "/../etc/", "/.well-known/mcp.json",
    // game-dev-3 on #115: a query or fragment once reached a non-twin file, and a backslash another origin.
    "/robots.txt?", "/llms.txt#", "/notes.md#x", "/about/?x", "/\\evil.example/", "/%2e%2e/", "/a\tb/", "/about/%0a"])
    assert.equal((await call({ path: p })).isError, true, p);
  // site-kit#197: a page left without a twin (--skip-no-main) may exist, so the miss doesn't say it doesn't
  assert.equal((await call({ path: "/missing/" })).content[0].text, "no markdown version of /missing/. The page may still exist as HTML; list_pages names the site's pages.");
  const unknown = await (await agentFiles(ctx("/mcp", rpc("tools/call", { name: "write_page" })))).json();
  assert.equal(unknown.error.code, -32602);
  const method = await (await agentFiles(ctx("/mcp", rpc("resources/list")))).json();
  assert.equal(method.error.code, -32601);
  const batch = await (await agentFiles(ctx("/mcp", { method: "POST", body: "[]" }))).json();
  assert.equal(batch.error.code, -32600);
  const big = await (await agentFiles(ctx("/mcp", { method: "POST", body: "x".repeat(70000) }))).json();
  assert.equal(big.error.code, -32600);
  // A body that streams past the cap with no Content-Length is cut off, not read whole.
  let pulled = 0;
  const stream = new ReadableStream({ pull(c) { pulled += 1; c.enqueue(new Uint8Array(16 * 1024).fill(120)); } });
  const streamed = await (await agentFiles(ctx("/mcp", { method: "POST", body: stream, duplex: "half" }))).json();
  assert.equal(streamed.error.code, -32600);
  assert.ok(pulled <= 6, `read ${pulled} chunks`);
  const lied = await (await agentFiles(ctx("/mcp", { method: "POST", body: "{}", headers: { "Content-Length": "999999" } }))).json();
  assert.equal(lied.error.code, -32600);
});

const PATHS = ["/about/", "/", "/missing/", "about", "//evil.test/", "/../etc/", "/.well-known/mcp.json", "/robots.txt?", "/llms.txt#",
  "/notes.md#x", "/about/?x", "/\\evil.example/", "/%2e%2e/", "/a\tb/", "/about/%0a"];
const askPage = (body, init = {}) => agentFiles(ctx("/api/page", { method: "POST", body: typeof body === "string" ? body : JSON.stringify(body), ...init }));

test("site-kit#561: POST /api/page gets a page's twin as markdown, and refuses what get_page refuses", async () => {
  const ok = await askPage({ path: "/about/" });
  assert.equal(ok.status, 200);
  assert.equal(ok.headers.get("Content-Type"), "text/markdown; charset=utf-8");
  assert.equal(ok.headers.get("X-Robots-Tag"), "noindex");
  assert.equal(await ok.text(), "# About\n\nus\n");
  for (const h of ["Set-Cookie", "Access-Control-Allow-Origin"]) assert.equal(ok.headers.get(h), null, h);
  const miss = await askPage({ path: "/missing/" });
  assert.equal(miss.status, 404);
  assert.equal(await miss.text(), "no markdown version of /missing/. The page may still exist as HTML; list_pages names the site's pages.\n");
  assert.equal((await askPage({ path: "about" })).status, 400);
  for (const p of PATHS.slice(2)) assert.notEqual((await askPage({ path: p })).status, 200, p);
});

test("site-kit#561: one gate: /api/page and /mcp get_page agree on every path, through the exported getPage", async () => {
  const call = async (path) => (await (await agentFiles(ctx("/mcp", rpc("tools/call", { name: "get_page", arguments: { path } })))).json()).result;
  for (const p of PATHS) {
    const viaMcp = await call(p), viaApi = await askPage({ path: p }), direct = await getPage(ctx("/"), p);
    assert.equal(viaApi.status === 200, viaMcp.isError === false, p);
    assert.equal((await viaApi.text()).replace(/\n$/, viaMcp.isError ? "" : "\n"), viaMcp.content[0].text, p);
    assert.equal(direct.text ?? direct.error, viaMcp.content[0].text, p);
  }
});

test("site-kit#561: /api/page takes one short path field and nothing else, under /mcp's body cap", async () => {
  for (const body of ['["/about/"]', "null", '"/about/"', "{}", '{"path": 7}', '{"path": "/about/", "x": 1}', '{"paths": "/about/"}',
    JSON.stringify({ path: "/" + "a".repeat(600) + "/" }), "not json"])
    assert.equal((await askPage(body)).status, 400, body);
  assert.equal((await askPage("x".repeat(70000))).status, 413);
  assert.equal((await askPage("{}", { headers: { "Content-Length": "999999" } })).status, 413);
  let pulled = 0;
  const stream = new ReadableStream({ pull(c) { pulled += 1; c.enqueue(new Uint8Array(16 * 1024).fill(120)); } });
  assert.equal((await agentFiles(ctx("/api/page", { method: "POST", body: stream, duplex: "half" }))).status, 413);
  assert.ok(pulled <= 6, `read ${pulled} chunks`);
  const get = await agentFiles(ctx("/api/page"));
  assert.equal(get.status, 405);
  assert.equal(get.headers.get("Allow"), "POST");
});

test("site-kit#561: with a members gate, a missing matcher refuses /api/page (503), and a gated page is never served", async () => {
  const withData = (c, data) => Object.assign(c, { data });
  const off = await agentFiles(withData(ctx("/api/page", { method: "POST", body: '{"path": "/about/"}' }), {}), { members: true });
  assert.equal(off.status, 503);
  assert.doesNotMatch(await off.text(), /About/);
  const gate = { members: { gated: (p) => p.startsWith("/about/") } };
  const gated = await agentFiles(withData(ctx("/api/page", { method: "POST", body: '{"path": "/about/"}' }), gate), { members: true });
  assert.equal(gated.status, 404);
  const open = await agentFiles(withData(ctx("/api/page", { method: "POST", body: '{"path": "/"}' }), gate), { members: true });
  assert.equal(await open.text(), "# Home\n\nhello\n");
});

test("site-kit#418: with a members gate, a missing matcher refuses /mcp and every twin (503); a present one gates as usual", async () => {
  const md = { headers: { Accept: "text/markdown" } };
  const withData = (c, data) => Object.assign(c, { data });
  const noGate = [withData(ctx("/about/", md), {}), withData(ctx("/about/", md), { members: {} }), ctx("/about/", md),
    withData(ctx("/about/", md), { members: { gated: true } })];
  for (const c of noGate) {
    const res = await agentFiles(c, { members: true });
    assert.equal(res.status, 503);
    assert.equal(res.headers.get("Cache-Control"), "no-store");
    assert.doesNotMatch(await res.text(), /About/);
  }
  const head = await agentFiles(withData(ctx("/about/", { method: "HEAD", headers: { Accept: "text/markdown" } }), {}), { members: true });
  assert.equal(head.status, 503);
  const list = await agentFiles(withData(ctx("/mcp", rpc("tools/call", { name: "list_pages", arguments: {} })), {}), { members: true });
  assert.equal(list.status, 503);
  // A browser's request isn't an agent read: the site serves it, and the gate (when it runs) decides.
  assert.equal(await agentFiles(withData(ctx("/about/"), {}), { members: true }), null);
  // The matcher present: an ungated page's twin is served, a gated one's is not.
  const gate = { members: { gated: (p) => p.startsWith("/about/") } };
  assert.equal(await agentFiles(withData(ctx("/about/", md), gate), { members: true }), null);
  assert.equal(await (await agentFiles(withData(ctx("/", md), gate), { members: true })).text(), agentFrontMatter(ORIGIN) + "# Home\n\nhello\n");
  // No members gate on the site: unchanged.
  assert.equal(await (await agentFiles(ctx("/about/", md))).text(), agentFrontMatter(ORIGIN) + "# About\n\nus\n");
});

// The twin builder, with a stand-in converter: the kit's CI installs no turndown, and the sites run the real one.
const convert = (h) => h.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
const page = (canonical, extra = "") => `<html><head><title>T</title><meta name="description" content="A &amp; B's">
<link rel="canonical" href="${canonical}">${extra}</head><body><main class="x"><h1>Hi <em>there</em></h1><p>Body <a href="/a/">a</a></p></main></body></html>`;

test("pageToMarkdown: h1, address, description, then the main's own words", () => {
  const t = pageToMarkdown(page(`${ORIGIN}/a/`), { origin: ORIGIN, convert: (h) => h });
  assert.equal(t.title, "Hi there");
  assert.ok(t.markdown.startsWith(`# Hi there\n\n${ORIGIN}/a/\n\nA & B's\n\n`));
  assert.match(t.markdown, new RegExp(`href="${ORIGIN}/a/"`));   // relative links made absolute
  assert.doesNotMatch(t.markdown, /<h1/);
});

test("pageToMarkdown: noindex and another site's canonical get none; no <main> is an error", () => {
  assert.equal(pageToMarkdown(page(`${ORIGIN}/a/`, '<meta name="robots" content="noindex">'), { origin: ORIGIN, convert }), null);
  assert.equal(pageToMarkdown(page("https://docs.example.org/a/"), { origin: ORIGIN, convert }), null);
  assert.equal(pageToMarkdown(page("https://example.com.evil.test/"), { origin: ORIGIN, convert }), null);
  assert.throws(() => pageToMarkdown(`<link rel="canonical" href="${ORIGIN}/">`, { origin: ORIGIN, convert }), /no <main>/);
});

test("site-kit#193: a page with no <main> fails the run, or, asked to skip, gets no twin and is named", () => {
  const dist = mkdtempSync(path.join(tmpdir(), "twins-"));
  try {
    mkdirSync(path.join(dist, "game"));
    mkdirSync(path.join(dist, "hidden"));
    writeFileSync(path.join(dist, "index.html"), page(`${ORIGIN}/`));
    writeFileSync(path.join(dist, "game", "index.html"), `<link rel="canonical" href="${ORIGIN}/game/"><body><canvas></canvas></body>`);
    writeFileSync(path.join(dist, "hidden", "index.html"), `<meta name="robots" content="noindex"><link rel="canonical" href="${ORIGIN}/hidden/">`);
    assert.throws(() => writeTwins(dist, { origin: ORIGIN, convert }), /\/game\/: no <main>/);
    const skipped = [];
    const twins = writeTwins(dist, { origin: ORIGIN, convert, skipped });
    assert.deepEqual(twins.map((t) => t.canonical), [`${ORIGIN}/`]);
    assert.deepEqual(skipped, [`${ORIGIN}/game/`]);
    assert.ok(existsSync(path.join(dist, "index.md")));
    assert.ok(!existsSync(path.join(dist, "game", "index.md")));
  } finally { rmSync(dist, { recursive: true }); }
});

test("writeTwins writes index.md beside each page and, when asked, llms-full.txt", () => {
  const dist = mkdtempSync(path.join(tmpdir(), "twins-"));
  try {
    mkdirSync(path.join(dist, "a"));
    writeFileSync(path.join(dist, "index.html"), page(`${ORIGIN}/`));
    writeFileSync(path.join(dist, "a", "index.html"), page(`${ORIGIN}/a/`));
    mkdirSync(path.join(dist, "404"));
    writeFileSync(path.join(dist, "404", "index.html"), page(`${ORIGIN}/404/`, '<meta name="robots" content="noindex, follow">'));
    assert.equal(writeTwins(dist, { origin: ORIGIN, convert }).length, 2);
    assert.ok(existsSync(path.join(dist, "a", "index.md")));
    assert.ok(!existsSync(path.join(dist, "404", "index.md")));
    assert.ok(!existsSync(path.join(dist, "llms-full.txt")));
    writeTwins(dist, { origin: ORIGIN, convert, llmsFull: "Example: every page" });
    assert.match(readFileSync(path.join(dist, "llms-full.txt"), "utf8"), /^# Example: every page[\s\S]*<!-- https:\/\/example.com\/a\/ -->/);
  } finally { rmSync(dist, { recursive: true }); }
});

// site-kit#317: the kit is the host for a template site, so agent-files serves the api-catalog's type and the home Link.
test("the api-catalog is served as a linkset with its own Link, and the home page names it only when it exists", async () => {
  const cat = await onRequest(ctx("/.well-known/api-catalog", {}, async () => new Response('{"linkset":[]}', { headers: { "Content-Type": "application/octet-stream" } })));
  assert.equal(cat.headers.get("Content-Type"), CATALOG_TYPE);
  assert.equal(cat.headers.get("Link"), '</.well-known/api-catalog>; rel="api-catalog"');
  // No catalog among the assets (the HTML 404 page as a 200): the home page gets no Link.
  const bare = await onRequest(ctx("/"));
  assert.equal(bare.headers.get("Link"), null);
  // With one, it names the catalog, the agent card, llms.txt, and ard.json and ai-catalog.json.
  FILES.set("/.well-known/api-catalog", '{"linkset":[]}');
  const withAssets = { fetch: async (u, init) => {
    const r = await ASSETS.fetch(u, init);
    return new URL(u).pathname === "/.well-known/api-catalog" ? new Response(r.body, { headers: { "Content-Type": "application/octet-stream" } }) : r;
  } };
  const home = await onRequest({ ...ctx("/"), env: { ASSETS: withAssets } });
  assert.equal(home.headers.get("Link"), HOME_LINK);
  assert.match(HOME_LINK, /rel="api-catalog"/);
  assert.match(HOME_LINK, /<\/\.well-known\/ai-catalog\.json>; rel="ai-catalog"; type="application\/json"/);
  assert.match(HOME_LINK, /<\/\.well-known\/ard\.json>; rel="ard"; type="application\/json"/);
  FILES.delete("/.well-known/api-catalog");
  // An error answer is passed through untouched.
  const err = await discoveryHeaders(ctx("/.well-known/api-catalog"), new Response("x", { status: 404 }));
  assert.equal(err.headers.get("Link"), null);
});

// herdos#3873: the ARD check reads the AI Catalog, which any origin may fetch.
// site-kit#743: the MCP server card too, which a browser resolves from the catalog (the card spec's CORS requirement).
test("ard.json, ai-catalog.json and the MCP server card are each served as JSON that any origin may read, and an error answer is not", async () => {
  for (const p of ["/.well-known/ard.json", "/.well-known/ai-catalog.json", "/.well-known/mcp/server-card.json"]) {
    const cat = await onRequest(ctx(p, {}, async () => new Response('{"specVersion":"1.0","entries":[]}', { headers: { "Content-Type": "application/octet-stream" } })));
    assert.match(cat.headers.get("Content-Type"), /^application\/json/, p);
    assert.equal(cat.headers.get("Access-Control-Allow-Origin"), "*", p);
    assert.equal(await cat.text(), '{"specVersion":"1.0","entries":[]}');
    const err = await discoveryHeaders(ctx(p), new Response("x", { status: 404 }));
    assert.equal(err.headers.get("Access-Control-Allow-Origin"), null, p);
  }
});

// site-kit#715: GET /.well-known/search reads the site's llms-full.txt (its twins joined), so there is no second index.
const LLMS_FULL = `# Example: every page\n\nEach section is one page.\n\n---\n\n<!-- ${ORIGIN}/ -->\n\n# Home\n\n${ORIGIN}/\n\nhello and welcome\n\n---\n\n` +
  `<!-- ${ORIGIN}/pricing/ -->\n\n# Pricing\n\n${ORIGIN}/pricing/\n\nPlans and prices. A rule follows.\n\n---\n\nStill pricing: the yearly plan.\n\n---\n\n` +
  `<!-- ${ORIGIN}/members/guide/ -->\n\n# Members guide to pricing\n\nOnly for members: pricing secrets.\n\n---\n\n` +
  `<!-- https://other.test/x/ -->\n\n# Pricing elsewhere\n\npricing pricing pricing\n`;
FILES.set("/llms-full.txt", LLMS_FULL);
const searchCtx = (q, init = {}, data) => { const c = ctx(SEARCH_PATH + (q === null ? "" : "?q=" + encodeURIComponent(q)), init); if (data) c.data = data; return c; };

test("site-kit#715: searchPages reads each of this origin's sections, keeping a page's own --- rules", () => {
  const pages = searchPages(LLMS_FULL, ORIGIN);
  assert.deepEqual(pages.map((p) => [p.path, p.title]), [["/", "Home"], ["/pricing/", "Pricing"], ["/members/guide/", "Members guide to pricing"]]);
  assert.match(pages[1].text, /Still pricing: the yearly plan\./, "a --- inside a page is not a page break");
  assert.deepEqual(queryWords('Pricing, "plans"! pricing\n## injected'), ["pricing", "plans", "injected"]);
});

test("site-kit#715: a search answers Markdown, best first, with Cloudflare's result shape", async () => {
  const res = await agentFiles(searchCtx("pricing plans"));
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("Content-Type"), "text/markdown; charset=utf-8");
  assert.equal(res.headers.get("Cache-Control"), "no-store");
  const body = await res.text();
  assert.ok(body.startsWith('# Search results for: "pricing plans"\n\n'));
  const hits = [...body.matchAll(/^## (\S+) \(score: ([\d.]+)\)$/gm)].map((m) => [m[1], m[2]]);
  assert.deepEqual(hits[0], [`${ORIGIN}/pricing/`, "1.000"]);
  assert.ok(!body.includes("other.test"), "another origin's section is never a result");
  assert.match(body, /# Pricing\n\nPlans and prices/);
  const none = await (await agentFiles(searchCtx("zebra"))).text();
  assert.match(none, /No page on this site matches/);
});

test("site-kit#715: no query gets a how-to, a POST is refused, and no page list is a 404", async () => {
  for (const q of [null, "", "  !! "]) {
    const res = await agentFiles(searchCtx(q));
    assert.equal(res.status, 200);
    assert.match(await res.text(), /Ask with \?q= and your words/);
  }
  const post = await agentFiles(searchCtx("pricing", { method: "POST", body: "x" }));
  assert.equal(post.status, 405);
  assert.equal(post.headers.get("Allow"), "GET, HEAD");
  FILES.delete("/llms-full.txt");
  try { assert.equal((await agentFiles(searchCtx("pricing"))).status, 404); } finally { FILES.set("/llms-full.txt", LLMS_FULL); }
  // An llms-full.txt from a site's own builder, with no "<!-- address -->" sections, can't name a page: 404, not "no match".
  FILES.set("/llms-full.txt", "# Example\n\n---\n\n# Pricing\n\n> Plans and prices.\n");
  try { assert.equal((await agentFiles(searchCtx("pricing"))).status, 404); } finally { FILES.set("/llms-full.txt", LLMS_FULL); }
});

test("site-kit#715: the members gate drops a gated page from search, with the same gate the twins use", async () => {
  const gate = { members: { gated: (p) => p.startsWith("/members/") } };
  const open = await (await agentFiles(searchCtx("pricing", {}, gate), { members: true })).text();
  assert.ok(!open.includes("/members/guide/") && !open.includes("pricing secrets"), "a gated page is never a result");
  const ungated = await (await agentFiles(searchCtx("pricing"))).text();
  assert.ok(ungated.includes("/members/guide/"), "without a gate the page is public");
  const off = await agentFiles(searchCtx("pricing", {}, {}), { members: true });
  assert.equal(off.status, 503, "a missing gate matcher turns search off, as it does the twins");
});

test("site-kit#715: a twin asked for as Markdown advertises the search in its front-matter", async () => {
  const fm = agentFrontMatter(ORIGIN);
  assert.ok(fm.startsWith("---\nagent:\n") && fm.endsWith("---\n\n"));
  assert.match(fm, new RegExp(`endpoint: "${ORIGIN}/\\.well-known/search\\?q=\\{query\\}"`));
  assert.match(fm, /method: "GET"/);
  assert.ok(fm.includes(SEARCH_DOC));
  assert.equal(rank([{ path: "/a/", title: "A", text: "x" }], ["zzz"]).length, 0);
});

// An agent that asks for markdown and lands on a missing page gets a short markdown 404 that points it at llms.txt.
const missing = (pathname, method, accept) => ctx(pathname, { method, headers: { Accept: accept } });
const site404 = () => new Response("<!doctype html><h1>Not found</h1>", { status: 404, headers: { "Content-Type": "text/html; charset=utf-8" } });

test("a 404 asked for as markdown is a markdown 404 naming llms.txt and the sitemap", async () => {
  const res = await discoveryHeaders(missing("/no-such-page/", "GET", "text/markdown"), site404());
  assert.equal(res.status, 404);
  assert.equal(res.headers.get("Content-Type"), "text/markdown; charset=utf-8");
  assert.equal(res.headers.get("Vary"), "Accept");
  assert.equal(res.headers.get("X-Robots-Tag"), "noindex");
  const body = await res.text();
  assert.ok(body.length >= 20);
  assert.match(body, /^# Page not found\n/);
  assert.ok(body.includes("`/no-such-page/`"), body);
  assert.ok(body.includes(`${ORIGIN}/llms.txt`), body);
  assert.ok(body.includes(`${ORIGIN}/sitemap.xml`), body);
  // Through onRequest too, with Vary: Accept once.
  const via = await onRequest(ctx("/no-such-page/", { headers: { Accept: "text/markdown" } }, async () => site404()));
  assert.equal(via.status, 404);
  assert.equal(via.headers.get("Content-Type"), "text/markdown; charset=utf-8");
  assert.equal(via.headers.get("Vary"), "Accept");
});

test("the markdown 404 never echoes a path that could carry markdown or a new line", async () => {
  for (const p of ["/a](https://evil.test)/", "/x`y/", "/a*b*/", "/" + "a".repeat(300)]) {
    const res = await discoveryHeaders(missing(p, "GET", "text/markdown"), site404());
    const body = await res.text();
    assert.equal(res.status, 404, p);
    assert.ok(!body.includes("evil.test"), body);
    assert.ok(!body.includes("`/x`y/`") && !body.includes("*b*") && !body.includes("a".repeat(300)), body);
    assert.equal(body.split("\n").filter((l) => l.startsWith("#")).length, 1, body);
  }
});

test("a HEAD for a missing page asked for as markdown has the markdown 404's headers and no body", async () => {
  const res = await discoveryHeaders(missing("/gone/", "HEAD", "text/markdown"), new Response(null, { status: 404 }));
  assert.equal(res.status, 404);
  assert.equal(res.headers.get("Content-Type"), "text/markdown; charset=utf-8");
  assert.equal(await res.text(), "");
});

test("a 404 asked for as HTML keeps the site's own 404 page, and a 500 asked for as markdown is passed through", async () => {
  const page = site404();
  const html = await discoveryHeaders(missing("/gone/", "GET", "text/html,*/*;q=0.8"), page);
  assert.equal(html, page);
  const none = site404();
  assert.equal(await discoveryHeaders(ctx("/gone/"), none), none);   // no Accept at all
  const post = site404();
  assert.equal(await discoveryHeaders(missing("/gone/", "POST", "text/markdown"), post), post);
  const boom = new Response("oops", { status: 500 });
  const err = await discoveryHeaders(missing("/gone/", "GET", "text/markdown"), boom);
  assert.equal(err, boom);
  assert.equal(err.status, 500);
});
