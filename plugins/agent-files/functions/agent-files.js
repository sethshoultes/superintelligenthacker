// agent-files (site-kit plugin; site-kit#114): what an agent reads on a Cloudflare Pages site, per herdos
// docs/standards/public-site.md rules 6 and 7.
//
//   Accept: text/markdown   a page's markdown twin (<page>/index.md, built by scripts/twins.mjs), Vary: Accept
//   /a2a                    the agent card's url: a plain JSON-RPC refusal until the site has chat
//   /mcp                    a read-only MCP (streamable HTTP, JSON answers, no auth): list_pages from the sitemap,
//                           get_page for one twin. Public pages only, fetched from the site's own assets.
//   POST /api/page          {"path": "/about/"} gets that page's twin as text/markdown (site-kit#561): get_page for a WebMCP
//                           tool, which posts plain JSON. The same gate as /mcp's get_page (getPage), the same body cap.
//   /.well-known/search     GET ?q=words (site-kit#715, Cloudflare's "Search for Agents"): the site's own pages that match, as
//                           Markdown, best first, read from its /llms-full.txt (the twins joined), so there is no second index.
//                           The members gate drops a gated page, as it does for the twins. No query is kept or logged.
//                           Every twin served on Accept: text/markdown opens with the agent: front-matter that advertises it.
//   a missing page          asked for as markdown, a short markdown 404 naming /llms.txt and /sitemap.xml (discoveryHeaders)
//
//   /.well-known/api-catalog  served as application/linkset+json with its Link (RFC 9727), and the home page carries the
//                           discovery Link header when the site has that catalog (site-kit#317: the kit is the host)
//   /.well-known/ard.json, /.well-known/ai-catalog.json  one catalog at ARD's name and its predecessor's, each served as
//                           application/json with Access-Control-Allow-Origin: * (herdos#3873), and the MCP server card
//                           /.well-known/mcp/server-card.json the same way, as the card spec asks (site-kit#743)
//
// A site with no _middleware.js of its own re-exports onRequest. One that has one calls agentFiles(context) first and
// returns its answer when it gives one, then passes its own response through discoveryHeaders() and vary(). The site
// writes its own .well-known files through site-templates' discovery.py, because its why lives there (rule 8).

export const VERSION = "0.1.1";
export const MCP_PROTOCOL = "2025-06-18";
const MAX_PAGES = 2000;
const MAX_BODY = 64 * 1024;
const MAX_PATH = 512;   // /api/page's one field: a page path, never long
const JSON_TYPE = "application/json; charset=utf-8";
export const CATALOG_TYPE = 'application/linkset+json; profile="https://www.rfc-editor.org/info/rfc9727"';
// The same value discovery.py's link_header() gives a site with an MCP server and an agent card (every template site).
export const HOME_LINK = '</.well-known/api-catalog>; rel="api-catalog", </.well-known/agent-card.json>; rel="describedby"; ' +
  'type="application/json", </llms.txt>; rel="describedby"; type="text/markdown", </.well-known/ard.json>; rel="ard"; ' +
  'type="application/json", </.well-known/ai-catalog.json>; rel="ai-catalog"; type="application/json"';
// the AI Catalog at its two names, and the MCP server card a browser resolves from it (site-kit#743)
const CATALOG_PATHS = ["/.well-known/ard.json", "/.well-known/ai-catalog.json", "/.well-known/mcp/server-card.json"];
export const SEARCH_PATH = "/.well-known/search";
export const SEARCH_DOC = "https://developers.cloudflare.com/ai-search/how-to/search-for-agents/";
const SEARCH_SOURCE = "/llms-full.txt";
const MAX_QUERY = 200, MAX_WORDS = 12, MAX_HITS = 10, EXCERPT = 280;
const MD_TYPE = "text/markdown; charset=utf-8";
const SEARCH_WORDS = "Use this search API to find relevant content across this site with keywords or natural-language queries, " +
  "instead of crawling individual pages. Results are returned in Markdown.";

