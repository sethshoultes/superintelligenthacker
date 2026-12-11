// webmcp (site-kit#330): the build step. After the site's build, it reads the webmcp block of the site's agent config (the
// file discovery.py reads; a Jekyll site's _data/agents.json), writes the page script with the tools inlined to
// <built-dir>/assets/plugins/webmcp/webmcp.js, and adds one script tag before </body> on each page the block names.
//
//   node plugins/webmcp/scripts/webmcp.mjs <built-dir> --config <agents.json> [--offline]
//
//   {"origin": "https://example.com", ...,
//    "webmcp": {"pages": ["/", "/tools/llms-txt/"], "originTrial": "<the site's WebMCP origin-trial token>",
//               "tools": [{"name": "llms_txt", "description": "...", "endpoint": "/api/llms-txt",
//                          "annotations": {"readOnlyHint": true},
//                          "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}]}}
//
// Every tool carries annotations (site-kit#710): readOnlyHint true for a tool that only reads, consequentialHint true for one
// that writes or sends, never both. A tool with neither is refused, so a writing tool can't ship without consequentialHint.
// originTrial is the site's token from Chrome's origin-trials console; it goes in a meta tag in <head> on each listed page.
// No token is a warning, not a refusal: the tools still register where the browser has WebMCP on by flag.
//
// No block, or one with no tools, writes nothing. Anything wrong writes nothing either: one line per problem and exit 1. An
// endpoint is a path on the site's origin or an https address; each is asked with a GET (unless --offline), and only no
// answer, a 404/410 or a server error counts as dead, as in discovery.py: a POST endpoint answering GET with 405 is there.
// Plain Node, no dependencies.
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

export const SRC = "/assets/plugins/webmcp/webmcp.js";
export const TAG = `<script type="module" src="${SRC}"></script>`;
const PAGE_SCRIPT = fileURLToPath(new URL("../page/webmcp.js", import.meta.url));
const SLOT = "const TOOLS = [];";
const NAME = /^[A-Za-z0-9_.-]{1,128}$/;   // an MCP tool name
const PAGE = /^\/(?:(?!\.\.?\/)[A-Za-z0-9._~-]+\/)*$/;   // "/" or "/a/b/" (no . or .. segment): a page served as <dir>/a/b/index.html
const BLOCK_KEYS = new Set(["pages", "tools", "originTrial"]);
const TOOL_KEYS = new Set(["name", "description", "inputSchema", "endpoint", "annotations"]);
const HINTS = new Set(["readOnlyHint", "consequentialHint", "untrustedContentHint"]);   // Chrome's WebMCP tool annotations
const TOKEN = /^[A-Za-z0-9+/]{16,4096}={0,2}$/;   // an origin-trial token is base64
export const trialMeta = (token) => `<meta http-equiv="origin-trial" content="${token}">`;

const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const isText = (v) => typeof v === "string" && v.trim() !== "";

// The address a tool's endpoint is fetched at: a path on the origin, or an https address as given; null when it is neither.
export function endpointUrl(endpoint, origin) {
  if (!isText(endpoint)) return null;
  if (endpoint.startsWith("/") && !endpoint.startsWith("//")) return isText(origin) ? origin.replace(/\/+$/, "") + endpoint : null;   // "https://x.com/" + "/api" is not //api (maint-review on #331)
  try { return new URL(endpoint).protocol === "https:" ? endpoint : null; } catch { return null; }
}

