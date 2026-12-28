"""Site templates: the docs library (site-kit#485). A product's help docs, kept as Markdown in the product's own repo and
vendored into the site at a pinned commit by scripts/docs_sync.py, become shelved, searchable pages in the site's design.
Key is first (sethshoultes/doorman's docs/help); Foo and MyWebsiteMemory use it by config alone.

  .sitekit/docs.json   the site's config: {"source": {"repo", "path", "commit"}, "title", "shelves": [{"key", "title"}]}
  .sitekit/docs.lock   what docs_sync wrote: the source, the commit and each file's sha256; a file that differs stops the build
  data/docs/*.md       one doc each, its slug the file name, front matter: title, shelf, hint, covers, screens, updated
  data/docs/features.json   the product's feature registry: a doc's covers must name one (the lead on site-kit#485)

  /docs/               the shelves in the config's order, each doc's title and hint, and a search box
  /docs/<slug>/        one doc, rendered from escaped Markdown, under the way back to its shelf and when it was updated
  /docs/<slug>.md      its twin
  /docs/index.json     slug, title, shelf, hint and the doc's words, for the search script, the product's app and its agent
  /docs/search.js      the search: same origin, no third party, no cookies; /docs/ lists every doc without it
  /docs/docs.css       the docs pages' own styles, linked only from them, so a site's blocks.css stays as it was

The Markdown is the product's, read as data: every character of text is escaped, and only headings (## and ###),
paragraphs, lists, **strong**, *em*, `code` and [links](...) are made (no _em_, so a snake_case word stays as it is). A link's target must be http, https, mailto or
this site's own path, or the build stops on that doc. A site with no .sitekit/docs.json builds as before. Standard library only.

A KB source (site-kit#746): "format": "kb" in the config, with "shelf_by_topic": [{"topic", "shelf"}] (in order, the first
rule whose topic the page has wins), "default_shelf" (for a page no rule shelves) and an optional "skip": [slug] (pages the
site leaves out). The front matter is the KB's: title, summary (the hint, up to 200 characters), page_level, topics ([a, b]),
sources ("  - x" lines), reviewed (the updated day) and status, with covers and screens optional; no features.json. Only
page_level: public pages that are not skipped are rendered; the others are left out, never an error. A first "# <title>" line
equal to the title is dropped. A link to a sibling, x.md or x.md#frag, goes to /docs/x/ when x is rendered, is its label as
text when x is skipped, and stops the build otherwise. A simple pipe table (header, --- row, body rows) is an escaped table,
and a ``` fence an escaped code block (no marks inside), inside the list item it is indented under, the list going on after
it; an unclosed fence stops the build. A config with no "format" builds byte for byte as before.
Each ## and ### has an id made as GitHub makes it (site-kit#833), and a link, from any page of the site, to a section a
docs page doesn't have stops the build, which names the page and the link.
A KB may also carry ontology.json (site-kit#757, ontology.py): it makes its own page, is served at /ontology.json, and
every code_ref in it must be in the lock's code_refs, checked by docs_sync at sync.
"""
import collections
import datetime
import hashlib
import html
import html.parser
import json
import pathlib
import re
import unicodedata
import urllib.parse

import layout
import ontology
import serialize

CONFIG = ".sitekit/docs.json"
LOCK = ".sitekit/docs.lock"
DIR = "data/docs"
INDEX = "/docs/"
SEARCH_JS = "docs/search.js"
DOCS_CSS = "docs/docs.css"
INDEX_JSON = "docs/index.json"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
KEY = re.compile(r"[a-z][a-z-]{0,39}\Z")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")   # ASCII digits only; a real day is checked in front_matter
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
          "December")   # fixed, not %B: the build machine's locale never changes a page
FIELDS = ("title", "shelf", "hint", "covers", "screens", "updated")
HERO_FIELDS = ("hero_image", "hero_alt", "hero_caption")   # optional (site-kit#516, #519): the page's hero art, its alt, its caption
KB_FIELDS = ("title", "summary", "page_level", "topics", "sources", "reviewed", "status")   # site-kit#746
KB_OPTIONAL = ("covers", "screens")
KB_CONFIG = {"source", "title", "shelves", "format", "shelf_by_topic", "default_shelf"}   # and "skip", optional
SIBLING = re.compile(r"([a-z0-9][a-z0-9-]{0,63})\.md(#[\w%-]+)?\Z")
HEADING = re.compile(r"<(h[23])>(.*?)</\1>")   # as render writes them: escaped text, so no other heading can match
FENCE = re.compile(r"( {0,3})```[A-Za-z0-9_+-]*\Z")
TABLE_RULE = re.compile(r"\|(?: *:?-+:? *\|)+\Z")
FIGURE = re.compile(r'!\[([^\]]*)\]\((/docs-img/[a-z0-9][a-z0-9-]{0,63}\.webp)(?: "([^"]*)")?\)')


def strict(name, text):
    """JSON that refuses a key repeated in one object (plain json keeps the last one silently)."""
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise layout.LayoutError(f"{name}: {k} is repeated")
            out[k] = v
        return out
    try:
        return json.loads(text, object_pairs_hook=pairs)
    except json.JSONDecodeError as e:
        raise layout.LayoutError(f"{name} can't be read: {e}") from None


