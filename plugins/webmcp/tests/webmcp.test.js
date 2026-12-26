// plugins/webmcp (site-kit#330): the build step on built dirs made in a temp folder (nothing written without a block, each
// refusal, the endpoint check, the script tag on each named page), and the page script run headless in Node with a stub
// document.modelContext: it registers exactly the configured tools, execute posts to the endpoint, and with no API it does nothing.
import test, { after } from "node:test";
import assert from "node:assert";
import { mkdtempSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath, pathToFileURL } from "node:url";
import { SRC, TAG, endpointUrl, inlineTools, pageScript, plan, problems, trialMeta } from "../scripts/webmcp.mjs";
import { createHash } from "node:crypto";

const SCRIPT = fileURLToPath(new URL("../scripts/webmcp.mjs", import.meta.url));
const PAGE_JS = fileURLToPath(new URL("../page/webmcp.js", import.meta.url));
const ORIGIN = "https://example.com";
const dirs = [];
after(() => { for (const d of dirs) rmSync(d, { recursive: true, force: true }); });

const PAGE = "<!doctype html><html><head><title>x</title></head><body><main>x</main></body></html>";
function site(files = { "index.html": PAGE, "tools/a/index.html": PAGE }) {
  const d = mkdtempSync(path.join(tmpdir(), "webmcp-"));
  dirs.push(d);
  for (const [rel, body] of Object.entries(files)) {
    mkdirSync(path.dirname(path.join(d, rel)), { recursive: true });
    writeFileSync(path.join(d, rel), body);
  }
  return d;
}
const listing = (d) => readdirSync(d, { recursive: true }).sort();
const LLMS = { name: "llms_txt", description: "Write a site's llms.txt", endpoint: "/api/llms-txt", annotations: { readOnlyHint: true },
  inputSchema: { type: "object", properties: { url: { type: "string" } }, required: ["url"] } };
const AUDIT = { name: "audit", description: "Audit a business", endpoint: "https://api.example.net/audit", annotations: { consequentialHint: true },
  inputSchema: { type: "object", properties: { city: { type: "string" } } } };
const cfg = (webmcp, extra = {}) => ({ origin: ORIGIN, name: "x", description: "x", ...extra, ...(webmcp === undefined ? {} : { webmcp }) });
const BLOCK = { pages: ["/", "/tools/a/"], tools: [LLMS, AUDIT] };
const answers = (status) => { const asked = []; const f = async (url, init) => { asked.push([url, init.method]); return new Response(null, { status }); }; f.asked = asked; return f; };
const cli = (dir, config, ...flags) => {
  const f = path.join(site({}), "agents.json");
  writeFileSync(f, JSON.stringify(config));
  return spawnSync(process.execPath, [SCRIPT, dir, "--config", f, ...flags], { encoding: "utf8" });
};

test("no webmcp block, or one with no tools, writes nothing", async () => {
  for (const c of [cfg(undefined), cfg({ pages: ["/"], tools: [] }), cfg({ tools: [] })]) {
    const d = site();
    const before = listing(d);
    assert.deepEqual(await plan(d, c, { fetcher: answers(200) }), { errors: [], warnings: [], files: {} });
    const r = cli(d, c);
    assert.equal(r.status, 0, r.stderr);
    assert.match(r.stdout, /nothing written/);
    assert.deepEqual(listing(d), before);
    assert.equal(readFileSync(path.join(d, "index.html"), "utf8"), PAGE);
  }
});

