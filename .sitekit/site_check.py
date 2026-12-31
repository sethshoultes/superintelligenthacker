#!/usr/bin/env python3
"""The reuse-first check each site repo runs in CI (site-kit#6, Seth 2026-11-05):

    python3 site_check.py --catalog catalog.json --repo "$GITHUB_REPOSITORY" [--root .]   (--repo is required: the site is the repository's, not the file's)

It fails a site with no SOUL.md (its sections, a link to the style guide, no template placeholder left) or no style guide, and any
feature that is not in the site-kit catalog: a plugin folder, a function (a file under functions/ that exports an onRequest
handler), or a page type. The way out is never to switch the check off: it is a plugin proposal in site-kit, ruled on before any
code. The owner approves it by adding {"ref", "kind", "name"} to that site's "approved" list in site-kit's catalog/sites.json,
bound to that one feature; then the site's .sitekit/features.json lists the feature as site-only with the ref. "existing" covers
only the names in the site's "baseline" in site-kit (what it had when it adopted the rule), so it cannot be used for anything new. A baseline
lists existing FEATURES, not frozen code: the site keeps editing its own mcp.js; what an edit to an existing feature does is the PR
reader's job, not this check's. Another known limit: a site with no page types in the catalog that keeps them in a file other than
data/types.json has them checked only through the file its features.json names.

What the check always does, whatever .sitekit/features.json says: scan functions/ and plugins/ (declared extra directories only
add to that), match a plugin folder against the catalog by a hash of its files (an edited or forked copy fails), and take the
site's name from the repository, not from the file. The catalog, this script and the features file are vendored into the site
(kit-sync) and byte-compared with a pinned site-kit tag in CI, with CODEOWNERS on .sitekit/ and the workflow: that is what makes
the owner's approval binding.

.sitekit/features.json (in the site repo; every key but site_only, post_images and memory_lines is required):
  { "site": "smores", "soul": "SOUL.md", "style_guide": "canon/STYLEGUIDE.md", "plugins_dir": "plugins",
    "functions_dirs": ["functions"] (or [] for a site with no plugins and no Functions), "page_types_file": "data/types.json" | null, "post_images": true | false,
    "memory_lines": true | false, "hero_every_page": "dist" (optional: the built folder; every page there opens with a hero, site-kit#519; where CI does not build, a deploy step runs `site_check.py --served dist` after the build),
    "hero_comic_pages": ["adventure/index.html"] (optional, site-kit#519: the built pages that open with a title and a comic
    panel instead of a section.hero; the panel must come before any body text),
    "cast_bylines": "dist", "cast_site": "key" (optional, site-kit#521: every built page's author is a cast author for the site,
    and no cast name sits in a testimonial; the cast itself, .sitekit/cast.json from the kit's catalog/cast.json, is checked
    whenever a family site has it; where CI does not build, a deploy step runs `site_check.py --served dist` after the build),
    "page_build": {"command": "<the build>", "out": "dist"} (optional, site-kit#786: on a rollout's pull request the vendored
    page-diff workflow builds the base and the head with it and compares the built pages, so a release that changes no page
    skips the designer hold),
    "committed_build": "python3 scripts/build.py" (site-kit#657: the site commits its build; a release that changes one of its
    plugins is labelled needs-build for its owner to rebuild. Required once functions/_plugins.js is a generated file, site-kit#697),
    "site_only": [ {"kind": "plugin|function|page_type", "name": "...", "proposal": "site-kit#N|existing", "why": "..."} ] }

Featured images (site-kit#214, Seth: "posts always need a featured image unless the site has them turned off"): a site with a
blog (data/blog.json) fails when a post in it has no "image" and "image_alt", unless "post_images" is false.

Memory lines (site-kit#255): the vendored site-memory workflow adds one line to .agent/memory/ after each merged pull request,
unless "memory_lines" is false (a busy repo whose open pull requests must stay up to date with main).

A KB's ontology (site-kit#757): a site whose synced docs carry data/docs/ontology.json fails when the file differs from
.sitekit/docs.lock, or when one of its code_refs is not in the lock's "code_refs" at the commit docs_sync found it at (or
the lock names a ref the file no longer has). The private repos can't be read in CI, so existence is checked at sync."""
import hashlib
import html.parser
import json
import os
import pathlib
import re
import sys

SOUL_SECTIONS = ("Style guide", "Who it is for", "Voice and look", "Non-negotiables", "Reuse")
#: The only memory file names the site agent's read_brain reads (site-agent src/tools.js, site-kit#255): a month file, or one
#: note per change with an 8-lowercase-hex id. Any other file under .agent/memory/ is memory no one reads.
MEMORY_NOTE = re.compile(r"\.agent/memory/[0-9]{4}-[0-9]{2}/[0-9]{4}-[0-9]{2}-[0-9]{2}(?:-[0-9]{6})?-[0-9a-f]{8}\.md\Z")
MEMORY_MONTH = re.compile(r"\.agent/memory/[0-9]{4}-[0-9]{2}\.md\Z")
BRAIN_DEFAULTS = {"soul": "SOUL.md", "style_guide": "canon/STYLEGUIDE.md"}
KINDS = ("plugin", "function", "page_type")
REF = re.compile(r"site-kit#\d+")
CODE = (".js", ".mjs", ".ts", ".tsx", ".jsx")
# What Pages Functions treats as a route or middleware: an export named onRequest, onRequestGet, onRequestPost, ...
# Fail-safe: a code file is counted if it mentions onRequest anywhere (however it is exported: `export const { onRequest } = ...`,
# `export /* c */ const onRequest`) or exports something while using a \u or \x escape, or a string export name (`export { h as "..." }`), either of which could spell it. A helper module that
# only has a comment about onRequest is counted too; list it, or reword the comment.
ROUTE = re.compile(r"onRequest|\bexport\b[\s\S]*\\[ux][0-9a-fA-F{]|\bexport(?:[\s\ufeff]|/\*[\s\S]*?\*/|//[^\n]*)*[*{]")
#: site-kit#786: "page_build"'s built folder, the same shape page_diff.py takes (relative, no .., nothing a shell reads)
PAGE_OUT = re.compile(r"(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+/?\Z")
KEYS = ("site", "soul", "style_guide", "plugins_dir", "functions_dirs", "page_types_file")


def label(kind):
    return kind.replace("_", " ")


def hashed(rel):
    """Whether a file at this path (parts) inside a plugin folder is part of the plugin's fingerprint. Anything else (tests, hidden
    folders, caches) is NOT covered by the hash, so a copy of it under functions/plugins/ is never trusted as generated."""
    return not (rel[0] == "tests" or any(x.startswith(".") or x in ("__pycache__", "node_modules") for x in rel))