def front_matter(name, text):
    """(fields, body) from a doc: a --- block of key: value lines, each of FIELDS once, nothing else."""
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise layout.LayoutError(f"{name}: no front matter")
    f = {}
    for line in m.group(1).split("\n"):
        kv = re.fullmatch(r"([a-z_]+): (.*)", line)
        if not kv:
            raise layout.LayoutError(f"{name}: not a front-matter line: {line!r}")
        if kv.group(1) in f:
            raise layout.LayoutError(f"{name}: {kv.group(1)} is repeated")
        if kv.group(1) not in FIELDS + HERO_FIELDS:
            raise layout.LayoutError(f"{name}: unknown key {kv.group(1)}")
        f[kv.group(1)] = kv.group(2)
    for k in FIELDS:
        if not f.get(k):
            raise layout.LayoutError(f"{name}: {k} is missing")
    check_day(name, "updated", f["updated"])
    if len(f["hint"]) > 140:
        raise layout.LayoutError(f"{name}: the hint is over 140 characters")
    slug = pathlib.PurePosixPath(name).stem
    if set(f) & set(HERO_FIELDS):   # the hero: art and alt together, the art at the page's own path, a caption only with art
        if not (f.get("hero_image") and f.get("hero_alt")):
            raise layout.LayoutError(f"{name}: hero_image and hero_alt go together")
        if f["hero_image"] != f"/img/hero/docs-{slug}.webp":
            raise layout.LayoutError(f"{name}: hero_image must be /img/hero/docs-{slug}.webp")
        if len(f["hero_alt"]) > 160 or len(f.get("hero_caption", "")) > 120:
            raise layout.LayoutError(f"{name}: hero_alt is at most 160 characters and hero_caption at most 120")
    return f, text[m.end():].strip()


def check_day(name, key, value):
    try:
        if not DATE.fullmatch(value):
            raise ValueError
        datetime.date.fromisoformat(value)   # 2026-13-45 and 2026-02-30 are no day (maint-review on #505)
    except ValueError:
        raise layout.LayoutError(f"{name}: {key} must be a date, like 2026-11-19") from None


def kb_front_matter(name, text):
    """(fields, body) from a KB page (site-kit#746): each of KB_FIELDS once, KB_OPTIONAL allowed, nothing else; topics a
    [a, b] list of slugs, sources a list of "  - x" lines, reviewed a date and the summary up to 200 characters."""
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise layout.LayoutError(f"{name}: no front matter")
    f, last = {}, None
    for line in m.group(1).split("\n"):
        item = re.fullmatch(r"  - (\S.*)", line)
        if item and last == "sources":
            f["sources"].append(item.group(1))
            continue
        kv = re.fullmatch(r"([a-z_]+):(?: (.*))?", line)
        if not kv:
            raise layout.LayoutError(f"{name}: not a front-matter line: {line!r}")
        k, v = kv.group(1), (kv.group(2) or "").strip()
        if k in f:
            raise layout.LayoutError(f"{name}: {k} is repeated")
        if k not in KB_FIELDS + KB_OPTIONAL:
            raise layout.LayoutError(f"{name}: unknown key {k}")
        if k == "sources":
            if v:
                raise layout.LayoutError(f'{name}: sources is a list of "  - x" lines')
            v = []
        elif k == "topics":
            t = re.fullmatch(r"\[(.*)\]", v)
            v = [x.strip() for x in t.group(1).split(",")] if t else []
            if not (v and all(SLUG.fullmatch(x) for x in v)):
                raise layout.LayoutError(f"{name}: topics is a list of slugs, like [memory, notes]")
        f[k], last = v, k
    for k in KB_FIELDS:
        if not f.get(k):
            raise layout.LayoutError(f"{name}: {k} is missing")
    check_day(name, "reviewed", f["reviewed"])
    if len(f["summary"]) > 200:
        raise layout.LayoutError(f"{name}: the summary is over 200 characters")
    return f, text[m.end():].strip()


def source_problem(src):
    """Why a config's "source" is refused, or None: the one definition docs_sync.py checks too, before any call. The path
    is plain (no "#", "?", "..", a leading "/" or anything that would end a URL's path and lose the pinned commit)."""
    if not (isinstance(src, dict) and set(src) == {"repo", "path", "commit"} and isinstance(src["repo"], str)
            and REPO.fullmatch(src["repo"]) and isinstance(src["commit"], str) and COMMIT.fullmatch(src["commit"])
            and isinstance(src["path"], str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}", src["path"])
            and ".." not in src["path"].split("/")):
        return 'source must be {"repo": owner/name, "path": a plain folder path, "commit": a full 40-hex commit}'
    return None


def no_links(root):
    """Refuse a symlink at .sitekit/, .sitekit/docs.json or .sitekit/docs.lock (maint-review on site-kit#506), at data/,
    data/docs/ or any file in it: the config, the lock and the docs are read and written only inside the site."""
    root = pathlib.Path(root)
    folder = root / DIR
    for p in ((root / CONFIG).parent, root / CONFIG, root / LOCK, folder.parent, folder, *(folder.iterdir() if folder.is_dir() and not folder.is_symlink() else ())):
        if p.is_symlink():
            raise layout.LayoutError(f"{p.relative_to(root)} is a symlink: the docs live only in the site's own {DIR}/")


