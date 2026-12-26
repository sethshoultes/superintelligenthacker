// webmcp (site-kit#330): registers the site's tools with the browser's WebMCP API, so an agent in the browser can call them.
// scripts/webmcp.mjs puts the site's tools in TOOLS and writes this file to <built-dir>/assets/plugins/webmcp/webmcp.js; as
// it stands here it registers nothing. A browser without document.modelContext.registerTool gets nothing: no polyfill.
//
// Each tool's execute posts its input as JSON to the endpoint the tool's form already uses and returns the answer as MCP text
// content, with isError when the endpoint answers an error status, so the agent reads the endpoint's own message.
//
// Loading the script registers the tools, as before. A single-page site can also drop them and add them back (site-kit#725):
// the module exports unregister(), which removes the tools the load added, and register(), which adds them again and returns
// its own unregister(). Removal follows the WebMCP draft (Community Group report, 10 December 2026): registerTool takes
// { signal }, and aborting that signal unregisters the tool; the draft has no unregisterTool method. Where a browser does
// have one (an earlier build), it is called too.
const TOOLS = [];

function definition(tool) {
  return {
    name: tool.name,
    description: tool.description,
    inputSchema: tool.inputSchema,
    annotations: tool.annotations,
    async execute(input, options) {
      const res = await fetch(tool.endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input ?? {}),
        signal: options?.signal,
      });
      const answer = { content: [{ type: "text", text: await res.text() }] };
      if (!res.ok) answer.isError = true;
      return answer;
    },
  };
}

// Adds this site's tools to context and returns a function that removes exactly those. A second call of that function does
// nothing, and so does every call where the browser has no WebMCP API.
export function register(context = globalThis.document?.modelContext) {
  if (typeof context?.registerTool !== "function" || TOOLS.length === 0) return () => {};
  const controller = new AbortController();
  const byName = typeof context.unregisterTool === "function";
  // Only a name this call registered may be removed by name: a refusal (the name is another script's) never counts, and a
  // registration still settling when unregister() runs is removed only if it then succeeds (site-kit#725, Copilot on
  // garagedoorscience#1031).
  const entries = [];
  const drop = (entry) => {
    try {
      context.unregisterTool(entry.name);
    } catch {
      // Already gone: the abort removed it.
    }
  };
  let done = false;
  for (const tool of TOOLS) {
    let registered;
    try {
      registered = context.registerTool(definition(tool), { signal: controller.signal });
    } catch (err) {
      console.warn(`webmcp: ${tool.name} was not registered: ${err?.message ?? err}`);
      continue;
    }
    const entry = { name: tool.name, state: "pending" };
    entries.push(entry);
    Promise.resolve(registered).then(
      () => {
        entry.state = "ok";
        if (done && byName) drop(entry);
      },
      (err) => {
        entry.state = "failed";
        // registerTool rejects with NotAllowedError where the page's permissions policy turns tools off, and with
        // InvalidStateError where the name is taken. It also rejects, with the signal's reason, once unregister() aborts
        // it: that one is ours, not a failure.
        if (controller.signal.aborted && err === controller.signal.reason) return;
        console.warn(`webmcp: ${tool.name} was not registered: ${err?.message ?? err}`);
      },
    );
  }
  return function unregister() {
    if (done) return;
    done = true;
    controller.abort();
    if (byName) for (const entry of entries) if (entry.state === "ok") drop(entry);
  };
}

const loaded = register();

// Removes the tools this script registered when it loaded. register() adds them back.
export function unregister() {
  loaded();
}
