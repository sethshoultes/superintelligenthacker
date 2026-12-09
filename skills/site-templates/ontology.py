"""Site templates: a KB's ontology (site-kit#757, sethshoultes/ai-with-me-dev#270). A KB source may carry ontology.json beside
its pages: the product's kinds of thing, each with its status, its code names, its relations and the code that makes it
real. It is the one source agents ground on; the people's page is made from it here, never written by hand.

  {"version", "updated": a day, "page": {"slug", "title", "summary", "topics": [slug]},
   "groups": [{"id", "name", "row", "col"}],
   "things": [{"id", "name", "group", "definition", "status", "aliases": [..], "relations": [{"type", "target"}],
               "code_refs": ["owner/repo:path"]}]}

docs_sync.py checks each code_ref exists at its repo's default-branch tip and locks the sha it checked; the build and
site_check refuse a ref missing from that lock. The lock records what the syncer's gh saw: it guards against drift (a ref
nobody checked), not against a forged lock. The build serves the file byte for byte at /ontology.json, and makes the
page: a map of the groups (each one's things, an arrow for each group's relations to another) and a section per thing.
Everything read from the file is escaped. Standard library only.
"""
import datetime
import re

import layout
import serialize

FILE = "ontology.json"
PATH = "/ontology.json"
STATUSES = ("live", "off", "hidden", "building")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
REL = re.compile(r"[a-z][a-z_]{0,29}\Z")
# owner/repo:path, by GitHub's name rules; no "." or ".." for the repo or any path segment, and no empty segment
REF = re.compile(r"([A-Za-z0-9][A-Za-z0-9-]{0,38})/(?!\.\.?:)([A-Za-z0-9_.-]{1,100}):((?:(?!\.\.?(?:/|\Z))[A-Za-z0-9_@+.-]+/)*(?!\.\.?\Z)[A-Za-z0-9_@+.-]+)\Z")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
THING = {"id", "name", "group", "definition", "status", "aliases", "relations", "code_refs"}
COLS = 3


def _text(where, v, most):
    if not (isinstance(v, str) and v.strip() and len(v) <= most and not re.search(r"[\x00-\x1f\x7f]", v)):
        raise layout.LayoutError(f"{FILE}: {where} must be text of 1 to {most} characters on one line")
    return v


def check(o):
    """The ontology, or LayoutError naming the first thing wrong with it."""
    if not (isinstance(o, dict) and set(o) == {"version", "updated", "page", "groups", "things"}):
        raise layout.LayoutError(f'{FILE} must be {{"version", "updated", "page", "groups", "things"}}')
    _text("version", o["version"], 20)
    try:   # the shape, then a real day: 2026-13-45 is refused here, not by a crash later in the build
        if not (isinstance(o["updated"], str) and DAY.fullmatch(o["updated"])):
            raise ValueError
        datetime.date.fromisoformat(o["updated"])
    except ValueError:
        raise layout.LayoutError(f"{FILE}: updated must be a day, like 2026-12-07") from None
    p = o["page"]
    if not (isinstance(p, dict) and set(p) == {"slug", "title", "summary", "topics"} and isinstance(p["slug"], str)
            and SLUG.fullmatch(p["slug"]) and isinstance(p["topics"], list) and p["topics"]
            and all(isinstance(t, str) and SLUG.fullmatch(t) for t in p["topics"])):
        raise layout.LayoutError(f'{FILE}: page is {{"slug", "title", "summary", "topics": [slug]}}')
    _text("page title", p["title"], 100)
    _text("page summary", p["summary"], 200)
    groups, cells = {}, set()
    if not (isinstance(o["groups"], list) and o["groups"]):
        raise layout.LayoutError(f"{FILE}: groups is a list")
    for g in o["groups"]:
        if not (isinstance(g, dict) and set(g) == {"id", "name", "row", "col"} and isinstance(g["id"], str) and SLUG.fullmatch(g["id"])
                and g["id"] not in groups and type(g["row"]) is int and 0 <= g["row"] < 10 and type(g["col"]) is int and 0 <= g["col"] < COLS
                and (g["row"], g["col"]) not in cells):
            raise layout.LayoutError(f'{FILE}: each group is {{"id": a slug, "name", "row": 0-9, "col": 0-{COLS - 1}}}, each id and cell once')
        _text(f"group {g['id']} name", g["name"], 40)
        groups[g["id"]] = g
        cells.add((g["row"], g["col"]))
    if not (isinstance(o["things"], list) and o["things"]):
        raise layout.LayoutError(f"{FILE}: things is a list")
    ids = set()
    for t in o["things"]:
        if not (isinstance(t, dict) and set(t) == THING and isinstance(t["id"], str) and SLUG.fullmatch(t["id"]) and t["id"] not in ids):
            raise layout.LayoutError(f"{FILE}: each thing is {{{', '.join(sorted(THING))}}}, with an id that is a slug, each once")
        ids.add(t["id"])
    for t in o["things"]:
        w = f"thing {t['id']}"
        _text(f"{w} name", t["name"], 60)
        _text(f"{w} definition", t["definition"], 300)
        if not isinstance(t["group"], str) or t["group"] not in groups:
            raise layout.LayoutError(f"{FILE}: {w} is in group {t['group']}, which is not a group")
        if t["status"] not in STATUSES:
            raise layout.LayoutError(f"{FILE}: {w} status must be one of {', '.join(STATUSES)}")
        if not isinstance(t["aliases"], list):
            raise layout.LayoutError(f"{FILE}: {w} aliases is a list")
        for a in t["aliases"]:
            _text(f"{w} alias", a, 80)
        if not isinstance(t["relations"], list):
            raise layout.LayoutError(f"{FILE}: {w} relations is a list")
        seen = set()
        for r in t["relations"]:
            if not (isinstance(r, dict) and set(r) == {"type", "target"} and isinstance(r["type"], str) and REL.fullmatch(r["type"])):
                raise layout.LayoutError(f'{FILE}: {w}: each relation is {{"type": snake_case, "target": a thing id}}')
            if not isinstance(r["target"], str) or r["target"] not in ids or r["target"] == t["id"] or (r["type"], r["target"]) in seen:
                raise layout.LayoutError(f"{FILE}: {w}: relation {r['type']} {r['target']} is not another thing, or is repeated")
            seen.add((r["type"], r["target"]))
        if not (isinstance(t["code_refs"], list) and len(set(map(str, t["code_refs"]))) == len(t["code_refs"])
                and all(isinstance(c, str) and len(c) <= 300 and REF.fullmatch(c) for c in t["code_refs"])):
            raise layout.LayoutError(f"{FILE}: {w}: code_refs are owner/repo:path, each once, with no . or .. in the path")
    empty = sorted(set(groups) - {t["group"] for t in o["things"]})
    if empty:
        raise layout.LayoutError(f"{FILE}: group {empty[0]} has no things")
    return o