def load(root, origin=""):
    """{"config", "features", "docs"}, or None for a site with no .sitekit/docs.json. Every refusal, before anything is
    written: a config, lock or registry that is wrong, a file that differs from the lock, a doc whose shelf is not in the
    config or whose covers is not in the registry, and any Markdown that render() refuses."""
    root = pathlib.Path(root)
    if (root / CONFIG).is_dir() and not (root / CONFIG).is_symlink():   # never read as "no docs" (maint-review on site-kit#507)
        raise layout.LayoutError(f"{CONFIG} is a folder: the docs config is a file")
    if not (root / CONFIG).is_file() and not (root / CONFIG).is_symlink():
        return None
    no_links(root)   # before the config is read: a link, even a dangling one, is refused
    cfg = strict(CONFIG, (root / CONFIG).read_text(encoding="utf-8"))
    src, shelves = cfg.get("source"), cfg.get("shelves")
    if source_problem(src):
        raise layout.LayoutError(f"{CONFIG}: {source_problem(src)}")
    kb = "format" in cfg   # site-kit#746
    if kb and (cfg["format"] != "kb" or set(cfg) - {"skip"} != KB_CONFIG):
        raise layout.LayoutError(f'{CONFIG}: "format": "kb" goes with "shelf_by_topic": [{{"topic", "shelf"}}], "default_shelf" '
                                 'and an optional "skip": [slug]')
    if not (isinstance(cfg.get("title"), str) and cfg["title"].strip()
            and isinstance(shelves, list) and shelves and (kb or set(cfg) == {"source", "title", "shelves"})):
        raise layout.LayoutError(f'{CONFIG} must be {{"source": {{"repo", "path", "commit": 40 hex}}, "title", "shelves": [...]}}')
    keys = []
    for s in shelves:
        if not (isinstance(s, dict) and set(s) == {"key", "title"} and KEY.fullmatch(str(s["key"])) and isinstance(s["title"], str)
                and s["title"].strip()) or s["key"] in keys:
            raise layout.LayoutError(f'{CONFIG}: each shelf is {{"key": a slug, "title": text}}, each key once')
        keys.append(s["key"])
    if kb:
        rules, skip = cfg["shelf_by_topic"], cfg.get("skip", [])
        if not (isinstance(rules, list) and all(isinstance(r, dict) and set(r) == {"topic", "shelf"} and isinstance(r["topic"], str)
                                                and SLUG.fullmatch(r["topic"]) and r["shelf"] in keys for r in rules)
                and cfg["default_shelf"] in keys):
            raise layout.LayoutError(f'{CONFIG}: each of shelf_by_topic is {{"topic": a slug, "shelf": a shelf key}}, and '
                                     'default_shelf is a shelf key')
        if not (isinstance(skip, list) and all(isinstance(x, str) and SLUG.fullmatch(x) for x in skip) and len(set(skip)) == len(skip)):
            raise layout.LayoutError(f"{CONFIG}: skip is a list of page slugs, each once")
    if not (root / LOCK).is_file():
        raise layout.LayoutError(f"{CONFIG} names docs, but {LOCK} is missing: run scripts/docs_sync.py sync")
    lock = strict(LOCK, (root / LOCK).read_text(encoding="utf-8"))
    if {k: lock.get(k) for k in ("repo", "path", "commit")} != src or not isinstance(lock.get("files"), dict):
        raise layout.LayoutError(f"{LOCK} is for another source or commit than {CONFIG}: run scripts/docs_sync.py sync")
    folder = root / DIR
    on_disk = sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []
    if on_disk != sorted(lock["files"]):
        raise layout.LayoutError(f"{DIR} holds other files than {LOCK} lists: run scripts/docs_sync.py sync")
    for name, digest in lock["files"].items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
            raise layout.LayoutError(f"{DIR}/{name} differs from {LOCK}: docs are changed in the product's repo, then synced")
    if kb:
        reg = None
        for x in skip:
            if f"{x}.md" not in lock["files"]:
                raise layout.LayoutError(f"{CONFIG}: skip names {x}, which is not a page in {DIR}")
    elif "features.json" not in lock["files"]:
        raise layout.LayoutError(f"{DIR}/features.json, the product's feature registry, is missing")
    else:
        reg = strict(f"{DIR}/features.json", (folder / "features.json").read_text(encoding="utf-8")).get("features")
        if not (isinstance(reg, dict) and reg and all(KEY.fullmatch(k) and isinstance(v, str) and v.strip() for k, v in reg.items())):
            raise layout.LayoutError(f'{DIR}/features.json must be {{"features": {{feature id: what it is}}}}')
    docs, pages = [], {}
    for name in sorted(n for n in lock["files"] if n.endswith(".md")):
        slug = name[:-3]
        if not SLUG.fullmatch(slug):
            raise layout.LayoutError(f"{DIR}/{name}: the file name is not a slug")
        if kb:
            if slug not in skip:
                f, body = kb_front_matter(f"{DIR}/{name}", (folder / name).read_text(encoding="utf-8"))
                if f["page_level"] == "public":
                    pages[slug] = (name, f, body)
            continue
        f, body = front_matter(f"{DIR}/{name}", (folder / name).read_text(encoding="utf-8"))
        if f["shelf"] not in keys:
            raise layout.LayoutError(f"{DIR}/{name}: shelf {f['shelf']} is not one of {CONFIG}'s shelves")
        if f["covers"] not in reg:
            raise layout.LayoutError(f"{DIR}/{name}: covers {f['covers']} is not a feature in features.json")
        docs.append({"slug": slug, **{k: f[k] for k in ("title", "shelf", "hint", "covers", "updated")},
                     "hero": {k[5:]: f[k] for k in HERO_FIELDS if k in f} or None,
                     "html": render(f"{DIR}/{name}", body), "text": words(body)})
    kb_links = {"docs": set(pages), "skip": set(skip)} if kb else None
    for slug, (name, f, body) in pages.items():
        first, _, rest = body.partition("\n")
        if first.rstrip() == f"# {f['title']}":
            body = rest.strip()
        shelf = next((r["shelf"] for r in rules if r["topic"] in f["topics"]), cfg["default_shelf"])
        docs.append({"slug": slug, "title": f["title"], "shelf": shelf, "hint": f["summary"], "covers": f.get("covers"),
                     "updated": f["reviewed"], "hero": None, "html": render(f"{DIR}/{name}", body, kb_links),
                     "text": words(body, kb=True)})
    onto = None
    if ontology.FILE in lock["files"]:   # site-kit#757: the KB's ontology, its page made from it, its code_refs checked at sync
        if not kb:
            raise layout.LayoutError(f"{DIR}/{ontology.FILE}: only a KB source carries an ontology")
        raw = (folder / ontology.FILE).read_text(encoding="utf-8")
        onto = ontology.check(strict(f"{DIR}/{ontology.FILE}", raw))
        if ontology.owner_problem(onto, src["repo"]):
            raise layout.LayoutError(f"{DIR}/{ontology.owner_problem(onto, src['repo'])}")
        if ontology.lock_problem(onto, lock.get("code_refs")):
            raise layout.LayoutError(f"{LOCK}: {ontology.lock_problem(onto, lock.get('code_refs'))}")
        p = onto["page"]
        if p["slug"] in pages or f"{p['slug']}.md" in lock["files"]:
            raise layout.LayoutError(f"{DIR}/{ontology.FILE}: the page {p['slug']} is made from the ontology, so no page file may have that name")
        shelf = next((r["shelf"] for r in rules if r["topic"] in p["topics"]), cfg["default_shelf"])
        docs.append({"slug": p["slug"], "title": p["title"], "shelf": shelf, "hint": p["summary"], "covers": None,
                     "updated": onto["updated"], "hero": None, "html": ontology.html(onto), "text": ontology.words(onto)})
        onto = {"data": onto, "raw": raw}
    if not docs:
        raise layout.LayoutError(f"{DIR} has no docs")
    anchor(docs, origin)
    return {"config": cfg, "features": reg, "docs": docs, "ontology": onto}