def plugin_hash(folder):
    """The library's fingerprint of a plugin folder (scripts/catalog.py computes the same): its files, not its tests or caches."""
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file()):
        rel = f.relative_to(folder).parts
        if not hashed(rel):
            continue
        h.update("/".join(rel).encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def _vendored_version(d):
    """The version a vendored plugin folder says it is (its plugin.json), or None when that can't be read."""
    try:
        v = json.loads((d / "plugin.json").read_text()).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return v if isinstance(v, str) else None


def _release(v):
    """True for a release version: dotted numbers only, like 0.4.1."""
    return isinstance(v, str) and bool(re.fullmatch(r"[0-9]+(\.[0-9]+)*", v))


def _hash_or_none(folder):
    try:
        return plugin_hash(folder)
    except OSError:   # an unreadable file in a plugin is a mismatch, never a crash
        return None


def _text(path):
    try:
        return path.read_text(), None
    except (OSError, UnicodeDecodeError) as err:
        return None, f"{path.name} cannot be read as text: {err}"


def _features(root):
    path = root / ".sitekit" / "features.json"
    if not path.is_file():
        return None, [".sitekit/features.json is missing: it names the site and lists its site-only features"]
    text, err = _text(path)
    if err:
        return None, [f".sitekit/features.json {err}"]
    try:
        f = json.loads(text)
    except json.JSONDecodeError as e:
        return None, [f".sitekit/features.json is not valid JSON: {e}"]
    if not isinstance(f, dict):
        return None, [".sitekit/features.json must be an object"]
    bad = [f'.sitekit/features.json is missing "{k}"' for k in KEYS if k not in f]
    for k in ("site", "soul", "style_guide", "plugins_dir"):
        if k in f and not (isinstance(f[k], str) and f[k]):
            bad.append(f'.sitekit/features.json "{k}" must be text')
    # An empty list is allowed here and judged in check(): only a site with no plugins may name no functions folder (eventpresser#831).
    if "functions_dirs" in f and not (isinstance(f["functions_dirs"], list) and all(isinstance(x, str) and x for x in f["functions_dirs"])):
        bad.append('.sitekit/features.json "functions_dirs" must be a list of directories')
    if "post_images" in f and not isinstance(f["post_images"], bool):
        bad.append('.sitekit/features.json "post_images" must be true or false (false turns featured images off for this site)')
    if "family" in f and not isinstance(f["family"], bool):
        bad.append('.sitekit/features.json "family" must be true or false (true: a family site with its own builder, site-kit#428)')
    if "memory_lines" in f and not isinstance(f["memory_lines"], bool):
        bad.append('.sitekit/features.json "memory_lines" must be true or false (false turns merged-PR memory lines off for this site)')
    if "hero_every_page" in f and not (isinstance(f["hero_every_page"], str) and f["hero_every_page"] and not f["hero_every_page"].startswith(("/", ".."))
                                       and ".." not in pathlib.PurePosixPath(f["hero_every_page"]).parts):
        bad.append('.sitekit/features.json "hero_every_page" must be the built folder, relative to the site, like "dist" (site-kit#519)')
    if "hero_comic_pages" in f and not (f.get("hero_every_page") and isinstance(f["hero_comic_pages"], list) and f["hero_comic_pages"]
                                        and all(isinstance(p, str) and p.endswith(".html") and not p.startswith("/")
                                                and ".." not in pathlib.PurePosixPath(p).parts for p in f["hero_comic_pages"])):
        bad.append('.sitekit/features.json "hero_comic_pages" must be a list of built pages, like ["adventure/index.html"], '
                   'beside "hero_every_page" (site-kit#519)')
    if "cast_bylines" in f and not (isinstance(f["cast_bylines"], str) and f["cast_bylines"] and not f["cast_bylines"].startswith("/")
                                    and ".." not in pathlib.PurePosixPath(f["cast_bylines"]).parts):
        bad.append('.sitekit/features.json "cast_bylines" must be the built folder, relative to the site, like "dist" (site-kit#521)')
    if "cast_site" in f and f["cast_site"] not in CAST_SITES:
        bad.append(f'.sitekit/features.json "cast_site" is one of the cast\'s sites: {", ".join(sorted(CAST_SITES))}')
    if "public_comments" in f and not (isinstance(f["public_comments"], str) and f["public_comments"] and not f["public_comments"].startswith("/")
                                       and ".." not in pathlib.PurePosixPath(f["public_comments"]).parts):
        bad.append('.sitekit/features.json "public_comments" must be the folder the site serves, relative to the site: "." for a static '
                   'site served as it is, or its built folder, like "dist" (site-kit#735)')
    if "page_build" in f and not (isinstance(f["page_build"], dict) and set(f["page_build"]) == {"command", "out"}
                                  and isinstance(f["page_build"]["command"], str) and f["page_build"]["command"].strip()
                                  and isinstance(f["page_build"]["out"], str) and PAGE_OUT.fullmatch(f["page_build"]["out"])
                                  and ".." not in f["page_build"]["out"].split("/")):
        bad.append('.sitekit/features.json "page_build" must be {"command": "<the build>", "out": "<the built folder, like dist>"} (site-kit#786)')
    if "committed_build" in f and not (isinstance(f["committed_build"], str) and f["committed_build"].strip()):
        bad.append('.sitekit/features.json "committed_build" must be the build command, like "python3 scripts/build.py" (site-kit#657)')
    if "page_types_file" in f and not (f["page_types_file"] is None or (isinstance(f["page_types_file"], str) and f["page_types_file"])):
        bad.append('.sitekit/features.json "page_types_file" must be a path, or null for a site with none')
    entries = f.get("site_only", [])
    if not isinstance(entries, list):
        bad.append(".sitekit/features.json site_only must be a list")
        entries = []
    for e in entries:
        if not isinstance(e, dict) or e.get("kind") not in KINDS or not isinstance(e.get("name"), str):
            bad.append(f'.sitekit/features.json site_only entry {e!r} needs a "kind" ({", ".join(KINDS)}) and a "name"')
        elif not (e.get("proposal") == "existing" or (isinstance(e.get("proposal"), str) and REF.fullmatch(e["proposal"]))):
            bad.append(f'.sitekit/features.json {label(e["kind"])} {e["name"]}: "proposal" must be "site-kit#N" or "existing"')
    return (None, bad) if bad else (f, [])


HTML_TAGS = ("a", "abbr", "article", "aside", "audio", "b", "blockquote", "br", "caption", "center", "cite", "code", "dd", "del", "details", "div", "dl",
             "dt", "em", "figcaption", "figure", "footer", "h[1-6]", "header", "hr", "i", "img", "ins", "kbd", "li", "main", "mark", "nav", "ol", "p",
             "picture", "pre", "q", "s", "section", "small", "source", "span", "strike", "strong", "sub", "summary", "sup", "table", "tbody", "td",
             "tfoot", "th", "thead", "time", "tr", "u", "ul", "video")


def _post_images(root, f):
    """Every post in the site's data/blog.json has a featured image ("image" and "image_alt"), unless the site turned them off."""
    blog = root / "data" / "blog.json"
    if f.get("post_images", True) is False or not blog.is_file():
        return []
    text, err = _text(blog)
    if err:
        return [f"data/blog.json {err}"]
    try:
        posts = json.loads(text).get("posts")
    except (json.JSONDecodeError, AttributeError):
        return ['data/blog.json is not {"posts": [...]}: the check cannot see whether each post has its featured image']
    if not isinstance(posts, list):
        return ['data/blog.json is not {"posts": [...]}: the check cannot see whether each post has its featured image']
    return [f'data/blog.json post {p.get("slug") if isinstance(p, dict) else repr(p)} has no featured image: it needs "image" and "image_alt" '
            '(site-kit#214); a site without post images sets "post_images": false in .sitekit/features.json'
            for p in posts if not (isinstance(p, dict) and isinstance(p.get("image"), str) and p["image"].strip()
                                   and isinstance(p.get("image_alt"), str) and p["image_alt"].strip())]


VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}   # tags without an end