def owner_problem(o, source_repo):
    """Why a code_ref is refused for a KB whose source is `source_repo`, or None: refs name only repos of the KB's own owner,
    so a planted ref can't make the syncer's gh read (or confirm) someone else's private repo."""
    owner = source_repo.split("/")[0].lower()
    other = next((c for c in refs(o) if c.split("/")[0].lower() != owner), None)
    return f"{FILE}: code_ref {other} is not in a repo of {owner}, the KB's own owner" if other else None


def refs(o):
    """Every code_ref in the ontology, sorted."""
    return sorted({c for t in o["things"] for c in t["code_refs"]})


def lock_problem(o, locked):
    """Why the lock's "code_refs" ({ref: the 40-hex sha docs_sync found it at}) doesn't cover the ontology, or None."""
    if not isinstance(locked, dict) or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v) for v in locked.values()):
        return "the lock has no code_refs checked at a commit: run scripts/docs_sync.py sync"
    missing, extra = sorted(set(refs(o)) - set(locked)), sorted(set(locked) - set(refs(o)))
    if missing:
        return f"code_ref {missing[0]} was never checked: run scripts/docs_sync.py sync"
    if extra:
        return f"the lock checked {extra[0]}, which the ontology no longer names: run scripts/docs_sync.py sync"
    return None


def phrase(rel):
    return rel.replace("_", " ")


STATUS_WORD = {"live": "Live", "off": "Built, switched off", "hidden": "Built, hidden", "building": "Being built"}


# The map: each group a box at its row and column, its things listed (a status word after any that isn't live), and one
# line between two neighbouring groups (a row or column apart, or diagonal) whose things relate, labelled with those
# relations and with an arrowhead for each way they run. Groups further apart get no line, so none crosses a box; every
# relation is still in the sections under the map. Drawn in the site's own
# colours by class (the docs stylesheet), so it follows the look and dark mode.
BOX_W, GAP_X, GAP_Y, PAD, HEAD, LINE = 250, 124, 84, 14, 34, 22


def _boxes(o):
    by_group = {g["id"]: [t for t in o["things"] if t["group"] == g["id"]] for g in o["groups"]}
    heights = {gid: HEAD + LINE * len(ts) + PAD for gid, ts in by_group.items()}
    rows = sorted({g["row"] for g in o["groups"]})
    row_h = {r: max(heights[g["id"]] for g in o["groups"] if g["row"] == r) for r in rows}
    y, row_y = PAD, {}
    for r in rows:
        row_y[r] = y
        y += row_h[r] + GAP_Y
    boxes = {g["id"]: (PAD + g["col"] * (BOX_W + GAP_X), row_y[g["row"]], BOX_W, heights[g["id"]]) for g in o["groups"]}
    return boxes, by_group, y - GAP_Y + PAD