test("each refusal names the tool and what is wrong", () => {
  const without = (k) => { const t = { ...LLMS }; delete t[k]; return t; };
  const cases = [
    [{ pages: ["/"], tools: [without("endpoint")] }, "(llms_txt) has no endpoint"],
    [{ pages: ["/"], tools: [{ ...LLMS, endpoint: "  " }] }, "(llms_txt) has no endpoint"],
    [{ pages: ["/"], tools: [without("name")] }, "webmcp.tools[0] has no name"],
    [{ pages: ["/"], tools: [without("description")] }, "(llms_txt) has no description"],
    [{ pages: ["/"], tools: [without("inputSchema")] }, "(llms_txt) has no inputSchema"],
    [{ pages: ["/"], tools: [{ ...LLMS, inputSchema: "url" }] }, "the inputSchema is a JSON Schema object"],
    [{ pages: ["/"], tools: [{ ...LLMS, inputSchema: [] }] }, "the inputSchema is a JSON Schema object"],
    [{ pages: ["/"], tools: [{ ...LLMS, inputSchema: { type: "string" } }] }, "the inputSchema is a JSON Schema object"],
    [{ pages: ["/"], tools: [{ ...LLMS, endpoint: "http://example.com/api" }] }, "the endpoint is a path on the site's origin"],
    [{ pages: ["/"], tools: [{ ...LLMS, endpoint: "//evil.example/api" }] }, "the endpoint is a path on the site's origin"],
    [{ pages: ["/"], tools: [{ ...LLMS, name: "has space" }] }, "the name is 1 to 128"],
    [{ pages: ["/"], tools: [LLMS, LLMS] }, "the name is used twice"],
    [{ pages: ["/"], tools: [{ ...LLMS, method: "GET" }] }, 'unknown key "method"'],
    [{ pages: ["/"], tools: ["llms_txt"] }, "webmcp.tools[0] is an object"],
    [{ pages: ["/"], tools: {} }, "webmcp.tools is a list"],
    [{ tools: [LLMS] }, "webmcp.pages lists the pages"],
    [{ pages: ["/tools/a"], tools: [LLMS] }, "is not a page path"],
    [{ pages: ["/../x/"], tools: [LLMS] }, "is not a page path"],
    [{ pages: ["/./"], tools: [LLMS] }, "is not a page path"],
    [{ pages: ["/"], tools: [LLMS], extra: 1 }, 'webmcp: unknown key "extra"'],
    [[LLMS], "webmcp is an object"],
  ];
  for (const [block, want] of cases) {
    const got = problems(block, ORIGIN);
    assert.ok(got.some((p) => p.includes(want)), `${JSON.stringify(block)}: want "${want}", got ${JSON.stringify(got)}`);
  }
  assert.ok(problems({ pages: ["/"], tools: [LLMS] }, undefined).some((p) => p.includes("the endpoint is a path on the site's origin")),
    "a path endpoint needs the config's origin");
  assert.deepEqual(problems(BLOCK, ORIGIN), []);
});

test("a refused config writes nothing and exits 1, naming each problem", () => {
  const d = site();
  const before = listing(d);
  const { endpoint, ...noEndpoint } = LLMS;
  const r = cli(d, cfg({ pages: ["/"], tools: [noEndpoint, { ...AUDIT, inputSchema: [] }] }), "--offline");
  assert.equal(r.status, 1);
  assert.match(r.stderr, /webmcp: webmcp\.tools\[0\] \(llms_txt\) has no endpoint/);
  assert.match(r.stderr, /webmcp: webmcp\.tools\[1\] \(audit\): the inputSchema/);
  assert.deepEqual(listing(d), before);
});

test("an endpoint that does not answer, or answers 404, 410 or 5xx, is refused unless --offline", async () => {
  for (const [fetcher, want] of [[answers(404), "answers 404"], [answers(410), "answers 410"], [answers(502), "answers 502"],
    [async () => { throw new Error("getaddrinfo ENOTFOUND"); }, "does not answer (getaddrinfo ENOTFOUND)"]]) {
    const { errors, files } = await plan(site(), cfg(BLOCK), { fetcher });
    assert.deepEqual(files, {});
    assert.ok(errors.includes(`llms_txt: ${ORIGIN}/api/llms-txt ${want}`), JSON.stringify(errors));
  }
  for (const status of [200, 400, 403, 405]) {
    const fetcher = answers(status);
    assert.deepEqual((await plan(site(), cfg(BLOCK), { fetcher })).errors, [], `${status} is an endpoint that is there`);
    assert.deepEqual(fetcher.asked, [[`${ORIGIN}/api/llms-txt`, "GET"], [AUDIT.endpoint, "GET"]]);
  }
  const fetcher = answers(404);
  assert.deepEqual((await plan(site(), cfg(BLOCK), { offline: true, fetcher })).errors, []);
  assert.deepEqual(fetcher.asked, [], "--offline asks nothing");
});