class _HeroScan(html.parser.HTMLParser):
    """What hero_every_page reads of one built page: main's first element, the hero's first img, its figcaption's text, a
    robots noindex meta, and main's first img with whether body text (anything but a heading) comes before it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth, self.main_at, self.first, self.hero_at, self.img, self.cap, self.in_cap, self.noindex = 0, None, None, None, None, None, False, False
        self.in_hero = False
        self.art, self.text_first, self.quiet = None, False, None   # quiet: the depth of an open heading, script or style

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("name") or "").lower() == "robots" and "noindex" in (a.get("content") or "").lower():
            self.noindex = True
        if tag in VOID:   # no depth change
            if tag == "img" and self.in_hero and self.img is None:
                self.img = a
            if tag == "img" and self.main_at is not None and self.art is None:
                self.art = a
            if self.main_at is not None and self.depth == self.main_at + 1 and self.first is None:
                self.first = (tag, a)
            return
        self.depth += 1
        if self.quiet is not None and tag in ("p", "div", "section", "figure", "ul", "ol"):
            self.quiet = None   # none of these stands in a heading: it was never closed
        if self.quiet is None and tag in ("h1", "h2", "h3", "h4", "h5", "h6", "script", "style"):
            self.quiet = self.depth
        if tag == "main" and self.main_at is None:
            self.main_at = self.depth
        elif self.main_at is not None and self.depth == self.main_at + 1 and self.first is None:
            self.first = (tag, a)
            if tag == "section" and "hero" in (a.get("class") or "").split():
                self.hero_at, self.in_hero = self.depth, True
        if tag == "figcaption" and self.in_hero and self.cap is None:
            self.in_cap, self.cap = True, ""

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if tag == "main" and self.art is None:
            self.art = {}   # main is closed: a picture in the footer is not its panel
        if tag == "figcaption":
            self.in_cap = False
        if self.in_hero and self.depth == self.hero_at:
            self.in_hero = False   # the hero is closed: nothing after it counts as its art
        if self.quiet == self.depth:
            self.quiet = None
        self.depth -= 1

    def handle_data(self, data):
        if self.main_at is not None and self.art is None and self.quiet is None and data.strip():
            self.text_first = True
        if self.in_cap:
            self.cap += data


def _heroes(root, f, served=False):
    """site-kit#519 (Seth's standing rule): with "hero_every_page" naming the built folder, every built page opens with a hero
    that explains it: main's first element is a section.hero holding an img with alt, width and height, and a caption, when it
    has one, of at most 120 characters. A page named in "hero_comic_pages" may open with its title and a comic panel instead: an
    img with alt, width and height before any body text (the comic's own captions have no limit). 404.html and a noindex page (a thank-you or utility page) are exempt."""
    built = f.get("hero_every_page")
    if not built:
        return []
    folder = root / built
    if not folder.is_dir():
        # site-kit#519 follow-up: site-check CI does not build, so there the folder may be missing only when a workflow runs
        # `site_check.py --served <folder>` after the site's own build (as public_comments does, site-kit#735); that run checks it
        if served:
            return [f'--served: "{built}" does not exist; run it after the build that writes it (site-kit#519)']
        if _served_step(root, built):
            return []
        return [f'hero_every_page: {built}/ is missing; build the site first, or add a step after the build in the site\'s deploy '
                f'workflow: python3 -I .sitekit/site_check.py --served {built} (site-kit#519)']
    comics = f.get("hero_comic_pages") or []
    out = [f"hero_comic_pages: {built}/{p} is not a built page; take it off the list (site-kit#519)" for p in comics if not (folder / p).is_file()]
    for page in sorted(folder.rglob("*.html")):
        rel = page.relative_to(folder).as_posix()
        if rel == "404.html" or page.is_symlink():
            continue
        scan = _HeroScan()
        scan.feed(page.read_text(encoding="utf-8", errors="replace"))
        if scan.noindex or scan.main_at is None:
            continue
        tag, attrs = scan.first or (None, {})
        if not (tag == "section" and "hero" in (attrs.get("class") or "").split()):
            if rel in comics:
                art = scan.art or {}
                if scan.text_first or not ((art.get("alt") or "").strip() and (art.get("width") or "").isdigit() and (art.get("height") or "").isdigit()):
                    out.append(f"{built}/{rel}: a comic page opens with its title and a panel: an img with alt text, width and height "
                               "before any body text (site-kit#519)")
                continue
            out.append(f"{built}/{rel}: the page doesn't open with a hero (main's first element must be a section.hero), site-kit#519")
            continue
        img = scan.img or {}
        if not ((img.get("alt") or "").strip() and (img.get("width") or "").isdigit() and (img.get("height") or "").isdigit()):
            out.append(f"{built}/{rel}: the hero's art needs an img with alt text, width and height (site-kit#519)")
        if scan.cap is not None and len(scan.cap.strip()) > 120:
            out.append(f"{built}/{rel}: the hero's caption is {len(scan.cap.strip())} characters; at most 120 (site-kit#519)")
    return out


CAST_SITES = {"key", "foo", "memory", "academy", "hacker"}
CAST_KNOWS = {"none", "some", "lots"}
CAST_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
CAST_LINE = re.compile(r"[^\x00-\x1f\x7f\u2028\u2029]+")


def cast_problems(text, where="catalog/cast.json"):
    """site-kit#521: the family's cast, its shape held so it can't carry a quote, a rating, a result or a company: one entry per
    slug, each field from the ruling and nothing else, every text one line within its cap. [] when it's right."""
    out, keys = [], []
    try:   # every object's keys, so a key written twice anywhere (an id above all) is refused, not silently the last one
        d = json.loads(text, object_pairs_hook=lambda items: (keys.append([k for k, _ in items]), dict(items))[1])
    except ValueError as e:
        return [f"{where} is not valid JSON: {e}"]
    if not (isinstance(d, dict) and set(d) == {"cast"} and isinstance(d["cast"], dict) and d["cast"]):
        return [f'{where} must be {{"cast": {{"<id>": {{...}}}}}} with at least one entry']
    if any(len(k) != len(set(k)) for k in keys):
        out.append(f"{where}: a key is written twice")
    def line(v, most):
        return isinstance(v, str) and v.strip() == v and 0 < len(v) <= most and CAST_LINE.fullmatch(v) is not None
    for cid, e in d["cast"].items():
        w = f"{where}: {cid}"
        if not CAST_SLUG.fullmatch(cid):
            out.append(f"{w}: the id must be a slug (lowercase letters, digits and dashes)")
        if not isinstance(e, dict):
            out.append(f"{w}: must be an object")
            continue
        kind = e.get("kind")
        allowed = {"name", "kind", "sites", "role", "wants", "worries", "knows", "words", "voice", "portrait"} | ({"byline", "bio"} if kind == "author" else set())
        out += [f"{w}: unknown field {k!r} (the cast has no quote, rating, result or company)" for k in sorted(set(e) - allowed)]
        out += [f"{w}: {k} is missing" for k in sorted(allowed - {"portrait"} - set(e))]
        if kind not in ("author", "reader"):
            out.append(f'{w}: kind is "author" or "reader"')
        if not (isinstance(e.get("sites"), list) and e["sites"] and set(e["sites"]) <= CAST_SITES and len(e["sites"]) == len(set(e["sites"]))):
            out.append(f"{w}: sites is one or more of {', '.join(sorted(CAST_SITES))}")
        for k, most in (("name", 40), ("role", 120), ("wants", 160), ("worries", 160), ("voice", 140), ("byline", 40), ("bio", 300)):
            if k in e and not line(e[k], most):
                out.append(f"{w}: {k} is one line of at most {most} characters")
        kn = e.get("knows")
        if not (isinstance(kn, dict) and set(kn) == {"ai", "websites"} and set(kn.values()) <= CAST_KNOWS):
            out.append(f'{w}: knows is {{"ai": ..., "websites": ...}}, each "none", "some" or "lots"')
        words = e.get("words")
        if not (isinstance(words, list) and 3 <= len(words) <= 8 and all(line(x, 40) for x in words)):
            out.append(f"{w}: words is 3 to 8 short phrases, each at most 40 characters")
        p = e.get("portrait")
        if p is not None and not (isinstance(p, dict) and set(p) == {"alt"} and line(p["alt"], 160)):
            out.append(f'{w}: portrait is null or {{"alt": one line of at most 160 characters}}')
    return out


def _cast(root, f, served=False):
    """The synced cast, checked on every family site that has it; and with "cast_bylines" naming the built folder, every built
    page's author meta is a cast author's byline for this site, and no cast name sits in a testimonial. Where CI does not
    build, the folder may be missing only when a deploy step runs `site_check.py --served <folder>` after the build, as
    hero_every_page does (site-kit#519); that run reads the bylines."""
    path = root / ".sitekit" / "cast.json"
    if not path.is_file():
        return [] if not f.get("cast_bylines") else ['cast_bylines: .sitekit/cast.json is missing; run site_sync.py sync (site-kit#521)']
    text, err = _text(path)
    if err:
        return [f".sitekit/cast.json {err}"]
    out = cast_problems(text, ".sitekit/cast.json")
    built = f.get("cast_bylines")
    if out or not built:
        return out
    cast = json.loads(text)["cast"]
    site = f.get("cast_site", f["site"])
    bylines = {e["byline"] for e in cast.values() if e["kind"] == "author" and site in e["sites"]}
    names = sorted({e["name"] for e in cast.values()}, key=len, reverse=True)
    folder = root / built
    if not folder.is_dir():
        if served:
            return [f'--served: "{built}" does not exist; run it after the build that writes it (site-kit#521)']
        if _served_step(root, built):
            return []
        return [f"cast_bylines: {built}/ is missing; build the site first, or add a step after the build in the site's deploy "
                f"workflow: python3 -I .sitekit/site_check.py --served {built} (site-kit#521)"]
    for page in sorted(folder.rglob("*.html")):
        if page.is_symlink():
            continue
        rel, scan = page.relative_to(folder).as_posix(), _CastScan()
        scan.feed(page.read_text(encoding="utf-8", errors="replace"))
        for a in scan.authors:
            if a not in bylines:
                out.append(f'{built}/{rel}: author "{a}" is not a cast author for {site} in .sitekit/cast.json (site-kit#521)')
        for t in scan.quoted:
            hit = next((n for n in names if n in t), None)
            if hit:
                out.append(f"{built}/{rel}: {hit} is a cast story character, never a testimonial or a cited quote (site-kit#521)")
    return out


class _CastScan(html.parser.HTMLParser):
    """A built page's author metas, and the text inside testimonial sections (class proof) and cited blockquotes."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.authors, self.quoted, self.stack = [], [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("name") or "").lower() == "author" and a.get("content"):
            self.authors.append(a["content"].strip())
        if tag in ("meta", "img", "br", "hr", "link", "input", "source"):
            return
        quoting = (tag == "section" and "proof" in (a.get("class") or "").split()) or (tag == "blockquote" and "cite" in a)
        self.stack.append(quoting)
        if quoting:
            self.quoted.append("")

    def handle_endtag(self, tag):
        if tag in ("meta", "img", "br", "hr", "link", "input", "source"):
            return
        if self.stack:
            self.stack.pop()

    def handle_data(self, data):
        if any(self.stack) and self.quoted:
            self.quoted[-1] += data


def _links_to(section, target):
    """True if the markdown in `section` links to `target` (inline, ./ prefix and #anchor allowed, or a reference-style link)."""
    def norm(t):
        t = t.strip().strip("<>").split("#")[0]
        return t[2:] if t.startswith("./") else t
    want = norm(target)
    inline = [m for m in re.findall(r"\]\(\s*([^)\s]+)[^)]*\)", section)]
    refs = re.findall(r"^\s*\[[^\]]+\]:\s*(\S+)", section, re.M)
    used_refs = set(re.findall(r"\]\[([^\]]+)\]", section)) | set(re.findall(r"(?<!\])\[([^\]]+)\](?!\(|:)", section))
    ref_defs = dict((m.group(1).lower(), m.group(2)) for m in re.finditer(r"^\s*\[([^\]]+)\]:\s*(\S+)", section, re.M))
    targets = inline + [ref_defs[r.lower()] for r in used_refs if r.lower() in ref_defs]
    return any(norm(t) == want for t in targets)


def _soul(root, f):
    out = []
    path = root / f["soul"]
    style = f["style_guide"]
    if not path.is_file():
        out.append(f"{path.name} is missing: every site keeps one at its root (templates/SOUL.md in site-kit)")
    else:
        text, err = _text(path)
        if err:
            return [err]
        for s in SOUL_SECTIONS:
            if not re.search(rf"^##\s+{re.escape(s)}\b", text, re.M | re.I):
                out.append(f'{path.name} has no "{s}" section')
        plain = re.sub(r"```.*?```|~~~.*?~~~", "", text, flags=re.S)
        plain = re.sub(r"`[^`\n]*`|\]\([^)]*\)|<https?://[^>\s]*>|</?(?:%s)(?:\s[^<>]*)?/?>" % "|".join(HTML_TAGS), "", plain, flags=re.I)   # code, link targets, autolinks, real HTML tags
        # What is left in angle brackets, starting a word (not a comparison like a<b), with no = (an attribute) is the template's own
        # <placeholder>.
        ph = re.search(r"(?<![\w<])<[A-Za-z][^<>=\n]*>", plain)
        if ph:
            out.append(f"{path.name} still has a placeholder from the template, {ph.group(0)!r}: fill it in (or, if it is real text, put it in backticks)")
        first = re.search(r"^##\s+Style guide\b(.*?)(?=^##\s|\Z)", text, re.M | re.S | re.I)
        if not first or not _links_to(first.group(1), style):
            out.append(f"{path.name} must link the style guide ({style}) as a markdown link in its Style guide section")
    if not (root / style).is_file():
        out.append(f"the style guide {style} is missing")
    return out


def _routes(base, root, verified_plugins, plugins_root):
    """Every file under `base` that Pages Functions serves: a code file that may export an onRequest handler. A file under
    functions/plugins/<name>/ is the plugins' own edge code (the build copies it verbatim) and is not a site function ONLY when the
    plugin is registered for the site, its folder matches the catalog's hash, and the file is byte-equal to the plugin's own."""
    out = []
    for f in sorted(p for p in base.rglob("*") if p.is_file() and p.suffix in CODE):
        rel = f.relative_to(base).parts
        if base.name == "functions" and len(rel) >= 3 and rel[0] == "plugins" and rel[1] in verified_plugins:
            own = plugins_root / rel[1] / pathlib.PurePosixPath(*rel[2:])
            try:
                if hashed(rel[2:]) and own.is_file() and own.read_bytes() == f.read_bytes():
                    continue
            except OSError:
                pass
        text, err = _text(f)
        if err or ROUTE.search(text):   # an unreadable code file is counted, never trusted
            out.append(f.relative_to(root).as_posix())
    return out


# A site entry names its repository exactly ("repo") or, for a family of sites made from one product, by a pattern
# ("repo_pattern", site-kit#158): an owner, a slash, a name prefix of at least 4 characters and one * at the end; the *
# matches a-z, 0-9 and -. A short prefix ("o/f*") would take most of an owner's repositories. "repo_exclude" names, exactly,
# the repositories the pattern would match that are not of the family (maint-review-2 on #168: foo-agent is not a customer).
REPO_PATTERN = re.compile(r"[A-Za-z0-9-]+/[a-z0-9-]{4,}\*")


# What a site's middleware may not do before its required plugins run (site-kit#376): serve a twin, run the rest of the chain,
# serve an asset itself or hand the request on.
BEFORE_REQUIRED = ("agentFiles(", "runEdge(", "ASSETS.fetch(", "next(")
# A "/" starts a regex literal after one of these, or at the start, or after one of the keywords; else it divides.
REGEX_AFTER = set("(,=:[!&|?{};+-*%<>~^")
REGEX_KEYWORDS = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw", "yield", "await"}


def _js_code(text, comments=None):
    """The middleware's code with comments dropped and the insides of string, template and regex literals blanked, so a "//" or
    "/*" in a literal can't hide code, and a call written inside a literal doesn't count (site-kit#393). A template's ${...}
    stays code. None when a literal or comment never ends: the order can't be read, so the check fails closed. A "/" after ")"
    is read as a division, as it nearly always is; a regex literal straight after if (...) on one line is the one shape misread.
    Given a list as `comments`, each dropped comment is added to it as (offset, text): the one JS reader for comments too."""
    # stack: one open-brace count per ${ we are inside. prev: the last token (a word, or one punctuation character); before:
    # the character before that word (a "." makes it a property, never a keyword); last2: the last two code characters.
    out, i, n, stack, prev, before, last2 = [], 0, len(text), [], "", "", ""
    while i < n:
        c = text[i]
        if c == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            if comments is not None:
                comments.append((i, text[i:j]))
            i = j
            continue
        if c == "/" and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                return None
            if comments is not None:
                comments.append((i, text[i:j + 2]))
            i = j + 2
            out.append(" ")
            continue
        regex_here = c == "/" and last2 not in ("++", "--") and (   # after x++ or x-- a "/" divides (maint-review on #395)
            not prev or prev[-1] in REGEX_AFTER or (prev in REGEX_KEYWORDS and before != "."))
        if c in "'\"`" or regex_here:
            j, klass = i + 1, False
            while j < n:
                d = text[j]
                if d == "\\":
                    j += 2
                    continue
                if c == "`" and text.startswith("${", j):   # back to code until the matching brace
                    break
                if c == "/" and d == "[":
                    klass = True
                elif c == "/" and d == "]":
                    klass = False
                elif d == c and not (c == "/" and klass):
                    break
                elif d == "\n" and c in "'\"/":
                    return None
                j += 1
            if j >= n:
                return None
            out.append(c + " " + c)
            last2 = ")"
            if c == "`" and text.startswith("${", j):
                stack.append(0)
                out.append("${")
                i, prev, last2 = j + 2, "{", "{"
                continue
            i = j + 1
            while c == "/" and i < n and text[i].isalpha():   # the regex's flags
                i += 1
            prev = ")"
            continue
        if stack and c == "{":
            stack[-1] += 1
        elif stack and c == "}":
            if stack[-1] == 0:   # the end of a ${...}: the template goes on
                stack.pop()
                out.append("}")
                j = i + 1
                while j < n and text[j] != "`":
                    if text[j] == "\\":
                        j += 1
                    elif text.startswith("${", j):
                        break
                    j += 1
                if j >= n:
                    return None
                if text[j] == "`":
                    out.append(" `")
                    i, prev, last2 = j + 1, ")", ")"
                else:
                    stack.append(0)
                    out.append(" ${")
                    i, prev, last2 = j + 2, "{", "{"
                continue
            stack[-1] -= 1
        out.append(c)
        if not c.isspace():
            if c.isalnum() or c in "_$":
                if prev and (prev[-1].isalnum() or prev[-1] in "_$") and last2[-1:] == prev[-1:]:
                    prev += c
                else:
                    before, prev = (prev[-1:] if prev else ""), c
            else:
                prev = c
            last2 = (last2 + c)[-2:]
        i += 1
    return None if stack else "".join(out)


# site-kit#735: what a browser can fetch is public, so a comment in it names no issue, pane or internal reviewer.
# (ai-with-me-site#17's read found them in the kit's served files; tests/test_catalog.py holds the kit to the same pattern.)
INTERNAL = re.compile(r"\b[a-z][a-z0-9-]*#\d+\b|(?<![\w&#])#\d{2,}\b|\b(?:mi|mkt|site|media|gds|aplus|maint|foo|opal|swu)-"
                      r"(?:dev|review|manager|browser)(?:-\d+)?\b|\bgame-dev(?:-\d+)?\b|\bserver-manager\b|\borchestrator\b|\bcaseproofagent\b|"
                      r"\bherdos\b|\bthe lead\b")
# Folders this rule leaves out. A site never serves its tooling, its tests, its edge code or the brain. The kit's vendored
# folders (plugins/, skills/, assets/vendor/site-kit/) are site-kit's own files: tests/test_catalog.py holds them to the same
# pattern at the source, and each rollout brings the clean copy, so this rule reads only what the site wrote itself.
UNSERVED = {".git", ".github", ".sitekit", ".agent", ".claude", "node_modules", "scripts", "tests", "test", "functions", "canon",
            "plugins", "skills"}
KIT_VENDOR = ("assets/vendor/site-kit",)
SERVED = (".css", ".js", ".mjs", ".html", ".htm")


def comment_spans(text, suffix):
    """The comments of a served file as (offset, text): JS through _js_code (None when it can't be read), CSS skipping quoted
    strings, HTML its <!-- --> comments."""
    if suffix in (".js", ".mjs"):
        found = []
        return found if _js_code(text, found) is not None else None
    if suffix in (".html", ".htm"):
        return [(m.start(), m.group(0)) for m in re.finditer(r"<!--.*?-->", text, re.S)]
    i, n, out = 0, len(text), []
    while i < n:
        if text[i] in "\"'":
            q, i = text[i], i + 1
            while i < n and text[i] != q and text[i] != "\n":
                i += 2 if text[i] == "\\" else 1
            i += 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append((i, text[i:j]))
            i = j
        else:
            i += 1
    return out


def _served_step(root, folder):
    """Whether one of the site's workflows runs the comment rule on `folder` after its build: `site_check.py --served <folder>`."""
    step = re.compile(rf"site_check\.py\s+--served\s+{re.escape(folder)}(?=\s|$)", re.M)
    for wf in sorted((root / ".github/workflows").glob("*.y*ml")):
        text, err = _text(wf)
        if not err and text and step.search(text):
            return True
    return False


def _public_comments(root, f, served=False):
    """site-kit#735: every pane name or internal issue reference in a comment of a file the site serves, by file and line. Only
    for a site that names the folder it serves as "public_comments": a built site's sources are not what a browser gets. A built
    folder (anything but ".") is read where it exists. Site-check CI does not build, so there it may be missing only when a
    workflow runs `site_check.py --served <folder>` after the site's own build, on the bytes it publishes. `served` is that run:
    there the folder must exist."""
    if "public_comments" not in f:
        return []
    folder = f["public_comments"]
    base = root / folder
    if not base.is_dir():
        if served:
            return [f'--served: "{folder}" does not exist; run it after the build that writes it (site-kit#735)']
        if _served_step(root, folder):
            return []
        return [f'.sitekit/features.json "public_comments" folder "{folder}" does not exist. For a built folder, add a step after '
                f'the build in the site\'s deploy workflow: python3 -I .sitekit/site_check.py --served {folder} (site-kit#735)']
    problems, walk_errors = [], []
    for dirpath, dirnames, filenames in os.walk(base, onerror=walk_errors.append):
        here = pathlib.Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in UNSERVED and not (here / d).is_symlink()
                             and (here / d).relative_to(root).as_posix() not in KIT_VENDOR)
        for name in sorted(filenames):
            path = pathlib.Path(dirpath) / name
            if path.suffix.lower() not in SERVED or path.is_symlink() or re.search(r"\.(test|spec)\.m?js$", name):
                continue
            rel = path.relative_to(root).as_posix()
            text, err = _text(path)
            if err or text is None:
                continue
            spans = comment_spans(text, path.suffix.lower())
            if spans is None:
                problems.append(f"{rel}: its comments could not be read (a string, regex or comment never ends), so the check "
                                "cannot see whether one names an issue or a pane (site-kit#735)")
                continue
            for at, body in spans:
                for m in INTERNAL.finditer(body):
                    line = text.count("\n", 0, at + m.start()) + 1
                    problems.append(f'{rel}:{line}: a comment names "{m.group(0)}". A served file is public: say it without the '
                                    "issue, pane or reviewer name, or drop the comment (site-kit#735)")
    return problems + [f"{e.filename} could not be read ({e.strerror}): the check cannot see its comments" for e in walk_errors]


def _required(root, verified):
    """The site's verified plugins whose plugin.json says "edge": {"required": true} (a members gate), by name."""
    required = []
    for name in sorted(verified):
        try:
            edge = json.loads((root / "plugins" / name / "plugin.json").read_text()).get("edge")
        except (OSError, ValueError):
            continue
        if isinstance(edge, dict) and edge.get("required") is True:
            required.append(name)
    return required


def _required_built(root, verified):
    """Each required plugin is in the generated functions/_plugins.js, marked required (Fable on site-kit#298): a plugin.py
    edge_on() that says no, or a hand-edited list, would leave the gate's pages public with every other check green. The file is
    the build's own (theme.py function_files), so only its generated shape counts: an import line and one entry line inside
    `export const edge = [`, with no block comment or template literal anywhere that could hide or fake one."""
    required = _required(root, verified)
    if not required:
        return []
    text, err = _text(root / "functions" / "_plugins.js")
    if err or text is None:
        return [f"functions/_plugins.js is missing: required plugin {', '.join(required)} is never built, so its pages would be public (site-kit#298)"]
    lines = text.splitlines()
    code = "\n".join(line for line in lines if not line.startswith("//"))   # the header names plugins/*/plugin.json
    if "/*" in code or "`" in code:
        return ["functions/_plugins.js has a block comment or template literal, which the build never writes: rebuild it (site-kit#298)"]
    starts = [i for i, line in enumerate(lines) if line in ("export const edge = [", "export const edge = [];")]
    end = starts[0] if starts and lines[starts[0]].endswith(";") else \
        next((i for i, line in enumerate(lines) if starts and i > starts[0] and line == "];"), None)
    if len(starts) != 1 or end is None or text.count("export const edge") != 1:
        return ["functions/_plugins.js isn't the build's own list (one `export const edge = [` ... `];`): rebuild it (site-kit#298)"]
    out = []
    for name in required:
        # site-kit#602: a gate that decorates lists its decorate last, and its import must name that same function
        entry = re.compile(r'  \{ name: "' + re.escape(name) + r'", handle: (h\d+)(?:, data: d\d+(?:\.[A-Za-z_]\w*)?)?, required: true'
                           r'(?:, decorate: (x\d+))? \},?')
        hits = [m for line in lines[starts[0] + 1:end] if (m := entry.fullmatch(line))]
        names = hits and r'handle as ' + hits[0].group(1) + (r', decorate as ' + hits[0].group(2) if hits[0].group(2) else "")
        imported = hits and any(re.fullmatch(r'import \{ ' + names + r' \} from "\./plugins/' + re.escape(name) + r'/[^"]+";', line)
                                for line in lines[:starts[0]])
        if len(hits) != 1 or not imported:
            out.append(f"functions/_plugins.js: required plugin {name} isn't in the built list with required: true, so its pages would "
                       "be public: rebuild (python3 scripts/build.py), and check its settings (site-kit#298)")
    return out


MEMBERS_PREFIX = re.compile(r"/(?:[a-z0-9_~-][a-z0-9._~-]*/)+")
MEMBERS_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
MEMBERS_ORIGIN = re.compile(r"https://([a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+)")


def _route_hit(patterns, path):
    """Whether a Pages _routes.json pattern list matches `path` (* matches anything, including /)."""
    return any(isinstance(p, str) and re.fullmatch(".*".join(map(re.escape, p.split("*"))), path) for p in patterns)


def _members(root, verified, routes):
    """A members site (site-kit#298): its built config has one canonical origin and directory rules only, and no _routes.json keeps
    a gated directory or /_doorman/ away from the Functions, where the gate runs. The gate itself sends another host to the
    origin (its 308); a _redirects line can't, since Pages doesn't apply _redirects to requests a Function serves (Fable on #398)."""
    if "members" not in verified:
        return []
    rel = "functions/plugins/members/members-data.json"
    try:
        cfg = json.loads((root / rel).read_text()).get("config")
    except (OSError, ValueError, AttributeError):
        cfg = None
    if not isinstance(cfg, dict):
        return [f"{rel} is missing or not the build's: rebuild the site (site-kit#298)"]
    out = []
    origin = cfg.get("origin")
    if not (isinstance(origin, str) and MEMBERS_ORIGIN.fullmatch(origin)):
        out.append(f'{rel}: origin "{origin}" must be the site\'s one https origin, e.g. https://example.com (site-kit#298)')
    rules = cfg.get("rules")
    if not isinstance(rules, list) or not rules:
        out.append(f"{rel}: rules must list at least one gated directory (site-kit#298)")
        rules = []
    for r in rules:
        prefix = r.get("prefix") if isinstance(r, dict) else None
        plans = r.get("plans") if isinstance(r, dict) else None
        ok_plans = plans is None or (isinstance(plans, list) and plans and all(isinstance(p, str) and MEMBERS_SLUG.fullmatch(p) for p in plans))
        # Drip (doorman#136): a plans rule may carry after_days, a whole number of days from 1 to 3650, as the plugin writes it.
        drip = isinstance(r, dict) and "after_days" in r
        after = r["after_days"] if drip else None
        ok_after = not drip or (plans is not None and type(after) is int and 1 <= after <= 3650)
        keys = {"prefix", "plans", "after_days"} if drip else {"prefix", "plans"}
        if not (isinstance(prefix, str) and MEMBERS_PREFIX.fullmatch(prefix) and not prefix.startswith("/_doorman/")) or not ok_plans \
                or not ok_after or set(r) != keys:
            out.append(f"{rel}: rule {json.dumps(r)} must be a lowercase directory ending in / with signed-in or plan slugs, and a "
                       f"drip rule's after_days 1 to 3650 on a plans rule (site-kit#298, doorman#136)")
    must = [r["prefix"] for r in rules if isinstance(r, dict) and isinstance(r.get("prefix"), str)] + ["/_doorman/"]
    for f in routes:
        text, err = _text(f)
        try:
            spec = json.loads(text) if not err else None
        except ValueError:
            spec = None
        where = f.relative_to(root).as_posix()
        if not isinstance(spec, dict):
            out.append(f"{where} can't be read, so the members routes can't be checked (site-kit#298)")
            continue
        inc, exc = spec.get("include") or [], spec.get("exclude") or []
        for p in must:
            if any(not _route_hit(inc, x) or _route_hit(exc, x) for x in (p, p + "index.html", p + "x/")):
                out.append(f"{where} keeps {p} away from the Functions, so the members gate never runs there (site-kit#298)")
        # A partial exclude (/dues/admin/*.png, /*.pdf) lets Pages serve some files under a gated directory with no gate, so
        # any exclude that starts inside one, or whose text before its first * could reach one, fails (Fable on #399).
        for x in (e for e in exc if isinstance(e, str)):
            lit = x.split("*")[0].lower()
            if any(x.lower().startswith(p) or p.startswith(lit) for p in must):
                out.append(f"{where} excludes {x}, which can reach a gated directory or /_doorman/: Pages would serve what it "
                           "matches there with no gate (site-kit#298)")
    return out


def _required_first(root, verified):
    """A site with a required edge plugin (a members gate) must run runRequired in functions/_middleware.js before anything that
    could serve what the gate guards. Read from the code with comments dropped and literals blanked (_js_code): it is a check on the
    order the kit's recipe gives, not a parser, so a middleware that hides a call in a helper defined above onRequest must put runRequired first anyway."""
    required = _required(root, verified)
    if not required:
        return []
    who = ", ".join(required)
    text, err = _text(root / "functions" / "_middleware.js")
    if err or text is None:
        return [f"functions/_middleware.js: required plugin {who} needs a middleware that calls runRequired first (site-kit#376)"]
    code = _js_code(text)
    if code is None:
        return [f"functions/_middleware.js: a string, template, regex or comment never ends, so the order before runRequired can't be read (site-kit#393)"]
    # The real gate only (the lead on #395): runRequired as the file imports it from "./_chain.js" (the kit's chain, beside the
    # middleware), by its name or an alias (import { runRequired as gate }), or <ns>.runRequired( for import * as <ns> from it.
    # A runRequired from any other module never counts, and a file that declares its own is refused (maint-review on #395).
    chain = r"""\s+from\s*(?P<q>["'])\./_chain\.js(?P=q)"""
    names = [n for n, _ in re.findall(r"^[ \t]*import\s*\*\s*as\s+([A-Za-z_$][\w$]*)" + chain, text, re.M)
             if re.search(r"(?<![\w$.])import\s*\*\s*as\s+" + re.escape(n) + r"\s+from\b", code)]   # a real import, not one in a comment
    bare = []
    for body, _ in re.findall(r"^[ \t]*import\s*\{([^{}]*)\}" + chain, text, re.M):
        if not re.search(r"(?<![\w$.])import\s*\{" + re.escape(body) + r"\}\s*from\b", code):
            continue   # only in a comment
        for spec in body.split(","):
            one = re.fullmatch(r"\s*runRequired(?:\s+as\s+([A-Za-z_$][\w$]*))?\s*", spec)
            if one:
                bare.append(one.group(1) or "runRequired")
    own = [b for b in bare + ["runRequired"]
           if re.search(r"(?<![\w$.])(?:function\s*\*?\s*|(?:const|let|var|class)\s+)" + re.escape(b) + r"(?![\w$])", code)]
    if own:
        return [f"functions/_middleware.js: it declares its own {own[0]}, so its call isn't the chain's gate; import runRequired from ./_chain.js (site-kit#393)"]
    calls = [re.escape(b) for b in bare] + [re.escape(n) + r"\s*\.\s*runRequired" for n in names]
    if not calls:
        return [f"functions/_middleware.js: required plugin {who} never runs: import runRequired from ./_chain.js and call it before anything else (site-kit#376)"]
    m = re.search(r"(?<![\w$.])(?:" + "|".join(calls) + r")\s*\(", code)
    at = m.start() if m else -1
    if at < 0:
        return [f"functions/_middleware.js: required plugin {who} never runs: call runRequired(context, edge) before anything else (site-kit#376)"]
    def first(token):   # the token's first call, with any spacing before its "(" or around a "." (next (, ASSETS . fetch()
        pat = r"\s*\.\s*".join(map(re.escape, token[:-1].split("."))) + r"\s*\("
        hit = re.search(r"(?<![\w$])" + pat, code)
        return hit.start() if hit else -1
    if re.search(r"""\[\s*(["'`])\s*\1\s*\]\s*\(""", code[:at]):   # context["next"](): what it calls can't be read, so fail closed
        return [f"functions/_middleware.js: a call by a computed name (x[\"name\"]()) comes before runRequired, so the order can't be read (site-kit#393)"]
    early = sorted(t for t in BEFORE_REQUIRED if 0 <= first(t) < at)
    if early:
        return [f"functions/_middleware.js: {', '.join(early)} comes before runRequired, so a page required plugin {who} guards could be served first (site-kit#376)"]
    return []


def pattern_matches(pattern, repo):
    return bool(REPO_PATTERN.fullmatch(pattern)) and re.fullmatch(re.escape(pattern[:-1]) + r"[a-z0-9-]+", repo) is not None


def site_for(sites, repo):
    """(the catalog's site for this repository, or None; a problem, or None). An exact repo wins; else the one pattern that
    matches it. Two patterns matching one repository is a problem, never a guess."""
    entries = [(n, i) for n, i in sites.items() if isinstance(i, dict)] if isinstance(sites, dict) else []
    exact = [n for n, i in entries if i.get("repo") == repo]
    if exact:
        return exact[0], None
    matched = [(n, i) for n, i in entries if isinstance(i.get("repo_pattern"), str) and pattern_matches(i["repo_pattern"], repo)]
    for n, i in matched:
        x = i.get("repo_exclude", [])
        if not (isinstance(x, list) and all(isinstance(r, str) for r in x)):
            # Fail closed (mi-dev-1 on #169): an exclude list of the wrong shape must not let an excluded repo back in.
            return None, f'site "{n}": repo_exclude is not a list of repositories, so {repo} cannot be placed; the catalog is broken'
    hits = sorted(n for n, i in matched if repo not in i.get("repo_exclude", []))
    if len(hits) > 1:
        return None, f"repository {repo} matches more than one repo_pattern in the site-kit catalog ({', '.join(hits)})"
    return (hits[0] if hits else None), None


def _memory(root):
    """Every file under .agent/memory/ the site agent would never read, by its name (site-kit#255)."""
    # git keeps a symlink as one link entry, so the site agent reads nothing through one: a link anywhere is memory no one reads
    for rel in (".agent", ".agent/memory"):
        if (root / rel).is_symlink():
            return [f"{rel} is a symlink: the site agent reads memory only from the repo itself"]
    base = root / ".agent" / "memory"
    if not base.is_dir():
        return []
    out = []
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            out.append(f"{rel} is a symlink: the site agent reads memory only from the repo itself")
            continue
        if p.is_dir() or p.name == ".gitkeep":
            continue
        if not (MEMORY_NOTE.match(rel) or MEMORY_MONTH.match(rel)):
            out.append(f"{rel} is a memory file the site agent never reads: name it .agent/memory/YYYY-MM/YYYY-MM-DD-HHMMSS-<8 hex>.md (site-kit#255)")
    return out


def _ontology(root):
    """site-kit#757: every code_ref of the synced ontology checked at sync (in docs.lock's code_refs), and the file as synced."""
    path, lock_path = root / "data" / "docs" / "ontology.json", root / ".sitekit" / "docs.lock"
    if not path.is_file():
        return []
    try:
        raw = path.read_bytes()
        refs = {c for t in json.loads(raw)["things"] for c in t["code_refs"]}
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as e:
        return [f"data/docs/ontology.json or .sitekit/docs.lock can't be read ({e}): run scripts/docs_sync.py sync (site-kit#757)"]
    if (lock.get("files") or {}).get("ontology.json") != hashlib.sha256(raw).hexdigest():
        return ["data/docs/ontology.json differs from .sitekit/docs.lock: it is changed in the KB, then synced (site-kit#757)"]
    locked = lock.get("code_refs")
    if not (isinstance(locked, dict) and all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v) for v in locked.values())):
        return [".sitekit/docs.lock has no code_refs checked at a commit: run scripts/docs_sync.py sync (site-kit#757)"]
    return ([f"ontology.json's code_ref {r} was never checked at sync: run scripts/docs_sync.py sync (site-kit#757)" for r in sorted(refs - set(locked))]
            + [f".sitekit/docs.lock checked {r}, which ontology.json no longer names: run scripts/docs_sync.py sync (site-kit#757)" for r in sorted(set(locked) - refs)])