INLINE = re.compile(r"`([^`]+)`|\[([^\]]+)\]\(([^)]+)\)|\*\*(.+?)\*\*|\*(.+?)\*")   # no _em_: it would catch snake_case


def href(name, url, kb=None):
    """The link target, escaped, when it is http, https, mailto or this site's own path; anything else stops the build. A
    backslash, a space or a control character anywhere is refused first: browsers read "/\\" as "//" (another host). In a KB
    source (`kb`: the rendered and the skipped slugs), a sibling x.md is /docs/x/ when x is rendered, and None (no link) when
    x is skipped."""
    if re.search(r"[\\\s\x00-\x1f\x7f]", url):
        raise layout.LayoutError(f"{name}: the link {url!r} holds a backslash, a space or a control character")
    sib = SIBLING.fullmatch(url) if kb else None
    if sib and sib.group(1) in kb["docs"]:
        return serialize.escape(f"{INDEX}{sib.group(1)}/{sib.group(2) or ''}")
    if sib and sib.group(1) in kb["skip"]:
        return None
    if sib:
        raise layout.LayoutError(f"{name}: the link {url!r} is to a page that is not a public doc here")
    if (url.startswith("/") and not url.startswith("//")) or url.startswith("#") or re.match(r"(?i)(https?://|mailto:)", url):
        return serialize.escape(url)
    raise layout.LayoutError(f"{name}: the link {url!r} is not http, https, mailto or one of this site's own paths")


def inline(name, text, links=True, kb=None):
    """One run of text: every character escaped, with code, links, strong and em made from the Markdown around them."""
    out, at = [], 0
    for m in INLINE.finditer(text):
        out.append(serialize.escape(text[at:m.start()]))
        code, label, url, strong, em = m.groups()
        if code is not None:
            out.append(f"<code>{serialize.escape(code)}</code>")
        elif label is not None and links:
            target = href(name, url, kb)
            out.append(inline(name, label, links=False) if target is None
                       else f'<a href="{target}">{inline(name, label, links=False)}</a>')
        elif label is not None:
            out.append(serialize.escape(m.group(0)))
        elif strong is not None:
            out.append(f"<strong>{inline(name, strong, links, kb)}</strong>")
        else:
            out.append(f"<em>{inline(name, em, links, kb)}</em>")
        at = m.end()
    out.append(serialize.escape(text[at:]))
    return "".join(out)