test("a named page that was not built, or has no single </body>, is refused", async () => {
  const off = { offline: true };
  let r = await plan(site({ "index.html": PAGE }), cfg(BLOCK), off);
  assert.deepEqual(r.errors, [`/tools/a/: no built page at ${path.join("tools", "a", "index.html")}`]);
  r = await plan(site({ "index.html": "<p>x</p>", "tools/a/index.html": PAGE + "</body>" }), cfg(BLOCK), off);
  assert.deepEqual(r.errors, ["/ has 0 </body> tags; the script goes before the one", "/tools/a/ has 2 </body> tags; the script goes before the one"]);
  assert.deepEqual(r.files, {});
});

test("the build writes the script and adds one tag before </body> on each named page, and only those", () => {
  const d = site({ "index.html": PAGE, "tools/a/index.html": PAGE.replace("</body>", "</BODY>"), "about/index.html": PAGE });
  const r = cli(d, cfg(BLOCK), "--offline");
  assert.equal(r.status, 0, r.stderr);
  assert.equal(r.stdout.trim(), "webmcp: 2 tool(s) on 2 page(s)");
  assert.equal(readFileSync(path.join(d, "index.html"), "utf8"), PAGE.replace("</body>", `${TAG}\n</body>`));
  assert.equal(readFileSync(path.join(d, "tools/a/index.html"), "utf8"), PAGE.replace("</body>", `${TAG}\n</BODY>`));
  assert.equal(readFileSync(path.join(d, "about/index.html"), "utf8"), PAGE);
  const js = readFileSync(path.join(d, SRC), "utf8");
  assert.ok(js.includes('"name": "llms_txt"') && !js.includes("const TOOLS = [];"), "the tools are inlined");
  const again = cli(d, cfg(BLOCK), "--offline");
  assert.equal(again.status, 1);
  assert.match(again.stderr, /\/ already has the webmcp script/);
});

// The page script as the build writes it, run as a browser would load it, with this document and fetch.
async function load(file, document, fetchStub) {
  const saved = { document: globalThis.document, fetch: globalThis.fetch };
  globalThis.document = document;
  globalThis.fetch = fetchStub;
  try {
    await import(`${pathToFileURL(file).href}?run=${Math.random()}`);
  } finally {
    globalThis.document = saved.document;
    globalThis.fetch = saved.fetch;
  }
  return fetchStub;
}
function built() {
  const d = site();
  const r = cli(d, cfg(BLOCK), "--offline");
  assert.equal(r.status, 0, r.stderr);
  return path.join(d, SRC);
}
function stubContext() {
  const registered = [];
  return { registered, modelContext: { registerTool: async (tool, options) => { registered.push({ tool, options }); } } };
}
function recordingFetch(status, text) {
  const calls = [];
  const f = async (url, init) => { calls.push({ url, ...init }); return new Response(text, { status }); };
  f.calls = calls;
  return f;
}

test("headless: the script registers exactly the configured tools", async () => {
  const doc = stubContext();
  await load(built(), doc, recordingFetch(200, "{}"));
  assert.deepEqual(doc.registered.map(({ tool }) => ({ name: tool.name, description: tool.description, inputSchema: tool.inputSchema, annotations: tool.annotations })),
    [LLMS, AUDIT].map(({ name, description, inputSchema, annotations }) => ({ name, description, inputSchema, annotations })));
  assert.ok(doc.registered.every(({ tool }) => typeof tool.execute === "function"));
});

test("a path endpoint joins an origin with or without a trailing slash as one address (maint-review on #331)", () => {
  assert.equal(endpointUrl("/api/x", "https://example.com/"), "https://example.com/api/x");
  assert.equal(endpointUrl("/api/x", "https://example.com"), "https://example.com/api/x");
});

test("headless: a $ in tool text is kept as written, never read as a replacement pattern (mi-dev-2 on #331)", async () => {
  const DOLLAR = { name: "dollar", description: "costs $5: a $& b $' c $` d $$ e", endpoint: "https://api.example.net/price$&x", annotations: { readOnlyHint: true },
    inputSchema: { type: "object", properties: { q: { type: "string", description: "a $' quote" } } } };
  const d = site();
  const r = cli(d, cfg({ pages: ["/"], tools: [DOLLAR] }), "--offline");
  assert.equal(r.status, 0, r.stderr);
  const doc = stubContext();
  const fetchStub = await load(path.join(d, SRC), doc, recordingFetch(200, "{}"));
  assert.equal(doc.registered.length, 1);
  const { tool } = doc.registered[0];
  assert.equal(tool.description, DOLLAR.description);
  assert.deepEqual(tool.inputSchema, DOLLAR.inputSchema);
  const globalFetch = globalThis.fetch;
  globalThis.fetch = fetchStub;
  try {
    await tool.execute({ q: "x" });
  } finally {
    globalThis.fetch = globalFetch;
  }
  assert.equal(fetchStub.calls[0].url, DOLLAR.endpoint);
});