def _edge_point(box, toward):
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    t = min(w / 2 / abs(dx) if dx else float("inf"), h / 2 / abs(dy) if dy else float("inf"))
    return cx + dx * t, cy + dy * t


def _line(A, B):
    """The two ends of the line between boxes A and B: straight across the gap for a row or column neighbour (at the middle
    of the span the two boxes share), else from centre to centre, cut at each box's edge."""
    (ax, ay, aw, ah), (bx, by, bw, bh) = A, B
    if ax == bx:   # one above the other
        x = ax + aw / 2
        return (x, ay + ah, x, by) if ay < by else (x, ay, x, by + bh)
    if ay == by:   # side by side: the middle of the height both have
        y = ay + min(ah, bh) / 2
        return (ax + aw, y, bx, y) if ax < bx else (ax, y, bx + bw, y)
    (x1, y1), (x2, y2) = _edge_point(A, (bx + bw / 2, by + bh / 2)), _edge_point(B, (ax + aw / 2, ay + ah / 2))
    return x1, y1, x2, y2


def svg(o):
    e = serialize.escape
    boxes, by_group, height = _boxes(o)
    width = PAD * 2 + COLS * BOX_W + (COLS - 1) * GAP_X
    group_of = {t["id"]: t["group"] for t in o["things"]}
    cell = {g["id"]: (g["row"], g["col"]) for g in o["groups"]}
    edges = {}   # (a, b) in group order: {"types": [...], "ways": {(from, to)}}
    order = [g["id"] for g in o["groups"]]
    for t in o["things"]:
        for r in t["relations"]:
            a, b = t["group"], group_of[r["target"]]
            (ra, ca), (rb, cb) = cell[a], cell[b]
            if a == b or max(abs(ra - rb), abs(ca - cb)) > 1:
                continue
            key = tuple(sorted((a, b), key=order.index))
            edge = edges.setdefault(key, {"types": [], "ways": set()})
            edge["ways"].add((a, b))
            if phrase(r["type"]) not in edge["types"]:
                edge["types"].append(phrase(r["type"]))
    parts = [f'<svg class="onto-map" viewBox="0 0 {width} {height:.0f}" role="img" aria-labelledby="onto-map-title" xmlns="http://www.w3.org/2000/svg">',
             f'<title id="onto-map-title">{e(o["page"]["title"])}: the map</title>',
             '<defs><marker id="onto-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
             '<path class="onto-arrowhead" d="M0 0L10 5L0 10z"/></marker></defs>']
    labels = []
    for (a, b), edge in edges.items():
        types = edge["types"]
        x1, y1, x2, y2 = _line(boxes[a], boxes[b])
        heads = (' marker-end="url(#onto-arrow)"' if (a, b) in edge["ways"] else "") + (' marker-start="url(#onto-arrow)"' if (b, a) in edge["ways"] else "")
        parts.append(f'<line class="onto-edge" x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" y2="{y2:.0f}"{heads}/>')
        said = list(types)   # every relation, one a line: a cut label ("names …") tells a reader nothing
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        wide, top = max(map(len, said)) * 7 + 12, my - 9 * len(said) - 2
        if y1 == y2:   # side by side: the label sits above the line, so the line and its arrowheads stay in sight
            top = my - 18 * len(said) - 10
        labels.append(f'<g class="onto-label"><rect x="{mx - wide / 2:.0f}" y="{top:.0f}" width="{wide:.0f}" height="{18 * len(said) + 4}" rx="4"/>'
                      + "".join(f'<text x="{mx:.0f}" y="{top + 15 + 18 * i:.0f}" text-anchor="middle">{e(w)}</text>' for i, w in enumerate(said)) + "</g>")
    for g in o["groups"]:
        x, y, w, h = boxes[g["id"]]
        parts.append(f'<g class="onto-group"><rect x="{x}" y="{y:.0f}" width="{w}" height="{h}" rx="8"/>'
                     f'<text class="onto-group-name" x="{x + PAD}" y="{y + 23:.0f}">{e(g["name"])}</text>')
        for i, t in enumerate(by_group[g["id"]]):
            tag = "" if t["status"] == "live" else f'<tspan class="onto-status"> · {e(t["status"])}</tspan>'
            parts.append(f'<text class="onto-thing" x="{x + PAD}" y="{y + HEAD + 15 + LINE * i:.0f}">{e(t["name"])}{tag}</text>')
        parts.append("</g>")
    return "".join(parts + labels) + "</svg>"