def brain(root):
    """Only the brain (site-kit#255): SOUL.md and its style guide at the default paths, and memory the site agent can read. For a
    site that is not a site_sync site (no catalog entry or features.json), such as one that vendors only site-kit's checks."""
    root = pathlib.Path(root)
    return _soul(root, BRAIN_DEFAULTS) + _memory(root)


def _committed_build(root, f):
    """site-kit#697: a site that commits a generated functions/_plugins.js (its build's own "Generated by" header) must name
    the command that writes it as "committed_build", so a release that changes its plugins is labelled needs-build (site-kit#657)
    and is not merged until the owner has rebuilt. Without it the rollout cannot tell, and the PR goes red at the site's CI."""
    text, err = _text(root / "functions" / "_plugins.js")
    if err or text is None or "Generated by" not in "".join(text.splitlines(keepends=True)[:2]):
        return []
    build = f.get("committed_build")
    if isinstance(build, str) and build.strip():
        return []
    return ['functions/_plugins.js is a generated build committed to the repo, but .sitekit/features.json names no "committed_build": '
            'add the command that writes it (like "python3 scripts/build.py"), so a release that changes its plugins is held for a '
            'rebuild (site-kit#697)']


def check(root, catalog, site=None):
    """Everything wrong with the site at `root` against the catalog, as a list of messages; empty means it passes."""
    root = pathlib.Path(root)
    if not isinstance(catalog, dict):
        return ["the catalog is not a JSON object"]
    f, problems = _features(root)
    if f is None:
        return problems
    site = site or f["site"]
    sites = catalog.get("sites")
    reg = sites.get(site) if isinstance(sites, dict) else None
    if not isinstance(reg, dict):
        return [f'site "{site}" is not in the site-kit catalog (catalog/sites.json): the site-kit owner registers a site first']
    if f["site"] != site:
        problems.append(f'.sitekit/features.json says the site is "{f["site"]}" but this repository is "{site}" in the catalog')
    problems += _soul(root, f)
    problems += _memory(root)
    problems += _ontology(root)
    problems += _post_images(root, f)
    problems += _heroes(root, f)
    problems += _cast(root, f)
    problems += _committed_build(root, f)
    problems += _public_comments(root, f)
    baseline = reg.get("baseline") if isinstance(reg.get("baseline"), dict) else {}
    approved = {(a.get("ref"), a.get("kind"), a.get("name")) for a in (reg.get("approved") if isinstance(reg.get("approved"), list) else []) if isinstance(a, dict)}
    listed = {(e["kind"], e["name"]): e for e in f.get("site_only", [])}
    seen = set()
    way_out = ("it is not in the site-kit catalog: open a plugin proposal issue in site-kit; once the owner approves it for this site, "
               "list it in .sitekit/features.json as site-only with the proposal's ref (or reuse a plugin from CATALOG.md)")

    def verdict(kind, name, catalogued, extra=""):
        seen.add((kind, name))
        e = listed.get((kind, name))
        if catalogued:
            if e:
                problems.append(f"{label(kind)} {name}: the catalog now has it; remove it from site_only in .sitekit/features.json")
            return
        if not e:
            problems.append(f"{label(kind)} {name} {extra or way_out}")
        elif e["proposal"] == "existing":
            if name not in (baseline.get(kind + "s") or []):
                problems.append(f'{label(kind)} {name}: "existing" covers only what the site had when it adopted the rule (its baseline in site-kit); '
                                f"this is new: open a plugin proposal")
            elif not e.get("why"):
                problems.append(f'{label(kind)} {name}: a site-only entry needs a "why"')
        elif (e["proposal"], kind, name) not in approved:
            problems.append(f"{label(kind)} {name}: proposal {e['proposal']} is not approved for this site and feature "
                            f"(the site-kit owner adds it to this site's approved list in catalog/sites.json)")
        elif not e.get("why"):
            problems.append(f'{label(kind)} {name}: a site-only entry needs a "why"')

    # plugins: scanned always, from plugins/ and the declared directory; matched by the hash of their files
    by_plugin = {p.get("name"): p for p in (catalog.get("plugins") if isinstance(catalog.get("plugins"), list) else []) if isinstance(p, dict)}
    verified = set()
    registered = reg.get("plugins") if isinstance(reg.get("plugins"), dict) else {}
    pdirs = {root / "plugins", root / f["plugins_dir"]}
    if not (root / f["plugins_dir"]).is_dir() and f["plugins_dir"] != "plugins":
        problems.append(f'.sitekit/features.json plugins_dir "{f["plugins_dir"]}" does not exist')
    for pdir in sorted(pdirs):
        for d in sorted(p for p in pdir.iterdir() if p.is_dir()) if pdir.is_dir() else []:
            cat = by_plugin.get(d.name)
            if cat is None:
                verdict("plugin", d.name, False)
            elif d.name not in registered:
                verdict("plugin", d.name, False, "is in the catalog but this site is not registered as using it: the owner adds it to this site's plugins in site-kit's catalog/sites.json")
            elif _release(carried := _vendored_version(d)) and registered[d.name] != carried:
                # site-kit#547 (mi-dev-3 on #556): the line is held to the version the site's own plugin.json names, older or
                # current; a copy with no release version (none, or "9.0.0-fork") is caught by its hash below
                # mi-dev-1 on #556: a shared registration (no repo of its own, like foo-customer) can't equal every site it
                # covers, so that site syncs to the line; a site's own line moves to what the site carries.
                fix = (f"kit-sync this site to {registered[d.name]}; the shared line stays" if not reg.get("repo")
                       else "the site-kit owner moves the registration to what the site carries")
                verdict("plugin", d.name, False, f"is registered as {registered[d.name]} in site-kit's catalog/sites.json ({site}) but this site "
                        f"carries {carried}: {fix}")
            elif _hash_or_none(d) != cat.get("hash"):
                verdict("plugin", d.name, False, "differs from the catalog's copy (edited, forked or out of date): run kit-sync for the current version, and change a plugin in site-kit, never in the site")
            else:
                verdict("plugin", d.name, True)
                if d.parent == root / "plugins":
                    verified.add(d.name)

    carried_dirs = {d.name for pdir in pdirs if pdir.is_dir() for d in pdir.iterdir() if d.is_dir()}
    # site-kit#547: a line for a plugin the site doesn't carry isn't true either. Only for a registration with its own repo: a
    # shared one (foo-customer, every foo-* repo) lists what its sites may carry, and each carries its own subset.
    for name in sorted(set(registered) - carried_dirs) if reg.get("repo") else []:
        problems.append(f"plugin {name} is registered as {registered[name]} in site-kit's catalog/sites.json ({site}) but this site carries no "
                        f"plugins/{name}: the site-kit owner removes the registration, or the site vendors the plugin")

    problems += _required_first(root, verified)
    problems += _required_built(root, verified)

    # functions: scanned always from functions/, and from any other declared directory. "functions_dirs": [] is for a static site
    # with no Pages Functions (eventpresser#831): only when the catalog registers no plugin for it and it carries none, since every
    # plugin's edge code runs from functions/. functions/ is still scanned either way, so naming none never hides a function.
    if not f["functions_dirs"] and (registered or carried_dirs):
        problems.append('.sitekit/features.json "functions_dirs" is empty, but this site has plugins ('
                        + ", ".join(sorted(set(registered) | carried_dirs)) + '): name its functions folder, where their edge code runs')
    fdirs = {root / "functions"} | {root / d for d in f["functions_dirs"]}
    for d in f["functions_dirs"]:
        if not (root / d).is_dir():
            problems.append(f'.sitekit/features.json functions_dirs "{d}" does not exist')
    for fdir in sorted(fdirs):
        for rel in _routes(fdir, root, verified, root / "plugins") if fdir.is_dir() else []:
            verdict("function", rel, False)

    # Cloudflare Pages "advanced mode": a _worker.js (a file or a folder) or a _routes.json anywhere in the repository serves requests
    # without a functions/ file, so each is a function the site has to account for (a build output folder is where they live).
    walk_errors, routes = [], []
    for dirpath, dirnames, filenames in os.walk(root, onerror=walk_errors.append):
        if pathlib.Path(dirpath) == root:    # only the top-level .git is skipped; node_modules is scanned (CI checks out a clean tree, and
            dirnames[:] = [d for d in dirnames if d != ".git"]    # wrangler.toml could point the Pages output folder inside it)
        for d in sorted(dirnames):
            if (pathlib.Path(dirpath) / d).is_symlink():
                problems.append(f"{(pathlib.Path(dirpath) / d).relative_to(root).as_posix()} is a symlink to a folder: the check does not follow it, so it cannot see what is behind it")
        for name in sorted(dirnames + filenames):
            if name in ("_worker.js", "_routes.json"):
                verdict("function", (pathlib.Path(dirpath) / name).relative_to(root).as_posix(), False)
        routes += [pathlib.Path(dirpath) / n for n in sorted(filenames) if n == "_routes.json"]
    problems += _members(root, verified, routes)

    if (root / ".gitmodules").exists():
        problems.append(".gitmodules: CI does not fetch submodules, so the check cannot see the code inside them (a submodule can hold functions/ or a worker)")
    problems += [f"{e.filename} could not be read ({e.strerror}): the check cannot see what is in it" for e in walk_errors]

    # page types
    tf = f["page_types_file"]
    types = []
    listed_here = [t.get("name") for t in (catalog.get("page_types") if isinstance(catalog.get("page_types"), list) else []) if isinstance(t, dict) and site in (t.get("sites") if isinstance(t.get("sites"), list) else [])]
    if tf is None:
        if listed_here:
            problems.append(f'.sitekit/features.json page_types_file is null but the catalog lists page types for this site ({", ".join(sorted(map(str, listed_here)))}): name the file that holds them')
        if (root / "data" / "types.json").is_file():
            problems.append('.sitekit/features.json page_types_file is null but data/types.json exists: name it')
    elif not (root / tf).is_file():
        problems.append(f'.sitekit/features.json page_types_file "{tf}" does not exist (use null for a site with no page types)')
    else:
        text, err = _text(root / tf)
        try:
            data = json.loads(text) if not err else None
        except json.JSONDecodeError:
            data = None
        if not isinstance(data, dict):
            problems.append(f"{tf} must be a JSON object keyed by page-type name")
        else:
            types = sorted(data)
    have = set(listed_here)
    for t in types:
        verdict("page_type", t, t in have)

    for (kind, name), e in sorted(listed.items()):
        if (kind, name) not in seen:
            problems.append(f"{label(kind)} {name}: listed as site-only but no longer in the site; remove it from .sitekit/features.json")
    return problems