test("headless: execute posts the input as JSON to the tool's endpoint and returns the answer as text content", async () => {
  const doc = stubContext();
  const fetchStub = recordingFetch(200, '{"llms":"# Example"}');
  await load(built(), doc, fetchStub);
  const signal = new AbortController().signal;
  const [llms, audit] = doc.registered.map(({ tool }) => tool);
  const globalFetch = globalThis.fetch;
  globalThis.fetch = fetchStub;
  try {
    assert.deepEqual(await llms.execute({ url: "example.org" }, { signal }), { content: [{ type: "text", text: '{"llms":"# Example"}' }] });
    await audit.execute({ city: "St. George" });
  } finally {
    globalThis.fetch = globalFetch;
  }
  assert.deepEqual(fetchStub.calls.map(({ url, method, headers, body }) => ({ url, method, headers, body })), [
    { url: "/api/llms-txt", method: "POST", headers: { "Content-Type": "application/json" }, body: '{"url":"example.org"}' },
    { url: AUDIT.endpoint, method: "POST", headers: { "Content-Type": "application/json" }, body: '{"city":"St. George"}' },
  ]);
  assert.equal(fetchStub.calls[0].signal, signal, "the agent's cancel reaches the request");
});

test("headless: an endpoint error comes back as isError with the endpoint's own message", async () => {
  const doc = stubContext();
  const fetchStub = recordingFetch(400, '{"error":"Please enter a website address."}');
  await load(built(), doc, fetchStub);
  const globalFetch = globalThis.fetch;
  globalThis.fetch = fetchStub;
  try {
    assert.deepEqual(await doc.registered[0].tool.execute({}),
      { content: [{ type: "text", text: '{"error":"Please enter a website address."}' }], isError: true });
  } finally {
    globalThis.fetch = globalFetch;
  }
});

test("headless: no registration and no request where the browser has no WebMCP API", async () => {
  for (const doc of [undefined, {}, { modelContext: undefined }, { modelContext: {} }, { modelContext: { registerTool: "no" } }]) {
    const fetchStub = recordingFetch(200, "{}");
    await load(built(), doc, fetchStub);
    assert.deepEqual(fetchStub.calls, []);
  }
});

test("headless: the unbuilt page script registers nothing", async () => {
  const doc = stubContext();
  await load(PAGE_JS, doc, recordingFetch(200, "{}"));
  assert.deepEqual(doc.registered, []);
});

// site-kit#710: annotations on every tool, and the origin-trial token from the site's config.
test("a tool without readOnlyHint or consequentialHint true is refused, and so is a bad annotation", () => {
  const at = (annotations) => problems({ pages: ["/"], tools: [{ ...LLMS, annotations }] }, ORIGIN);
  const missing = { ...LLMS }; delete missing.annotations;
  assert.deepEqual(problems({ pages: ["/"], tools: [missing] }, ORIGIN),
    ["webmcp.tools[0] (llms_txt) has no annotations: readOnlyHint true if it only reads, consequentialHint true if it writes or sends"]);
  for (const a of [{}, { readOnlyHint: false }, { untrustedContentHint: true }, { consequentialHint: false }])
    assert.deepEqual(at(a), ["webmcp.tools[0] (llms_txt) writes (readOnlyHint isn't true) without consequentialHint: true"], JSON.stringify(a));
  assert.deepEqual(at({ readOnlyHint: true, consequentialHint: true }), ["webmcp.tools[0] (llms_txt): readOnlyHint and consequentialHint can't both be true"]);
  assert.deepEqual(at({ readOnlyHint: true, destructiveHint: true }), ["webmcp.tools[0] (llms_txt): unknown annotation \"destructiveHint\""]);
  assert.deepEqual(at({ readOnlyHint: "yes" }), ["webmcp.tools[0] (llms_txt): annotations.readOnlyHint is true or false",
    "webmcp.tools[0] (llms_txt) writes (readOnlyHint isn't true) without consequentialHint: true"]);
  assert.deepEqual(at([]), ["webmcp.tools[0] (llms_txt): annotations is an object"]);
  assert.deepEqual(at({ readOnlyHint: true, untrustedContentHint: true }), []);
  assert.deepEqual(at({ consequentialHint: true }), []);
});