def kb_blocks(name, body):
    """A KB page's blocks (site-kit#746): text split on blank lines, and each ``` fence whole, as (its indent, its code with
    that indent taken off), blank lines inside it kept. A fence with no closing ``` stops the build."""
    blocks, para, lines, i = [], [], body.strip().split("\n"), 0
    while i < len(lines):
        fence = FENCE.fullmatch(lines[i].rstrip())
        if (fence or not lines[i].strip()) and para:
            blocks.append("\n".join(para))
            para = []
        if fence:
            indent, code = len(fence.group(1)), []
            i += 1
            while i < len(lines) and lines[i].strip() != "```":
                code.append(re.sub(rf"\A {{0,{indent}}}", "", lines[i]))
                i += 1
            if i == len(lines):
                raise layout.LayoutError(f"{name}: a ``` fence is not closed")
            blocks.append((indent, "\n".join(code)))
        elif lines[i].strip():
            para.append(lines[i])
        i += 1
    return blocks + (["\n".join(para)] if para else [])


def table(name, lines, kb):
    """A simple pipe table (site-kit#746): a header row, a --- row and body rows, each cell escaped with the inline marks."""
    rows = [ln.strip() for ln in lines]
    if len(rows) < 2 or not TABLE_RULE.fullmatch(rows[1]) or not all(len(r) > 1 and r[0] == r[-1] == "|" for r in rows):
        raise layout.LayoutError(f"{name}: a table is a | header |, a |---| row and | body | rows, each a line of its own")
    cells = [[c.strip() for c in r[1:-1].split("|")] for r in rows]
    if any(len(c) != len(cells[0]) for c in cells):
        raise layout.LayoutError(f"{name}: each row of a table has as many cells as its header")
    row = lambda c, tag: "<tr>" + "".join(f"<{tag}>{inline(name, x, kb=kb)}</{tag}>" for x in c) + "</tr>"   # noqa: E731
    return (f'<figure class="wp-block-table"><table><thead>{row(cells[0], "th")}</thead>'
            f'<tbody>{"".join(row(c, "td") for c in cells[2:])}</tbody></table></figure>')


def render(name, body, kb=None):
    """The doc's Markdown as HTML: blocks split on blank lines; ## and ### headings; - and 1. lists (a line that does not
    start an item continues the one before); every other block a paragraph. No raw HTML: it is text like any other. In a
    KB source (`kb`, site-kit#746), sibling links, pipe tables and ``` fences too: a fence indented under a list item goes
    inside it, and a list of the same kind right after the fence goes on (its numbers too)."""
    out, attached = [], False   # a list stays [kind, [item html]] until the end, so a fence can go inside its last item
    for block in (kb_blocks(name, body) if kb else re.split(r"\n\s*\n", body.strip())):
        if isinstance(block, tuple):
            indent, code = block
            pre = f'<pre class="wp-block-code"><code>{serialize.escape(code)}</code></pre>'
            attached = bool(indent and out and isinstance(out[-1], list))
            if attached:
                out[-1][1][-1] += pre
            else:
                out.append(pre)
            continue
        goes_on, attached = attached, False
        lines = [ln.rstrip() for ln in block.split("\n")]
        fig = FIGURE.fullmatch(lines[0]) if len(lines) == 1 else None
        if fig:   # site-kit#516: a figure, alt required; build.py puts the file's width and height on it
            alt, src, cap = fig.group(1).strip(), fig.group(2), (fig.group(3) or "").strip()
            if not alt or len(alt) > 160 or len(cap) > 120:
                raise layout.LayoutError(f"{name}: a figure needs alt text of up to 160 characters, and a caption of up to 120")
            e = serialize.escape
            # loading="lazy" after alt: build.py's sizer matches '<img src="..." alt="' (hero art stays eager)
            out.append(f'<figure class="wp-block-image doc-figure"><img src="{src}" alt="{e(alt)}" loading="lazy"/>'
                       + (f'<figcaption class="wp-element-caption">{e(cap)}</figcaption>' if cap else "") + "</figure>")
            continue
        if lines[0].startswith("!["):
            raise layout.LayoutError(f"{name}: a figure is a line of its own: ![alt](/docs-img/<name>.webp \"caption\"), WebP under /docs-img/")
        if kb and lines[0].startswith("|"):
            out.append(table(name, lines, kb))
            continue
        h = re.fullmatch(r"(#{2,3}) (.+)", lines[0])
        if h and len(lines) == 1:
            out.append(f"<h{len(h.group(1))}>{inline(name, h.group(2), kb=kb)}</h{len(h.group(1))}>")
            continue
        kind = "ul" if re.match(r"- ", lines[0]) else "ol" if re.match(r"\d+\. ", lines[0]) else None
        if kind:
            items = []
            for ln in lines:
                m = re.match(r"- (.*)" if kind == "ul" else r"\d+\. (.*)", ln)
                if m:
                    items.append(m.group(1))
                else:
                    items[-1] += " " + ln.strip()
            items = [inline(name, i, kb=kb) for i in items]
            if goes_on and out[-1][0] == kind:
                out[-1][1].extend(items)
            else:
                out.append([kind, items])
            continue
        if re.match(r"#", lines[0]):
            raise layout.LayoutError(f"{name}: only ## and ### headings, each a block of its own (the page's title is its #)")
        out.append(f"<p>{inline(name, ' '.join(ln.strip() for ln in lines), kb=kb)}</p>")
    return "".join(x if isinstance(x, str) else f"<{x[0]}>" + "".join(f"<li>{i}</li>" for i in x[1]) + f"</{x[0]}>" for x in out)


