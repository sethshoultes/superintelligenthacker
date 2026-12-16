# webmcp

Registers a site's real tools with the browser's WebMCP API, so an agent in the browser can call them (site-kit#330,
herdos#3873). It covers the webMcp check on isitagentready. It follows the
[WebMCP explainer](https://github.com/webmachinelearning/webmcp):

```js
document.modelContext.registerTool({ name, description, inputSchema, annotations, execute })
```

- **Feature check.** The page script checks for `document.modelContext.registerTool` and does nothing without it. There's
  no polyfill. The explainer names only `document.modelContext`, so the script doesn't look for `navigator.modelContext`.
- **What `execute` does.** It posts the agent's input as JSON to the tool's endpoint, the same endpoint the tool's form
  already uses. It returns the answer as MCP text content (`{content: [{type: "text", text}]}`). When the endpoint answers
  with an error status, it adds `isError: true`, so the agent reads the endpoint's own message and can try again. The
  agent's cancel (`options.signal`) reaches the request.
- **Nothing new server-side.** It adds no new endpoint and no key. Tools that need sign-in are out of scope.

## The config

The tools come from a `webmcp` block in the site's agent config. That's the same file site-templates' `discovery.py`
reads (on a Jekyll site, `_data/agents.json`), so a site keeps one agent config. The plugin reads only `origin` and
`webmcp`:

```json
{"origin": "https://example.com",
 "webmcp": {"pages": ["/", "/tools/llms-txt/"],
            "originTrial": "<the site's WebMCP origin-trial token>",
            "tools": [{"name": "llms_txt", "description": "Write a site's llms.txt from its sitemap",
                       "endpoint": "/api/llms-txt",
                       "annotations": {"readOnlyHint": true},
                       "inputSchema": {"type": "object",
                                       "properties": {"url": {"type": "string", "description": "The site's address"}},
                                       "required": ["url"]}}]}}
```

- `pages`: the pages that get the script. Each is a path ending in `/`, served as `<dir>/<path>/index.html`. List the home
  page, so a scanner sees the script on load, and each tool's own page.
- `originTrial`: the site's token for Chrome's WebMCP origin trial (site-kit#710), from the origin-trials console,
  registered for the site's own origin. The build puts it in `<meta http-equiv="origin-trial" content="...">` before
  `</head>` on each listed page, so ordinary Chrome 149+ lists the tools with no flag. The token is public (it ships in
  the page), so it lives in this config, never in the kit. Without one, the build still runs but prints
  `webmcp: warning: no originTrial token`, and only a Chrome with `chrome://flags/#enable-webmcp-testing` on sees the tools.
  A token expires with the trial; note its expiry on the site's issue.
- `tools`: each tool needs five things.
  - `name`: 1 to 128 letters, digits, `_`, `.` or `-`, and each name only once.
  - `description`: what the tool does, for the agent.
  - `inputSchema`: a JSON Schema object with `"type": "object"`. Put a `description` on each property.
  - `endpoint`: a path on `origin`, or an `https://` address. The tool posts its input there as JSON.
  - `annotations`: Chrome's hints, booleans. `readOnlyHint: true` for a tool that only reads, like `get_page`.
    `consequentialHint: true` for one that writes or sends anything (a form, a message, an order), so the browser can ask
    the person first. Exactly one of the two is true. `untrustedContentHint: true` may be added when the answer carries
    text other people wrote.

With no block, or a block with no tools, the step writes nothing.

## A site with no built HTML

`scripts/webmcp.mjs` exports the inline step on its own, `inlineTools(source, tools)`: the text of `page/webmcp.js` and the
tools in, the script with the tools inlined out. It reads and writes nothing. A site whose pages are not static HTML (a
Next app on Vercel, garagedoorscience#1014) vendors the plugin, checks its block with `problems(block, origin)`, and
serves `inlineTools(<its vendored page/webmcp.js>, block.tools)` from its own route, then loads that route with one
`<script type="module">` tag. The script is the same one an HTML site gets (site-kit#683).
The tools' JSON has `<`, U+2028 and U+2029 escaped, so a tool's text can't end a `<script>` block even if a site inlines the
script into one; it reads back as the same text (0.3.1, site-kit#687).

## A single-page site

Loading the script registers the tools, as on any site. In a single-page app the page doesn't reload when a visitor moves
on, so the tools would stay registered on every route after the first. The script is a module, and from 0.4.0
(site-kit#725) it exports two functions for that:

- `unregister()` removes the tools the load registered, and only those. A second call does nothing.
- `register(context = document.modelContext)` adds them again and returns its own `unregister()`.

Both do nothing, and throw nothing, in a browser without the WebMCP API. Removal follows the WebMCP draft (Community Group
report, 10 December 2026): `registerTool(tool, { signal })`, and aborting the signal unregisters the tool. The draft has no
`unregisterTool`; where a browser has one (an earlier build), it is called too, and only for names this script
registered: a name refused because another script holds it is never removed (0.4.1).

Garage Door Science's case (garagedoorscience#1022): its tools belong to `/`, and it serves the script from its own route,
`/assets/plugins/webmcp/webmcp.js`. A component on the home page:

```js
useEffect(() => {
  let drop = () => {};
  import("/assets/plugins/webmcp/webmcp.js").then((webmcp) => { webmcp.unregister(); drop = webmcp.register(); });
  return () => drop(); // off the route: the tools go; back on it, the effect adds them again
}, []);
```

## Turning it on in a site

1. From the site's repo root, run `<kit>/scripts/plugin-sync.sh webmcp <tag>`.
2. **Keep the folder out of the served site.** The build writes the script the site serves, so the vendored folder
   shouldn't be served as-is. A Jekyll site adds `plugins/webmcp` to `exclude` in `_config.yml`.
3. **Run the step after the site's build**, before deploy:
   ```bash
   node plugins/webmcp/scripts/webmcp.mjs _site --config _data/agents.json
   ```
   It writes `_site/assets/plugins/webmcp/webmcp.js` with the tools inlined. On each listed page it adds
   `<script type="module" src="/assets/plugins/webmcp/webmcp.js"></script>` just before `</body>`. It refuses, and
   writes nothing, when any of these is true:
   - a tool has no name, description, endpoint, inputSchema or annotations;
   - a tool's annotations don't set exactly one of `readOnlyHint` and `consequentialHint` true, so a tool that writes
     can't ship without `consequentialHint`;
   - `originTrial` isn't a token, or a listed page has no single `</head>` for its meta tag;
   - an inputSchema isn't an object with `"type": "object"`;
   - an endpoint is neither a path on `origin` nor an https address;
   - the block has a key the plugin doesn't know, or a page path is malformed;
   - a listed page wasn't built, has no `</body>`, or already has the script;
   - an endpoint doesn't answer a GET, or answers 404, 410 or a server error, as `discovery.py` checks them. A POST
     endpoint that answers GET with 405 is there.

   `--offline` skips the endpoint check.
4. List `webmcp` in `.sitekit/features.json` with the issue number.

## The forms: declarative attributes

WebMCP's declarative explainer lets a `<form>` describe itself as a tool. The kit doesn't render a site's forms, so the
plugin doesn't add these attributes. A site can add them to its own form HTML, using the same name and words as its
`webmcp` entry:

```html
<form toolname="llms_txt" tooldescription="Write a site's llms.txt from its sitemap">
  <input name="url" toolparamdescription="The site's address" required>
</form>
```

Leave `toolautosubmit` off: the visitor still presses the button.

## What a site sets

Nothing in `plugin.json`. There's no binding, variable or secret, and the config is the `webmcp` block above.

## Tests

`node --test plugins/webmcp/tests/*.test.js` covers these cases:

- a missing or empty block writes nothing;
- each refusal;
- the endpoint check, and `--offline`;
- the tag goes on the listed pages, and only those;
- the annotation refusals, and the origin-trial meta (on listed pages only, and the warning without a token);
- the built script, run headless in Node with a stub `document.modelContext`:
  - it registers exactly the configured tools;
  - `execute` posts to the endpoint and passes the signal;
  - an endpoint error comes back as `isError`;
  - with no WebMCP API, it registers nothing and makes no request.
- `unregister` and `register` against a fake `modelContext` that follows the draft (site-kit#725):
  - `unregister()` removes exactly the tools the load added, and leaves another script's;
  - `register()` adds them back, and a second `unregister()` does nothing;
  - its own abort isn't reported as a failed registration, but another refusal still is;
  - an earlier build with `unregisterTool` and no signal has the tools removed by name, and a spent `unregister()` never
    removes a later registration;
  - on such a build, a name refused because another script holds it is never removed, and a registration still settling
    when `unregister()` runs is removed only if it then succeeds (0.4.1);
  - with no API, and in the unbuilt script, neither throws.