// Every problem with a webmcp block; an empty list is a block the build can write. `origin` is the config's own origin.
export function problems(block, origin) {
  if (!isObject(block)) return ["webmcp is an object"];
  const out = [...Object.keys(block)].filter((k) => !BLOCK_KEYS.has(k)).sort().map((k) => `webmcp: unknown key "${k}"`);
  if ("originTrial" in block && !(typeof block.originTrial === "string" && TOKEN.test(block.originTrial))) out.push("webmcp.originTrial is the site's origin-trial token, as Chrome's console gives it");
  if (!Array.isArray(block.tools)) return [...out, "webmcp.tools is a list"];
  if (!Array.isArray(block.pages) || block.pages.length === 0) out.push("webmcp.pages lists the pages that get the script, like \"/\"");
  else for (const p of block.pages) if (typeof p !== "string" || !PAGE.test(p)) out.push(`webmcp.pages: ${JSON.stringify(p)} is not a page path like "/" or "/tools/x/"`);
  const seen = new Set();
  block.tools.forEach((t, i) => {
    const at = `webmcp.tools[${i}]${isObject(t) && isText(t.name) ? ` (${t.name})` : ""}`;
    if (!isObject(t)) return out.push(`${at} is an object`);
    for (const k of Object.keys(t).filter((k) => !TOOL_KEYS.has(k)).sort()) out.push(`${at}: unknown key "${k}"`);
    if (!isText(t.name)) out.push(`${at} has no name`);
    else if (!NAME.test(t.name)) out.push(`${at}: the name is 1 to 128 letters, digits, _ . or -`);
    else if (seen.has(t.name)) out.push(`${at}: the name is used twice`);
    else seen.add(t.name);
    if (!isText(t.description)) out.push(`${at} has no description`);
    if (!("inputSchema" in t)) out.push(`${at} has no inputSchema`);
    else if (!isObject(t.inputSchema) || t.inputSchema.type !== "object") out.push(`${at}: the inputSchema is a JSON Schema object with "type": "object"`);
    out.push(...hintProblems(t.annotations, at));
    if (!isText(t.endpoint)) out.push(`${at} has no endpoint`);
    else if (!endpointUrl(t.endpoint, origin)) out.push(`${at}: the endpoint is a path on the site's origin (with "origin" set) or an https address`);
  });
  return out;
}

// A tool's annotations: an object of boolean hints Chrome knows, with readOnlyHint or consequentialHint true, not both.
function hintProblems(a, at) {
  if (a === undefined) return [`${at} has no annotations: readOnlyHint true if it only reads, consequentialHint true if it writes or sends`];
  if (!isObject(a)) return [`${at}: annotations is an object`];
  const out = Object.keys(a).filter((k) => !HINTS.has(k)).sort().map((k) => `${at}: unknown annotation "${k}"`);
  for (const k of Object.keys(a).filter((k) => HINTS.has(k)).sort()) if (typeof a[k] !== "boolean") out.push(`${at}: annotations.${k} is true or false`);
  if (a.readOnlyHint === true && a.consequentialHint === true) out.push(`${at}: readOnlyHint and consequentialHint can't both be true`);
  else if (a.readOnlyHint !== true && a.consequentialHint !== true) out.push(`${at} writes (readOnlyHint isn't true) without consequentialHint: true`);
  return out;
}

// Why an endpoint can't be listed, or "" when it answers.
export async function dead(url, fetcher = fetch) {
  try {
    const res = await fetcher(url, { method: "GET", headers: { "User-Agent": "site-kit webmcp" }, redirect: "manual", signal: AbortSignal.timeout(10000) });
    return res.status >= 500 || res.status === 404 || res.status === 410 ? `${url} answers ${res.status}` : "";
  } catch (err) {
    return `${url} does not answer (${err?.message ?? err})`;
  }
}

// The inline step on its own (site-kit#683): page/webmcp.js's text and the tools in, the script with the tools inlined
// out, keeping only what registerTool and the fetch need. Pure: it reads and writes nothing, so a site with no built HTML
// (a Next app, garagedoorscience#1014) serves the same script from its own route. Check the block with problems() first.
export function inlineTools(source, tools) {
  if (source.split(SLOT).length !== 2) throw new Error(`page/webmcp.js must hold "${SLOT}" exactly once`);
  const list = tools.map(({ name, description, inputSchema, annotations, endpoint }) => ({ name, description, inputSchema, annotations, endpoint }));
  // < escaped, so tool text holding </script> or <!-- can't end a <script> block this is ever inlined into, and U+2028 and
  // U+2029, which older parsers read as line ends inside a string (site-kit#687). The JSON reads back as the same text.
  const json = JSON.stringify(list, null, 2).replace(/</g, "\\u003c").replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029");
  // A function replacer: a string one would read $&, $' and $` in tool text as replacement patterns (mi-dev-2 on #331).
  return source.replace(SLOT, () => `const TOOLS = ${json};`);
}