const TOKEN = "A".repeat(40) + "+/" + "b".repeat(20) + "==";
test("a malformed originTrial is refused; no token builds with a visible warning", async () => {
  for (const bad of ["", "has space ok!", 12, "<script>", "x".repeat(10)])
    assert.deepEqual(problems({ ...BLOCK, originTrial: bad }, ORIGIN), ["webmcp.originTrial is the site's origin-trial token, as Chrome's console gives it"], String(bad));
  const d = site();
  const r = cli(d, cfg(BLOCK), "--offline");
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /webmcp: warning: no originTrial token/);
  assert.ok(!readFileSync(path.join(d, "index.html"), "utf8").includes("origin-trial"));
});

test("the token goes in one meta tag before </head> on each named page, and only those", () => {
  const d = site({ "index.html": PAGE, "tools/a/index.html": PAGE.replace("</head>", "</HEAD>"), "about/index.html": PAGE });
  const r = cli(d, cfg({ ...BLOCK, originTrial: TOKEN }), "--offline");
  assert.equal(r.status, 0, r.stderr);
  assert.equal(r.stderr, "");
  const meta = trialMeta(TOKEN);
  assert.equal(readFileSync(path.join(d, "index.html"), "utf8"), PAGE.replace("</head>", `${meta}\n</head>`).replace("</body>", `${TAG}\n</body>`));
  assert.equal(readFileSync(path.join(d, "tools/a/index.html"), "utf8"), PAGE.replace("</head>", `${meta}\n</HEAD>`).replace("</body>", `${TAG}\n</body>`));
  assert.equal(readFileSync(path.join(d, "about/index.html"), "utf8"), PAGE);
  assert.ok(!readFileSync(path.join(d, SRC), "utf8").includes(TOKEN), "the token is not in the script");
});

test("with a token, a named page without one </head> is refused and nothing is written", async () => {
  const d = site({ "index.html": PAGE.replace("</head>", ""), "tools/a/index.html": PAGE });
  const r = await plan(d, cfg({ ...BLOCK, originTrial: TOKEN }), { offline: true });
  assert.deepEqual(r.errors, ["/ has 0 </head> tags; the origin-trial meta goes before the one"]);
  assert.deepEqual(r.files, {});
});

test("inlineTools escapes <, U+2028 and U+2029, so tool text can't close or break a script it is inlined into (site-kit#687)", async () => {
  const bad = { ...LLMS, description: "a </script><script>alert(1)</script> and <!-- x --> with \u2028 and \u2029" };
  const out = inlineTools("const TOOLS = [];\n", [bad]);
  assert.ok(!out.includes("<"), out);
  assert.ok(!out.includes("\u2028") && !out.includes("\u2029"), "the separators are escaped");
  assert.ok(out.includes("\\u003c/script>\\u003cscript>"), out);
  // the escaped JSON still reads back as the same text
  const TOOLS = new Function(`${out}; return TOOLS;`)();
  assert.strictEqual(TOOLS[0].description, bad.description);
});

test("an HTML site's build output is byte for byte what main's pageScript wrote before inlineTools was split out (site-kit#683)", async () => {
  // sha256 of each file plan() wrote for this fixture at main 0.2.0 (site-kit#712), from the real generator before the split.
  // The script's own hash moved once on purpose, at 0.4.0, when page/webmcp.js gained register and unregister (site-kit#725),
  // and at 0.4.1, when removal by name kept to the names this script registered.
  const d = site();
  const { errors, files } = await plan(d, cfg(BLOCK), { offline: true });
  assert.deepStrictEqual(errors, []);
  const got = Object.fromEntries(Object.entries(files).map(([f, t]) => [path.relative(d, f), createHash("sha256").update(t).digest("hex")]));
  assert.deepStrictEqual(got, {
    [path.join("assets", "plugins", "webmcp", "webmcp.js")]: "38681270d8e9b50f544903de399987501aca648eb4b044dcc1d921dbdfb013aa",
    "index.html": "8b2d728fc793eee234a7f1865ed669d8fcf0b8410d3f28a3ed43f0815dc4b691",
    [path.join("tools", "a", "index.html")]: "8b2d728fc793eee234a7f1865ed669d8fcf0b8410d3f28a3ed43f0815dc4b691",
  });
});