def section_id(text):
    """A heading's id as GitHub makes it from the heading's words: lower case, each space a hyphen, and only letters,
    marks, numbers, _ and - kept. "section" for a heading with none of those (GitHub gives it no id)."""
    kept = (c for c in text.strip().lower() if c in " -" or unicodedata.category(c)[0] in "LMN" or unicodedata.category(c) == "Pc")
    return "".join(kept).replace(" ", "-") or "section"


def free_id(base, taken):
    """`base`, or base-1, base-2... when it is taken, as GitHub numbers a heading said twice; the result is then taken."""
    got, n = base, 0
    while got in taken:
        n += 1
        got = f"{base}-{n}"
    taken.add(got)
    return got


def aim(link, page, origin):
    """The page and the section a link on `page` goes to: its own site's address and any query dropped, the path ending
    in a slash. The page is None for a link to another site."""
    path, _, section = link.partition("#")
    path = path.partition("?")[0]
    if origin and (path == origin or path.startswith(origin + "/")):
        path = path[len(origin):] or "/"
    if re.match(r"(?i)[a-z][a-z0-9+.-]*:|//", path):
        return None, section
    return page if not path else path if path.endswith("/") else f"{path}/", section


def anchor(docs, origin=""):
    """Each ## and ### of each doc gets its id (site-kit#833), so a link to a section lands on it. A heading whose words
    give an id the page has already (its main, its hero) takes the next free number, and the docs' links to it follow."""
    moved = {}
    for d in docs:
        github, page = set(), {"main", f"doc-{d['slug']}"}

        def tag(m):
            base = section_id(html.unescape(re.sub(r"<[^>]+>", "", m.group(2))))
            said, got = free_id(base, github), free_id(base, page)
            if said != got:
                moved[(url(d), said)] = got
            return f'<{m.group(1)} id="{got}">{m.group(2)}</{m.group(1)}>'
        if 'class="wp-block-heading"' not in d["html"]:   # the ontology's page names its own
            d["html"] = HEADING.sub(tag, d["html"])
    for d in docs if moved else []:
        d["html"] = re.sub(r'<a href="([^"#]*)#([^"]+)">', lambda m: '<a href="{}#{}">'.format(
            m.group(1), moved.get(aim(f"{m.group(1)}#{m.group(2)}", url(d), origin), m.group(2))), d["html"])


class Page(html.parser.HTMLParser):
    """A finished page's ids, its links, and which of those links are in a doc's own article."""

    def __init__(self, text):
        super().__init__()
        self.ids, self.links, self.depth = collections.Counter(), [], 0
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids[a["id"]] += 1
        if tag == "article":
            self.depth += 1 if self.depth or "doc" in (a.get("class") or "").split() else 0
        if tag == "a" and a.get("href"):
            self.links.append((a["href"], bool(self.depth)))

    def handle_endtag(self, tag):
        if tag == "article" and self.depth:
            self.depth -= 1


def section_problems(lib, pages, origin):
    """What is wrong with the sections of the finished `pages` ({path: html}), as sentences (site-kit#833): a link, from a
    doc or from any other page, to a section a help page doesn't have, and a doc's heading id that something else on its
    page uses too. "#" and "#top" are the page's top in every browser."""
    if not lib:
        return []
    help_pages = {path: Page(pages[path]) for path in [INDEX, *(url(d) for d in lib["docs"])] if path in pages}
    found = []
    for d in lib["docs"]:
        for got in re.findall(r'<h[23] id="([^"]+)">', d["html"]):
            if url(d) in help_pages and help_pages[url(d)].ids[html.unescape(got)] > 1:
                found.append(f"{url(d)}: the heading id {got} is used twice on the page; reword the heading")
    for path, text in pages.items():
        for link, in_doc in (help_pages.get(path) or Page(text)).links:
            target, section = aim(link, path if in_doc else None, origin)
            if target in help_pages and section and section != "top" and urllib.parse.unquote(section) not in help_pages[target].ids:
                found.append(f"{path}: the link {link} names a section that is not on {target}")
    return found


def described(hint):
    """The page's description: the hint, or, for a kb summary over the 170 characters a page description holds, the hint
    cut at the last space that leaves room for an ellipsis. The page itself still shows the whole hint."""
    if len(hint) <= 170:
        return hint
    return hint[:169].rsplit(" ", 1)[0].rstrip(" ,;:") + "\u2026"