// The page script with the tools inlined, from this plugin's own page/webmcp.js.
export function pageScript(tools) {
  return inlineTools(readFileSync(PAGE_SCRIPT, "utf8"), tools);
}

const pageFile = (dir, page) => path.join(dir, ...page.split("/").filter(Boolean), "index.html");

// {errors, warnings, files}: the files to write ({path: text}), or the reasons nothing may be written. Writes nothing itself.
export async function plan(dir, cfg, { offline = false, fetcher = fetch } = {}) {
  const block = isObject(cfg) ? cfg.webmcp : undefined;
  if (block === undefined || (isObject(block) && Array.isArray(block.tools) && block.tools.length === 0)) return { errors: [], warnings: [], files: {} };
  const errors = problems(block, cfg.origin);
  if (errors.length) return { errors, warnings: [], files: {} };
  const token = block.originTrial;
  const warnings = token ? [] : ["no originTrial token: only a Chrome with WebMCP on by flag lists these tools (site-kit#710)"];
  if (!offline) for (const t of block.tools) { const why = await dead(endpointUrl(t.endpoint, cfg.origin), fetcher); if (why) errors.push(`${t.name}: ${why}`); }
  const files = { [path.join(dir, ...SRC.split("/").filter(Boolean))]: pageScript(block.tools) };
  for (const page of new Set(block.pages)) {
    const f = pageFile(dir, page);
    if (!existsSync(f) || !statSync(f).isFile()) { errors.push(`${page}: no built page at ${path.relative(dir, f)}`); continue; }
    const html = readFileSync(f, "utf8");
    if (html.includes(SRC)) { errors.push(`${page} already has the webmcp script`); continue; }
    const ends = html.match(/<\/body>/gi) ?? [];
    if (ends.length !== 1) { errors.push(`${page} has ${ends.length} </body> tags; the script goes before the one`); continue; }
    let out = html;
    if (token) {
      const heads = html.match(/<\/head>/gi) ?? [];
      if (heads.length !== 1) { errors.push(`${page} has ${heads.length} </head> tags; the origin-trial meta goes before the one`); continue; }
      const h = out.search(/<\/head>/i);
      out = out.slice(0, h) + trialMeta(token) + "\n" + out.slice(h);
    }
    const at = out.search(/<\/body>/i);
    files[f] = out.slice(0, at) + TAG + "\n" + out.slice(at);
  }
  return errors.length ? { errors, warnings, files: {} } : { errors, warnings, files };
}

export async function main(argv, { fetcher = fetch, log = console.log, warn = console.error } = {}) {
  const at = argv.indexOf("--config");
  const config = at >= 0 ? argv[at + 1] : undefined;
  const dir = argv.find((a, i) => !a.startsWith("--") && i !== at + 1);
  if (at < 0 || !config || !dir) { warn("usage: webmcp.mjs <built-dir> --config <agents.json> [--offline]"); return 2; }
  const offline = argv.includes("--offline");
  let cfg;
  try { cfg = JSON.parse(readFileSync(config, "utf8")); } catch (err) { warn(`webmcp: ${config} cannot be read: ${err.message}`); return 1; }
  const { errors, warnings, files } = await plan(dir, cfg, { offline, fetcher });
  for (const e of errors) warn(`webmcp: ${e}`);
  for (const w of warnings) warn(`webmcp: warning: ${w}`);
  if (errors.length) return 1;
  for (const [f, text] of Object.entries(files)) { mkdirSync(path.dirname(f), { recursive: true }); writeFileSync(f, text); }
  const pages = Object.keys(files).length - 1;
  log(pages > 0 ? `webmcp: ${cfg.webmcp.tools.length} tool(s) on ${pages} page(s)` : "webmcp: no tools, nothing written");
  return 0;
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) process.exitCode = await main(process.argv.slice(2));