def main(argv):
    def arg(flag):
        if flag in argv:
            i = argv.index(flag)
            return argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("--") else ""
        return None
    cat_path, repo, root = arg("--catalog"), arg("--repo"), arg("--root")
    served = arg("--served")
    if served is not None:
        # site-kit#735: only the comment rule, on the folder a deploy is about to publish, after the site's build
        if cat_path is not None or repo is not None or "--brain" in argv or root == "" or not served or served.startswith("/") \
                or ".." in pathlib.PurePosixPath(served).parts:
            print("usage: site_check.py --served DIR [--root DIR]   (the built folder the deploy publishes, relative to the site)")
            return 2
        base = pathlib.Path(root or ".")
        problems = _public_comments(base, {"public_comments": served}, served=True)
        feats, _ = _features(base)   # site-kit#519: a site whose hero_every_page names this folder has its heroes read here too
        if isinstance(feats, dict) and feats.get("hero_every_page") == served:
            problems += _heroes(base, feats, served=True)
        if isinstance(feats, dict) and feats.get("cast_bylines") == served:   # site-kit#521: the bylines, the same way
            problems += _cast(base, feats, served=True)
        for p in problems:
            print(f"FAIL {p}")
        print("site_check --served: " + ("OK" if not problems else f"{len(problems)} problem(s): a served file is public (site-kit#735), with hero_every_page every page opens with a hero (site-kit#519), and with cast_bylines every byline is a cast author (site-kit#521)."))
        return 1 if problems else 0
    if "--brain" in argv and (cat_path is not None or repo is not None):
        print("usage: site_check.py --brain [--root DIR] runs only the brain checks; with --catalog or --repo, run the full check without --brain")
        return 2
    if "--brain" in argv and root != "":
        problems = brain(root or ".")
        for p in problems:
            print(f"FAIL {p}")
        print("site_check --brain: " + ("OK" if not problems else f"{len(problems)} problem(s): a site has its brain (site-kit#255; scripts/brain.py new writes one)."))
        return 1 if problems else 0
    if not cat_path or not repo or root == "":
        print("usage: site_check.py --catalog catalog.json --repo owner/name [--root DIR]   (--repo names the site from the catalog's registry; CI passes $GITHUB_REPOSITORY)")
        print("       site_check.py --brain [--root DIR]   (only SOUL.md, its style guide and readable memory names, for a site with no catalog entry)")
        print("       site_check.py --served DIR [--root DIR]   (the comment rule and, with hero_every_page or cast_bylines naming it, the heroes and bylines, on a built folder after the deploy's build)")
        return 2
    try:
        catalog = json.loads(pathlib.Path(cat_path).read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as err:
        print(f"site_check: the catalog {cat_path} cannot be read: {err}")
        return 2
    sites = catalog.get("sites") if isinstance(catalog, dict) else None
    site, ambiguous = site_for(sites, repo)
    if ambiguous:
        print(f"FAIL {ambiguous}")
        return 1
    if site is None:
        print(f"FAIL repository {repo} is not a site in the site-kit catalog (catalog/sites.json)")
        return 1
    problems = check(pathlib.Path(root or "."), catalog, site)
    for p in problems:
        print(f"FAIL {p}")
    print("site_check: " + ("OK" if not problems else f"{len(problems)} problem(s). The fix is a linked, approved proposal, never turning this check off."))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