test("inlineTools alone: a page source and the tools in, the script out, with only the five tool keys, annotations kept (site-kit#683)", () => {
  const source = "// head\nconst TOOLS = [];\n// tail $& $'\n";
  const out = inlineTools(source, [{ ...LLMS, extra: "dropped" }]);
  assert.strictEqual(out, `// head\nconst TOOLS = ${JSON.stringify([{ name: LLMS.name, description: LLMS.description, inputSchema: LLMS.inputSchema, annotations: LLMS.annotations, endpoint: LLMS.endpoint }], null, 2)};\n// tail $& $'\n`);
  assert.strictEqual(inlineTools(readFileSync(PAGE_JS, "utf8"), [LLMS, AUDIT]), pageScript([LLMS, AUDIT]));
  assert.throws(() => inlineTools("no slot here", [LLMS]), /exactly once/);
  assert.throws(() => inlineTools("const TOOLS = [];const TOOLS = [];", [LLMS]), /exactly once/);
});

// site-kit#725: a single-page site drops the tools and adds them back. The fake follows the WebMCP draft (Community Group
// report, 10 December 2026): registerTool(tool, { signal }) refuses a name already registered, and aborting the signal
// removes the tool and rejects registerTool's promise with the signal's reason. It has no unregisterTool.
function draftContext() {
  const tools = new Map();
  const modelContext = {
    registerTool(tool, options = {}) {
      if (tools.has(tool.name)) return Promise.reject(new DOMException(`${tool.name} is registered`, "InvalidStateError"));
      if (options.signal?.aborted) return Promise.reject(options.signal.reason);
      tools.set(tool.name, tool);
      return new Promise((_, reject) => options.signal?.addEventListener("abort", () => {
        tools.delete(tool.name);
        reject(options.signal.reason);
      }));
    },
  };
  return { modelContext, names: () => [...tools.keys()].sort() };
}
async function loadModule(file, document) {
  const saved = globalThis.document;
  globalThis.document = document;
  try {
    return await import(`${pathToFileURL(file).href}?run=${Math.random()}`);
  } finally {
    globalThis.document = saved;
  }
}
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
async function warnings(fn) {
  const saved = console.warn;
  const said = [];
  console.warn = (...args) => said.push(args.join(" "));
  try {
    await fn();
    await new Promise((resolve) => setTimeout(resolve, 0));
  } finally {
    console.warn = saved;
  }
  return said;
}

test("unregister removes exactly the tools the load added, register adds them back, and a second unregister does nothing", async () => {
  const doc = draftContext();
  doc.modelContext.registerTool({ name: "other_script" });
  const said = await warnings(async () => {
    const mod = await loadModule(built(), doc);
    assert.deepEqual(doc.names(), ["audit", "llms_txt", "other_script"], "the load registers each tool once");
    mod.unregister();
    assert.deepEqual(doc.names(), ["other_script"], "only this script's tools go");
    mod.unregister();
    assert.deepEqual(doc.names(), ["other_script"]);
    const drop = mod.register(doc.modelContext);
    assert.deepEqual(doc.names(), ["audit", "llms_txt", "other_script"], "register adds them back");
    drop();
    drop();
    assert.deepEqual(doc.names(), ["other_script"]);
    const again = mod.register(doc.modelContext);
    assert.deepEqual(doc.names(), ["audit", "llms_txt", "other_script"], "and again after a second round");
    again();
  });
  assert.deepEqual(said, [], "our own abort is not reported as a failed registration");
});

test("register reads document.modelContext when it is called, as a page does on returning to a route", async () => {
  const doc = draftContext();
  const mod = await loadModule(built(), doc);
  mod.unregister();
  const saved = globalThis.document;
  globalThis.document = doc;
  try {
    const drop = mod.register();
    assert.deepEqual(doc.names(), ["audit", "llms_txt"]);
    drop();
  } finally {
    globalThis.document = saved;
  }
  assert.deepEqual(doc.names(), []);
});