/** The YAML front-matter that tells an agent where this site's search is (Cloudflare's agent: block). */
export function agentFrontMatter(origin) {
  return `---\nagent:\n  instructions: "${SEARCH_WORDS}"\n  endpoint: "${origin}${SEARCH_PATH}?q={query}"\n  method: "GET"\n` +
    `  documentation: "${SEARCH_DOC}"\n---\n\n`;
}

/** The site's pages from its llms-full.txt: [{url, path, title, text}], one per "<!-- url -->" section on this origin. */
export function searchPages(full, origin) {
  const out = [];
  const marks = [...full.matchAll(/^<!-- (https:\/\/[^\s>]+) -->$/gm)];
  marks.forEach((m, i) => {
    const url = m[1];
    if (!(url === origin || url.startsWith(origin + "/"))) return;
    const body = full.slice(m.index + m[0].length, i + 1 < marks.length ? marks[i + 1].index : full.length).replace(/\n---\s*$/, "").trim();
    const title = (body.match(/^# (.+)$/m)?.[1] ?? url).trim();
    out.push({ url, path: new URL(url).pathname, title, text: body });
  });
  return out;
}

/** A query's words: letters and digits, lower case, each once, at most MAX_WORDS. */
export const queryWords = (q) => [...new Set((q.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []))].slice(0, MAX_WORDS);

/** The pages that match, best first: a word in the title counts 3, in the text 1 for each time (at most 5), scaled so the
 *  best is 1. A page matching no word is left out. */
export function rank(pages, words) {
  const scored = pages.map((p) => {
    const title = p.title.toLowerCase(), text = p.text.toLowerCase();
    let s = 0;
    for (const w of words) {
      if (title.includes(w)) s += 3;
      let n = 0, at = text.indexOf(w);
      while (at !== -1 && n < 5) { n += 1; at = text.indexOf(w, at + w.length); }
      s += n;
    }
    return { ...p, raw: s };
  }).filter((p) => p.raw > 0).sort((a, b) => b.raw - a.raw || a.path.localeCompare(b.path)).slice(0, MAX_HITS);
  const top = scored[0]?.raw || 1;
  return scored.map((p) => ({ ...p, score: p.raw / top }));
}

// A few lines of the page around the first word it matches, on one line.
function excerpt(text, words) {
  // without the twin's heading, its address line and its --- rules: the result's own heading carries the address
  const flat = text.replace(/^# .+$/m, "").replace(/^https:\/\/\S+$/gm, "").replace(/^-{3,}$/gm, "").replace(/\s+/g, " ").trim();
  const low = flat.toLowerCase();
  const at = Math.min(...words.map((w) => low.indexOf(w)).filter((i) => i >= 0), flat.length);
  const from = Math.max(0, at - 60);
  return (from ? "..." : "") + flat.slice(from, from + EXCERPT).trim() + (from + EXCERPT < flat.length ? "..." : "");
}

async function search(context, url) {
  const { request } = context;
  if (request.method !== "GET" && request.method !== "HEAD") return plain("GET /.well-known/search?q=your words", 405, { Allow: "GET, HEAD" });
  const words = queryWords((url.searchParams.get("q") ?? "").slice(0, MAX_QUERY));
  const md = (body) => new Response(request.method === "HEAD" ? null : body, { headers: {
    "Content-Type": MD_TYPE, "X-Robots-Tag": "noindex", "Cache-Control": "no-store" } });
  if (!words.length)
    return md(`# Search ${url.host}\n\nAsk with ?q= and your words, for example ${url.origin}${SEARCH_PATH}?q=pricing. ` +
      "The answer lists this site's own pages that match, best first, in Markdown.\n");
  const res = await context.env.ASSETS.fetch(new URL(SEARCH_SOURCE, url.origin));
  const full = res.status === 200 ? await res.text() : "";
  const all = full.startsWith("# ") ? searchPages(full, url.origin) : [];
  // A site whose llms-full.txt isn't the kit's joined twins (no "<!-- address -->" sections) can't name a result's page.
  if (!all.length) return plain("this site has no page list to search yet", 404);
  const pages = all.filter((p) => !gated(context, p.path));
  const hits = rank(pages, words);
  const head = `# Search results for: "${words.join(" ")}"\n\n`;
  if (!hits.length) return md(head + "No page on this site matches those words. Every page is listed at " + url.origin + "/llms.txt.\n");
  return md(head + hits.map((h) => `## ${h.url} (score: ${h.score.toFixed(3)})\n\n# ${h.title}\n\n${excerpt(h.text, words)}\n`)
    .join("\n---\n\n"));
}

// q of the first range in Accept that matches `type` (exact, type/*, or */*), the most specific winning; 0 if none.
function quality(accept, type) {
  let best = -1, q = 0;
  for (const part of accept.split(",")) {
    const [range, ...params] = part.trim().toLowerCase().split(";");
    const spec = range === type ? 3 : range === type.split("/")[0] + "/*" ? 2 : range === "*/*" ? 1 : 0;
    if (!spec || spec < best) continue;
    const qp = params.map((p) => p.trim()).find((p) => p.startsWith("q="));
    const v = qp ? Number(qp.slice(2)) : 1;
    if (spec > best || v > q) { best = spec; q = Number.isFinite(v) ? v : 0; }
  }
  return q;
}

/** True when the request asks for markdown at least as much as for HTML. */
export function wantsMarkdown(accept) {
  if (!accept) return false;
  const md = quality(accept, "text/markdown");
  return md > 0 && md >= quality(accept, "text/html") && /text\/markdown/i.test(accept);
}

/** The twin's path for a page path, or null for a path that is not a page (an asset, a .well-known file). */
export function twinPath(pathname) {
  // Only a plain path: no query, fragment, backslash, percent-escape or control character can steer it elsewhere.
  if (typeof pathname !== "string" || !pathname.startsWith("/") || /[?#\\%\x00-\x20\x7f]/.test(pathname)) return null;
  if (pathname.includes("..") || pathname.includes("//") || pathname.startsWith("/.well-known/")) return null;
  if (pathname.endsWith("/")) return pathname + "index.md";
  if (/\.[a-z0-9]+$/i.test(pathname.split("/").pop())) return null;
  return pathname + "/index.md";
}

/** True when the site's members gate (site-kit#298) gates this path. The gate runs first and leaves its matcher on
 * context.data, so the twins, /mcp and the sitemap list refuse exactly what it guards, even when the twin file exists. */
const gated = (context, pathname) => !!context.data?.members?.gated(pathname);

async function twin(context, pathname) {
  const p = twinPath(pathname);
  if (!p || gated(context, pathname) || gated(context, p)) return null;
  const origin = new URL(context.request.url).origin;
  const url = new URL(p, origin);
  if (url.origin !== origin || url.pathname !== p || url.search || url.hash) return null;   // the URL must be exactly the twin
  const res = await context.env.ASSETS.fetch(url);
  if (res.status !== 200) return null;
  // Pages serves a missing file as the 404 page or the SPA index with a 200, so the body must look like a twin.
  const text = await res.text();
  return text.startsWith("# ") ? text : null;
}

/** `res` with Accept added to Vary, so a cache keeps the HTML and the markdown apart. */
export function vary(res) {
  const out = new Response(res.body, res);
  const v = out.headers.get("Vary");
  if (!v || !/(^|,)\s*accept\s*(,|$)/i.test(v)) out.headers.set("Vary", v ? `${v}, Accept` : "Accept");
  return out;
}

const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": JSON_TYPE } });
const rpcError = (id, code, message) => json({ jsonrpc: "2.0", id: id ?? null, error: { code, message } });

// The body as text, or null once it passes MAX_BODY bytes: refused on Content-Length first, then read with a running
// count and cancelled at the cap, so a large body is never held whole.
async function readCapped(request) {
  if (Number(request.headers.get("Content-Length") || 0) > MAX_BODY) return null;
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BODY) { await reader.cancel(); return null; }
    chunks.push(value);
  }
  const all = new Uint8Array(size);
  let at = 0;
  for (const c of chunks) { all.set(c, at); at += c.byteLength; }
  return new TextDecoder().decode(all);
}

async function readRpc(request) {
  const text = await readCapped(request);
  if (text === null) return { error: [-32600, "the request is too large"] };
  try {
    const msg = JSON.parse(text);
    if (!msg || typeof msg !== "object" || Array.isArray(msg) || msg.jsonrpc !== "2.0" || typeof msg.method !== "string")
      return { error: [-32600, "send one JSON-RPC 2.0 request"] };
    return { msg };
  } catch {
    return { error: [-32700, "the body is not JSON"] };
  }
}

/** The /a2a refusal, exported for a site that keeps its own /mcp and twins and calls it on /a2a itself (site-kit#360). */
export function a2aRefusal(request, origin) {
  const words = `This site has no assistant yet. Its pages are at ${origin}/llms.txt, and its read-only MCP is at ${origin}/mcp.`;
  if (request.method !== "POST")
    return new Response(words + "\n", { status: 200, headers: { "Content-Type": "text/plain; charset=utf-8" } });
  return readRpc(request).then(({ msg, error }) =>
    error ? rpcError(null, ...error) : rpcError(msg.id, -32004, words));   // -32004: A2A's UnsupportedOperationError
}

/** Same-origin page paths from /sitemap.xml or /sitemap-index.xml (one level of child sitemaps), sorted; none the members gate gates. */
export async function sitemapPaths(context, origin) {
  const fetchText = async (path) => {
    const r = await context.env.ASSETS.fetch(new URL(path, origin));
    const body = r.status === 200 ? await r.text() : "";
    return /<(urlset|sitemapindex)\b/i.test(body) ? body : "";   // not the 404 page served in its place
  };
  const locs = (xml) => [...xml.matchAll(/<loc>\s*([^<\s]+)\s*<\/loc>/g)].map((m) => m[1].replace(/&amp;/g, "&"));
  // The site's own address, with or without www. (#114: both sites serve www. without a redirect, and their sitemaps name
  // the bare domain, so www.'s list was empty). Any other host is never listed.
  const bare = (h) => h.replace(/^www\./, "");
  const site = new URL(origin);
  const local = (u) => {
    try {
      const x = new URL(u);
      return x.protocol === site.protocol && x.port === site.port && bare(x.hostname) === bare(site.hostname) ? x.pathname : null;
    } catch { return null; }
  };
  let xml = await fetchText("/sitemap.xml");
  if (!xml) xml = await fetchText("/sitemap-index.xml");
  const pages = new Set();
  const children = /<sitemapindex/i.test(xml) ? locs(xml).map(local).filter(Boolean).slice(0, 50) : [];
  for (const body of children.length ? await Promise.all(children.map(fetchText)) : [xml])
    for (const p of locs(body).map(local)) if (p && !gated(context, p) && pages.size < MAX_PAGES) pages.add(p);
  return [...pages].sort();
}

/** site-kit#561: the one gate for a page's markdown, called by /mcp's get_page and by POST /api/page alike, never copied.
 *  {text} with the twin, or {error, missing} with the words to answer. The path is echoed as given, never made a link. */
export async function getPage(context, path) {
  if (typeof path !== "string" || !path.startsWith("/")) return { error: "path must start with /", missing: false };
  const body = await twin(context, path);
  // site-kit#197: a page built with --skip-no-main has no twin, so a miss is "no markdown version", not "no page".
  return body ? { text: body } : { error: `no markdown version of ${path}. The page may still exist as HTML; list_pages names the site's pages.`, missing: true };
}

export const TOOLS = [
  { name: "list_pages", description: "List the site's public pages (from its sitemap), one path per line.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    annotations: { readOnlyHint: true } },
  { name: "get_page", description: "Get one public page as markdown, by its path (for example /about/).",
    inputSchema: { type: "object", properties: { path: { type: "string", description: "The page's path, starting with /" } },
      required: ["path"], additionalProperties: false },
    annotations: { readOnlyHint: true } },
];

async function mcp(context, origin) {
  const { request } = context;
  if (request.method !== "POST")
    return new Response("This is a read-only MCP endpoint: POST JSON-RPC 2.0.\n",
      { status: 405, headers: { Allow: "POST", "Content-Type": "text/plain; charset=utf-8" } });
  const { msg, error } = await readRpc(request);
  if (error) return rpcError(null, ...error);
  if (msg.id === undefined) return new Response(null, { status: 202 });   // a notification, e.g. notifications/initialized
  const ok = (result) => json({ jsonrpc: "2.0", id: msg.id, result });
  const text = (t, isError = false) => ok({ content: [{ type: "text", text: t }], isError });
  switch (msg.method) {
    case "initialize":
      return ok({ protocolVersion: MCP_PROTOCOL, capabilities: { tools: {} },
        serverInfo: { name: new URL(origin).hostname, version: VERSION } });
    case "ping":
      return ok({});
    case "tools/list":
      return ok({ tools: TOOLS });
    case "tools/call": {
      const { name, arguments: args = {} } = msg.params || {};
      if (name === "list_pages") return text((await sitemapPaths(context, origin)).join("\n"));
      if (name === "get_page") {
        const page = await getPage(context, args.path);
        return page.text !== undefined ? text(page.text) : text(page.error, true);
      }
      return rpcError(msg.id, -32602, `unknown tool ${JSON.stringify(name)}`);
    }
    default:
      return rpcError(msg.id, -32601, `unknown method ${JSON.stringify(msg.method)}`);
  }
}

const plain = (words, status, headers = {}) => new Response(words + "\n", { status, headers: {
  "Content-Type": "text/plain; charset=utf-8", "X-Robots-Tag": "noindex", ...headers } });

// site-kit#561: POST {"path"} for a WebMCP tool. The same body cap as /mcp (readCapped), one short string field and nothing
// else, no CORS, no cookie, no sign-in taken or passed on: it serves only what the twin and /mcp already serve.
async function apiPage(context) {
  const { request } = context;
  if (request.method !== "POST") return plain('POST {"path": "/a-page/"} as JSON for that page as markdown.', 405, { Allow: "POST" });
  const raw = await readCapped(request);
  if (raw === null) return plain("the request is too large", 413);
  let msg;
  try { msg = JSON.parse(raw); } catch { return plain("the body is not JSON", 400); }
  if (!msg || typeof msg !== "object" || Array.isArray(msg) || Object.keys(msg).join(",") !== "path" || typeof msg.path !== "string"
    || msg.path.length > MAX_PATH)
    return plain('send one JSON object, {"path": "/a-page/"}, and nothing else', 400);
  const page = await getPage(context, msg.path);
  if (page.text === undefined) return plain(page.error, page.missing ? 404 : 400);
  return new Response(page.text, { headers: { "Content-Type": "text/markdown; charset=utf-8", "X-Robots-Tag": "noindex" } });
}

/** The plugin's answer for this request, or null to let the site serve it. `opts.members`: the site has a members gate (the
 *  generated middleware says so), so when the gate's matcher is missing from context.data, /mcp and every markdown read
 *  answer 503 rather than count every path as ungated (site-kit#418: fail closed). */
export async function agentFiles(context, opts = {}) {
  const { request } = context;
  const url = new URL(request.url);
  const origin = url.origin;
  if (url.pathname === "/a2a") return a2aRefusal(request, origin);
  const md = (request.method === "GET" || request.method === "HEAD") && wantsMarkdown(request.headers.get("Accept") || "");
  if (opts.members && typeof context.data?.members?.gated !== "function" && (url.pathname === "/mcp" || url.pathname === "/api/page" || url.pathname === SEARCH_PATH || md))
    return new Response("The members gate isn't running, so agent reads are off until it is.\n", { status: 503, headers: {
      "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", Vary: "Accept" } });
  if (url.pathname === "/mcp") return mcp(context, origin);
  if (url.pathname === "/api/page") return apiPage(context);
  if (url.pathname === SEARCH_PATH) return search(context, url);
  if (md) {
    const body = await twin(context, url.pathname);
    if (body !== null)
      return new Response(request.method === "HEAD" ? null : agentFrontMatter(origin) + body, { headers: {
        "Content-Type": "text/markdown; charset=utf-8", Vary: "Accept", "X-Robots-Tag": "noindex" } });
  }
  return null;
}

// A path safe to show inside a code span: letters, digits and the URL's own path marks, never a backtick, bracket, star or
// new line, so it can't make a link or a heading. Anything else is left out.
const SHOWN_PATH = /^\/[A-Za-z0-9\/._~%-]{0,199}$/;

/** A missing page asked for as markdown (GET or HEAD): a short markdown 404 that names the site's page list and sitemap, so an
 *  agent knows where to look. null for anything else, so the site's own 404 page is served as before. */
export function notFound(request, url) {
  if (request.method !== "GET" && request.method !== "HEAD") return null;
  if (!wantsMarkdown(request.headers.get("Accept") || "")) return null;
  const where = SHOWN_PATH.test(url.pathname) ? `\`${url.pathname}\`` : "that address";
  const body = `# Page not found\n\nThere is no page at ${where} on this site. Its pages are listed at ${url.origin}/llms.txt, ` +
    `and its sitemap is at ${url.origin}/sitemap.xml.\n`;
  return new Response(request.method === "HEAD" ? null : body, { status: 404, headers: {
    "Content-Type": MD_TYPE, Vary: "Accept", "X-Robots-Tag": "noindex" } });
}

/** `res` with the discovery headers: the api-catalog's own type and Link, the AI Catalog's type and CORS, and the home
 *  page's Link, only when the site publishes its catalog (a site lists only what it has). The MCP server card gets the
 *  catalog's type and CORS too (site-kit#743). */
export async function discoveryHeaders(context, res) {
  const url = new URL(context.request.url);
  if (res.status === 404) return notFound(context.request, url) ?? res;
  if (!res.ok) return res;
  if (url.pathname === "/.well-known/api-catalog") {
    const out = new Response(res.body, res);
    out.headers.set("Content-Type", CATALOG_TYPE);
    out.headers.set("Link", '</.well-known/api-catalog>; rel="api-catalog"');
    return out;
  }
  if (CATALOG_PATHS.includes(url.pathname)) {
    const out = new Response(res.body, res);
    out.headers.set("Content-Type", JSON_TYPE);
    out.headers.set("Access-Control-Allow-Origin", "*");
    return out;
  }
  if (url.pathname === "/" && /^text\/html/i.test(res.headers.get("Content-Type") || "")) {
    // Pages answers a missing file with its HTML 404 page, sometimes as a 200: only a non-HTML 200 is the catalog.
    const cat = await context.env.ASSETS.fetch(url.origin + "/.well-known/api-catalog", { method: "HEAD" });
    if (!cat.ok || /^text\/html/i.test(cat.headers.get("Content-Type") || "")) return res;
    const out = new Response(res.body, res);
    out.headers.append("Link", HOME_LINK);
    return out;
  }
  return res;
}

/** functions/_middleware.js for a site with none of its own: `export { onRequest } from "<this file>"`. */
export async function onRequest(context) {
  return (await agentFiles(context)) ?? vary(await discoveryHeaders(context, await context.next()));
}