def html(o):
    """The page's article body: what the page is, the file agents read, the map, then each group's things."""
    e = serialize.escape
    names = {t["id"]: t["name"] for t in o["things"]}
    out = [f'<p>{e(o["page"]["summary"])}</p>',
           f'<p>AI apps and agents read the same map as data, at <a href="{PATH}">{PATH}</a> (version {e(o["version"])}), '
           'and this page is made from that file.</p>',
           '<p class="onto-key">Each part says where it stands: <strong>Live</strong>, <strong>Built, switched off</strong>, '
           '<strong>Built, hidden</strong> or <strong>Being built</strong>. Only Live parts are there for people today.</p>',
           '<figure class="wp-block-image onto-figure"><p class="onto-hint" aria-hidden="true">Swipe sideways to see the whole map.</p>'
           f'<div class="onto-scroll" tabindex="0" role="region" aria-label="The map, which scrolls sideways">{svg(o)}</div>'
           '<figcaption>Each box is a group of parts, and a line says how two groups next to each other connect. Every connection is listed below.</figcaption></figure>']
    for g in o["groups"]:
        out.append(f'<h2 class="wp-block-heading" id="group-{e(g["id"])}">{e(g["name"])}</h2>')
        for t in (t for t in o["things"] if t["group"] == g["id"]):
            out.append(f'<h3 class="wp-block-heading" id="{e(t["id"])}">{e(t["name"])}</h3>'
                       f'<p class="onto-status-line"><span class="onto-tag onto-{t["status"]}">{STATUS_WORD[t["status"]]}</span></p><p>{e(t["definition"])}</p>')
            if t["relations"]:
                out.append("<ul>" + "".join(f'<li>{e(phrase(r["type"]))} <a href="#{e(r["target"])}">{e(names[r["target"]])}</a></li>'
                                            for r in t["relations"]) + "</ul>")
            if t["aliases"]:
                out.append(f'<details class="onto-aliases"><summary>Names in the code</summary><p>{", ".join(f"<code>{e(a)}</code>" for a in t["aliases"])}</p></details>')
    return "".join(out)


def words(o):
    """The page's plain words, for the docs search."""
    return " ".join([o["page"]["summary"]] + [f'{t["name"]} {t["definition"]}' for t in o["things"]])


# Served to every reader in /docs/docs.css, so its comments name no issue (site-kit#735; the page is site-kit#757).
STYLE = ('/* A KB\'s ontology page: the map spans the site\'s content width (the docs column is narrower), scrolls\n'
         '   on its own on a phone, and draws in the look\'s own colours. */\n'
         '.doc .onto-figure { width: min(var(--st-width), calc(100vw - 2rem)); max-width: none;\n'
         '  margin-inline: calc((100% - min(var(--st-width), calc(100vw - 2rem))) / 2); }\n'
         '.onto-scroll { overflow-x: auto; }\n'
         '.onto-scroll:focus-visible { outline: 3px solid var(--st-accent); outline-offset: 2px; }\n'
         '.onto-map { display: block; min-width: 640px; width: 100%; height: auto; font-family: inherit; }\n'
         '.onto-hint { display: none; margin: 0 0 .5rem; font-size: .85rem; color: var(--st-muted); }\n'
         '/* On a phone the map keeps a size its words can be read at (about 13px) and says it scrolls. */\n'
         '@media (max-width: 719px) { .onto-map { min-width: 860px; } .onto-hint { display: block; } }\n'
         '.onto-group rect { fill: var(--st-ground); stroke: var(--st-ink); stroke-width: 1.5; }\n'
         '.onto-group-name { fill: var(--st-ink); font-weight: 700; font-size: 17px; }\n'
         '.onto-thing { fill: var(--st-ink); font-size: 15px; }\n'
         '.onto-status { fill: var(--st-muted); font-style: italic; }\n'
         '.onto-edge { stroke: var(--st-muted); stroke-width: 1.5; }\n'
         '.onto-arrowhead { fill: var(--st-muted); }\n'
         '.onto-label rect { fill: var(--st-ground); }\n'
         '.onto-label text { fill: var(--st-muted); font-size: 13px; }\n'
         '.onto-status-line, .onto-aliases { color: var(--st-muted); font-size: .9rem; }\n'
         '.onto-status-line { margin-top: -.5rem; }\n'
         '/* Live is plain; a part that isn\'t there for people yet wears an outlined tag, so it shows while skimming. */\n'
         '.onto-tag { font-weight: 700; }\n'
         '.onto-off, .onto-hidden, .onto-building { display: inline-block; padding: .05rem .6rem; border: 1.5px solid var(--st-ink); '
         'border-radius: 999px; color: var(--st-ink); font-size: .8rem; letter-spacing: .02em; }\n'
         '.onto-building { border-style: dashed; }\n'
         '.onto-aliases { margin: -.25rem 0 2rem; }\n'
         '.onto-aliases summary { cursor: pointer; }\n'
         '.onto-aliases p { margin: .25rem 0 0; }\n')