test("a refusal that isn't our abort is still reported, and unregister still works after it", async () => {
  const doc = draftContext();
  doc.modelContext.registerTool({ name: "llms_txt" });
  let mod;
  const said = await warnings(async () => { mod = await loadModule(built(), doc); });
  assert.equal(said.length, 1);
  assert.match(said[0], /webmcp: llms_txt was not registered: llms_txt is registered/);
  assert.deepEqual(doc.names(), ["audit", "llms_txt"]);
  mod.unregister();
  assert.deepEqual(doc.names(), ["llms_txt"], "the other script's llms_txt stays");
});

test("a browser with unregisterTool and no signal support (an earlier build) gets the tools removed by name", async () => {
  const tools = new Set();
  const modelContext = {
    registerTool: async (tool) => { tools.add(tool.name); },
    unregisterTool: (name) => { if (!tools.delete(name)) throw new DOMException(`${name} unknown`, "NotFoundError"); },
  };
  const mod = await loadModule(built(), { modelContext });
  await tick();
  assert.deepEqual([...tools].sort(), ["audit", "llms_txt"]);
  mod.unregister();
  assert.deepEqual([...tools], []);
  mod.unregister();
  const drop = mod.register(modelContext);
  await tick();
  assert.deepEqual([...tools].sort(), ["audit", "llms_txt"]);
  mod.unregister();
  assert.deepEqual([...tools].sort(), ["audit", "llms_txt"], "a spent unregister never removes a later registration by name");
  drop();
  assert.deepEqual([...tools], []);
});

test("with no WebMCP API, and in the unbuilt script, register and unregister do nothing and throw nothing", async () => {
  for (const doc of [undefined, {}, { modelContext: undefined }, { modelContext: {} }, { modelContext: { registerTool: "no" } }]) {
    const mod = await loadModule(built(), doc);
    mod.unregister();
    mod.unregister();
    const drop = mod.register(doc?.modelContext);
    assert.equal(typeof drop, "function");
    drop();
  }
  const doc = draftContext();
  const mod = await loadModule(PAGE_JS, doc);
  mod.register(doc.modelContext)();
  mod.unregister();
  assert.deepEqual(doc.names(), []);
});

// Copilot on garagedoorscience#1031: on a by-name build, a name this script was refused (another script holds it) must
// never be removed, and a registration still settling when unregister() runs is removed only if it then succeeds.
function byNameContext() {
  const tools = new Map();
  const pending = [];
  const modelContext = {
    registerTool(tool) {
      if (tools.has(tool.name)) return Promise.reject(new DOMException(`${tool.name} is registered`, "InvalidStateError"));
      if (modelContext.slow) {
        let settle;
        const p = new Promise((resolve, reject) => { settle = { resolve, reject }; });
        pending.push({ name: tool.name, ...settle, add: () => tools.set(tool.name, "site") });
        return p;
      }
      tools.set(tool.name, "site");
      return Promise.resolve();
    },
    unregisterTool(name) {
      if (!tools.delete(name)) throw new DOMException(`${name} unknown`, "NotFoundError");
    },
  };
  return { modelContext, tools, pending };
}

test("a by-name build: a name refused because another script holds it is never removed by unregister", async () => {
  const ctx = byNameContext();
  ctx.tools.set("llms_txt", "other script");
  let mod;
  const said = await warnings(async () => { mod = await loadModule(built(), { modelContext: ctx.modelContext }); });
  assert.equal(said.length, 1);
  mod.unregister();
  assert.deepEqual([...ctx.tools], [["llms_txt", "other script"]]);
  const drop = mod.register(ctx.modelContext);
  await tick();
  drop();
  assert.deepEqual([...ctx.tools], [["llms_txt", "other script"]]);
});

test("a by-name build: unregister before a registration settles removes it if it succeeds, and nothing if it fails", async () => {
  const ctx = byNameContext();
  const mod = await loadModule(built(), { modelContext: ctx.modelContext });
  await tick();
  mod.unregister();
  ctx.modelContext.slow = true;
  const drop = mod.register(ctx.modelContext);
  assert.equal(ctx.pending.length, 2);
  drop();
  const [llms, audit] = ctx.pending;
  llms.add();
  llms.resolve();
  ctx.tools.set("audit", "other script");
  audit.reject(new DOMException("audit is registered", "InvalidStateError"));
  await warnings(tick);
  assert.deepEqual([...ctx.tools], [["audit", "other script"]], "ours went once it settled; the other script's stayed");
});