def words(body, kb=False):
    """The doc's plain words for search: the Markdown's marks and link targets dropped (a KB table's pipes too)."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", body)
    return re.sub(r"\s+", " ", re.sub(r"[#*_`>|-]" if kb else r"[#*_`>-]", " ", text)).strip()


def url(d):
    return f"{INDEX}{d['slug']}/"


def hero(d):
    """A doc's hero (site-kit#516, #519): the kit's own hero block, its title and hint over the art, so a docs page opens as
    every family page does. [] for a doc with no hero_image, which renders exactly as before."""
    if not d.get("hero"):
        return []
    props = {"heading": d["title"], "lead": d["hint"], "image": {"src": d["hero"]["image"], "alt": d["hero"]["alt"]}}
    if d["hero"].get("caption"):
        props["caption"] = d["hero"]["caption"]
    return [{"id": f"doc-{d['slug']}", "block": "hero@1", "props": props}]


def with_pages(record, lib):
    """The record with /docs/ (unless it has one) and a page per doc, in no menu, each described by its hint."""
    if not lib:
        return record
    pages = list(record["pages"])
    if not any(isinstance(p, dict) and p.get("path") == INDEX for p in pages):
        pages.append({"path": INDEX, "type": "page", "title": lib["config"]["title"], "menu": "none", "sections": [],
                      "description": f"{lib['config']['title']}: every doc, by shelf, with a search."})
    pages += [{"path": url(d), "type": "page", "title": d["title"], "description": described(d["hint"]), "menu": "none", "sections": hero(d)}
              for d in lib["docs"]]
    return {**record, "pages": pages}


def main(lib):
    """{page path: the HTML the docs add to that page's main}: /docs/'s search and shelves, and each doc's article."""
    if not lib:
        return {}
    e, out = serialize.escape, {}
    shelf_title = {s["key"]: s["title"] for s in lib["config"]["shelves"]}
    for d in lib["docs"]:
        # Under the title, the way back (the library, then the doc's own shelf) and when it was updated, small; what it
        # covers stays in /docs/index.json for the search, as the hint says it on /docs/ (the designer on site-kit#485).
        day = datetime.date.fromisoformat(d["updated"])
        out[url(d)] = (f'<article class="wp-block-group doc"><p class="doc-meta"><a href="{INDEX}">{e(lib["config"]["title"])}</a> / '
                       f'<a href="{INDEX}#shelf-{e(d["shelf"])}">{e(shelf_title[d["shelf"]])}</a> · '
                       f'Updated {day.day} {MONTHS[day.month - 1]} {day.year}</p>{d["html"]}'
                       f'<p><a href="{INDEX}">All the docs</a></p></article>')
    shelves = []
    for s in lib["config"]["shelves"]:
        # Each doc a card, in the site's own services cards (blocks.css and the look's rules), so /docs/ reads as the site.
        listed = "".join(f'<div class="wp-block-column" data-doc="{e(d["slug"])}"><h3 class="wp-block-heading"><a href="{url(d)}">{e(d["title"])}</a></h3>'
                         f'<p class="doc-hint">{e(d["hint"])}</p></div>'
                         for d in lib["docs"] if d["shelf"] == s["key"])
        if listed:
            shelves.append(f'<section class="wp-block-group docs-shelf services" id="shelf-{e(s["key"])}"><h2 class="wp-block-heading">{e(s["title"])}</h2>'
                           f'<div class="wp-block-columns docs-list">{listed}</div></section>')
    out[INDEX] = ('<div class="wp-block-group docs-search-band"><form class="docs-search" role="search" hidden>'
                  '<label for="docs-q">Search the docs</label><input id="docs-q" type="search" autocomplete="off" placeholder="Try a word, like key or delete">'
                  '<p class="docs-count" aria-live="polite"></p></form></div>'
                  f'<script src="/{SEARCH_JS}" defer></script>\n' + "\n".join(shelves))
    return out


# The search script and the stylesheet below are served to every reader, so their comments name no issue (site-kit#735).
# Their history: the library site-kit#485, the column fix site-kit#761, figures site-kit#554 and key-site#39, the hero rule
# site-kit#569, long code names key-site#57, KB tables site-kit#746.
SEARCH = """// The docs library's search: same origin, no third party, no cookies. With no script the form stays hidden
// and /docs/ lists every doc; with it, each typed word must be in a doc's title, hint or words for the doc to stay listed.
(function () {
  var form = document.querySelector(".docs-search"), q = document.getElementById("docs-q");
  if (!form || !q || !window.fetch) return;
  fetch("/docs/index.json").then(function (r) { return r.json(); }).then(function (index) {
    var text = {};
    index.docs.forEach(function (d) { text[d.slug] = (d.title + " " + d.hint + " " + d.words).toLowerCase(); });
    form.hidden = false;
    q.addEventListener("input", function () {
      var terms = q.value.toLowerCase().split(/\\s+/).filter(Boolean), shown = 0;
      document.querySelectorAll("[data-doc]").forEach(function (el) {
        var hit = terms.every(function (t) { return (text[el.getAttribute("data-doc")] || "").indexOf(t) >= 0; });
        el.hidden = !hit; if (hit) shown++;
      });
      document.querySelectorAll(".docs-shelf").forEach(function (s) { s.hidden = !s.querySelector("[data-doc]:not([hidden])"); });
      form.querySelector(".docs-count").textContent = terms.length ? shown + (shown === 1 ? " doc" : " docs") + " found" : "";
    });
  });
})();
"""


STYLE = '/* The docs library: the search in the content column, each hint under its title, quieter. Linked only\n   from the docs pages, so every other page, and every site with no docs, is unchanged. */\n.docs-search label { display: block; font-weight: 700; margin-bottom: .35rem; }\n.docs-search input { width: 100%; max-width: 32rem; font: inherit; padding: .5rem .75rem; border: 2px solid var(--st-ink); border-radius: .25rem; background: var(--st-ground); color: var(--st-ink); }\n.docs-search input:focus-visible { outline: 3px solid var(--st-accent); outline-offset: 2px; }\n.docs-search-band { padding-bottom: .5rem; }\n.docs-list { display: grid; grid-template-columns: repeat(auto-fill, minmax(16rem, 1fr)); }\n.docs-list [data-doc][hidden] { display: none; }\n.docs-list h3 { font-size: 1.15rem; }\n.docs-list [data-doc] { position: relative; }\n.docs-list h3 a { text-decoration: none; }\n.docs-list h3 a:hover, .docs-list h3 a:focus-visible { text-decoration: underline; }\n.docs-list h3 a::after { content: \"\"; position: absolute; inset: 0; }\n/* A doc is a group, and a group centres its content by padding each side half the window\'s spare width (blocks.css). A\n   max-width on top of that padding left a 480px column hugging the left at 1280 and 0px at 1900, so the\n   doc keeps the full width and centres a 42rem reading column with the same padding. */\n.doc { max-width: none; padding-inline: max(1rem, calc((100% - 42rem) / 2)); }\n.doc-hint, .doc-meta, .docs-count { color: var(--st-muted); }\n.doc-meta { font-size: .875rem; margin-top: -1rem; }\n/* The figures of a doc: a caption reads as a caption, under its figure with room\n   before the next step. A hero with art follows the kit rule in render.py. */\n.doc figure { margin: 1.5rem 0 1.75rem; }\n.doc figcaption { margin-top: .5rem; font-size: .85rem; font-style: italic; color: var(--st-muted); text-align: center; }\n/* A long name in inline code (a scoped package, a path) wraps inside its card instead of running past it on a phone. */\n.doc code { overflow-wrap: anywhere; }\n'


KB_STYLE = ('/* A KB source\'s tables and code blocks, only in a site whose docs are a KB: a wide table scrolls on its own\n'
            '   on a phone, never the page, and code wraps. */\n'
            '.doc .wp-block-table { overflow-x: auto; margin: 1.5rem 0; }\n'
            '.doc table { border-collapse: collapse; width: 100%; }\n'
            '.doc th, .doc td { text-align: left; vertical-align: top; padding: .5rem .75rem; border-bottom: 1px solid var(--st-muted); }\n'
            '.doc pre { overflow-x: auto; margin: 0 0 1em; padding: .75rem 1rem; border: 1px solid var(--st-muted); border-radius: .25rem; }\n'
            '.doc li pre { margin: .75rem 0; }\n'
            '/* A long command wraps inside its box instead of hiding its end past the edge; copying it still gives one line. */\n'
            '.doc pre code { white-space: pre-wrap; overflow-wrap: anywhere; }\n')


def head(lib, path):
    """The <link> to the docs' own stylesheet, on /docs/ and each doc's page only."""
    if not lib or not (path == INDEX or any(path == url(d) for d in lib["docs"])):
        return []
    return [f'<link rel="stylesheet" href="/{DOCS_CSS}">']


def ink_links(scope):
    """site-kit#530: in a look whose accent is under 4.5:1 where the docs sit (Key's golden-age gold on cream, 1.84:1), a doc's
    links (its breadcrumb, "All the docs", its own) take the ink with the accent as their underline, and the index's titles
    the ink. `scope` is "" for the base look, or that look's html[data-variant="<key>"]."""
    at = f"{scope} " if scope else ""
    return (f"{at}.doc a:not(.wp-block-button__link) {{ color: var(--st-ink); text-decoration: underline; text-decoration-color: var(--st-accent); "
            f"text-decoration-thickness: 2px; text-underline-offset: 4px; }}\n{at}.docs-list a {{ color: var(--st-ink); }}\n")


def files(lib, made, ink_scopes=()):
    """{site path: text}: /docs/index.json, the search script, the docs' stylesheet (with ink_links for each look in
    `ink_scopes`), and each doc's twin at /docs/<slug>.md from `made`."""
    if not lib:
        return {}
    index = {"title": lib["config"]["title"], "commit": lib["config"]["source"]["commit"],
             "shelves": lib["config"]["shelves"],
             "docs": [{k: d[k] for k in ("slug", "title", "shelf", "hint", "covers", "updated") if d[k] is not None}
                      | {"url": url(d), "words": d["text"]} for d in lib["docs"]]}
    kb_style = (KB_STYLE if lib["config"].get("format") == "kb" else "") + (ontology.STYLE if lib.get("ontology") else "")
    out = {INDEX_JSON: json.dumps(index, ensure_ascii=False, indent=1) + "\n", SEARCH_JS: SEARCH,
           DOCS_CSS: STYLE + kb_style + "".join(ink_links(s) for s in ink_scopes)}
    if lib.get("ontology"):
        out[ontology.FILE] = lib["ontology"]["raw"]   # served byte for byte at /ontology.json, as synced
    out.update({f"docs/{d['slug']}.md": made[f"docs/{d['slug']}/index.md"] for d in lib["docs"] if f"docs/{d['slug']}/index.md" in made})
    return out
