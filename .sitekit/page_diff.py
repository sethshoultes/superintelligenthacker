#!/usr/bin/env python3
"""page_diff.py (site-kit#786): does a site-kit rollout change any built page? Run in the site's own CI, never on the box.

    python3 -I .sitekit/page_diff.py        in the site's root, checked out at the pull request's merge commit

Vendored into the site by site_sync.py and run by its workflow (templates/page-diff.yml) on the rollout's pull requests. It
builds the merge commit's first parent (the base branch as GitHub merged it) and the merge commit, each in its own git
worktree, with the site's own build command, and compares the two built folders. The site names both in .sitekit/features.json:

    "page_build": {"command": "python3 skills/site-templates/build.py ... --out dist", "out": "dist"}

The answer is one GitHub Actions annotation titled `page-diff` on the job's check run, which the rollout job reads (rollout.py
page_diff_state) on the pull request's exact head:
- `no page differs from <base sha>`: every built file but a few text twins is byte-identical, and both sides built pages, so
  the designer hold drops (the lead's ruling on #786). The non-author approve still gates the merge, as on every rollout.
- `pages differ: <files>`: the hold stays, and the designer reads only those files.
- anything else (no page_build, a build that fails, a folder that isn't there): the hold stays, and the note says why.

Every built file counts as a page (Fable on #787: an extensionless page, _redirects or _headers changes what a visitor gets)
except the text twins agents and crawlers read (NOT_PAGES: llms.txt, llms-full.txt, robots.txt, the sitemaps, Markdown twins),
which are listed, not counted. A security.txt's Expires line moves with every build and is ignored. A side that built no page
file at all (an empty folder, a build that wrote somewhere else) keeps the hold. The job always ends green: a difference is an answer,
never a failure, so it never holds the merge on its own. Standard library only.
"""
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import signal
import tempfile

TITLE = "page-diff"
SAME = "no page differs from"
NOT_PAGES = re.compile(r"(?:^|.*/)(?:llms\.txt|llms-full\.txt|robots\.txt|sitemap[A-Za-z0-9_-]*\.xml)\Z|.*\.md\Z")
SECURITY_TXT = {"security.txt", ".well-known/security.txt"}
#: a built folder, relative to the site: no leading /, no .. segment, no character a shell or an annotation would read
OUT = re.compile(r"(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+/?\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
EXPIRES = re.compile(rb"^Expires:.*$", re.M | re.I)
BUILD_TIMEOUT = 480   # two builds and the checkout fit in templates/page-diff.yml's 25 minutes
LISTED = 20


def config(root, ref=None):
    """(command, out) from .sitekit/features.json "page_build", or (None, why). With `ref`, the file as committed at that
    commit (site-kit#798: the build command comes from the base, never from the head being judged)."""
    f = pathlib.Path(root) / ".sitekit" / "features.json"
    if ref is None:
        if f.is_symlink():
            return None, ".sitekit/features.json is a link"
        try:
            features = json.loads(f.read_text())
        except (OSError, ValueError) as e:
            return None, f".sitekit/features.json can't be read ({e.__class__.__name__})"
    else:
        entry = subprocess.run(["git", "-C", str(root), "ls-tree", ref, ".sitekit/features.json"], capture_output=True, text=True).stdout.split()
        if not entry:
            return None, f".sitekit/features.json isn't in {ref[:7]}"
        if entry[0] != "100644":
            return None, ".sitekit/features.json is a link"
        shown = subprocess.run(["git", "-C", str(root), "show", f"{ref}:.sitekit/features.json"], capture_output=True, text=True)
        try:
            features = json.loads(shown.stdout) if shown.returncode == 0 else None
        except ValueError as e:
            return None, f".sitekit/features.json can't be read ({e.__class__.__name__})"
        if features is None:
            return None, ".sitekit/features.json can't be read"
    pb = features.get("page_build") if isinstance(features, dict) else None
    if pb is None:
        return None, 'no "page_build" in .sitekit/features.json'
    if not (isinstance(pb, dict) and set(pb) == {"command", "out"} and isinstance(pb["command"], str) and pb["command"].strip()
            and isinstance(pb["out"], str) and OUT.fullmatch(pb["out"]) and ".." not in pb["out"].split("/")):
        return None, '"page_build" must be {"command": "<the build>", "out": "<the built folder>"}'
    return (pb["command"], pb["out"].rstrip("/")), None


def files(folder):
    """{relative path: sha256} of every regular file under folder. A link anywhere is refused: a built folder holds files."""
    out = {}
    base = pathlib.Path(folder)
    for dirpath, dirnames, filenames in os.walk(base):
        for name in dirnames + filenames:
            p = pathlib.Path(dirpath) / name
            if p.is_symlink():
                raise ValueError(f"{p.relative_to(base)} is a link")
        for name in filenames:
            p = pathlib.Path(dirpath) / name
            data = p.read_bytes()
            rel = p.relative_to(base).as_posix()
            if rel in SECURITY_TXT:
                data = EXPIRES.sub(b"", data)
            out[rel] = hashlib.sha256(data).hexdigest()
    return out


def compare(a, b):
    """(page files that differ, other files that differ), each sorted: present on one side only, or different bytes."""
    changed = sorted(p for p in set(a) | set(b) if a.get(p) != b.get(p))
    pages = [p for p in changed if not NOT_PAGES.fullmatch(p)]
    return pages, [p for p in changed if p not in pages]


def page_count(found):
    return sum(1 for p in found if not NOT_PAGES.fullmatch(p))


def build(root, ref, command, out, work):
    """Check `ref` out in its own worktree under `work`, run the site's build there, and return the built folder's files."""
    tree = pathlib.Path(work) / ref[:12]
    subprocess.run(["git", "-C", str(root), "worktree", "add", "--detach", "--force", str(tree), ref], check=True,
                   capture_output=True)
    try:
        # its own session, so a timeout kills every process the build started, not just bash (Fable on #787)
        proc = subprocess.Popen(["bash", "-c", command], cwd=tree, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"), start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=BUILD_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise RuntimeError(f"the build at {ref[:7]} took longer than {BUILD_TIMEOUT} s")
        if proc.returncode:
            tail = (stderr or stdout).strip().splitlines()[-1:] or ["no output"]
            raise RuntimeError(f"the build at {ref[:7]} failed: {tail[0][:200]}")
        folder = tree
        for part in pathlib.PurePosixPath(out).parts:   # every part of the path, not only the last (Fable on #787)
            folder = folder / part
            if folder.is_symlink():
                raise RuntimeError(f"{out}/ at {ref[:7]} goes through a link")
        if not folder.is_dir():
            raise RuntimeError(f"the build at {ref[:7]} wrote no {out}/ folder")
        found = files(folder)
        if not page_count(found):
            raise RuntimeError(f"the build at {ref[:7]} wrote no page into {out}/")
        return found
    finally:
        subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", str(tree)], capture_output=True)


def annotate(level, message):
    """One GitHub Actions annotation on this job's check run, the line the rollout job reads."""
    clean = message.replace("%", "%25").replace("\r", "").replace("\n", " ")
    print(f"::{level} title={TITLE}::{clean}")


def parents(root):
    """(first parent, HEAD) of the checked-out merge commit, or None when HEAD isn't a merge with two parents."""
    line = subprocess.run(["git", "-C", str(root), "rev-list", "--parents", "-n", "1", "HEAD"], capture_output=True, text=True).stdout.split()
    return (line[1], line[0]) if len(line) == 3 and all(SHA.fullmatch(s) for s in line) else None


def run(root):
    pair = parents(root)
    if not pair:
        annotate("warning", "the checkout isn't the pull request's merge commit, so the designer hold stays")
        return 0
    base, head = pair
    cfg, why = config(root, base)   # site-kit#798: the base's build command, so the head can't pick what judges it
    if not cfg:
        annotate("notice", f"{why}, so the designer hold stays")
        return 0
    if config(root, head)[0] != cfg:
        annotate("notice", 'this pull request changes "page_build", so the designer hold stays')
        return 0
    command, out = cfg
    with tempfile.TemporaryDirectory(prefix="page-diff-") as work:
        try:
            before, after = build(root, base, command, out, work), build(root, head, command, out, work)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            annotate("warning", f"{e}, so the designer hold stays")
            return 0
    pages, other = compare(before, after)
    for p in other[:LISTED]:
        print(f"not a page, differs: {p}")
    if pages:
        shown = ", ".join(pages[:LISTED]) + (f" and {len(pages) - LISTED} more" if len(pages) > LISTED else "")
        annotate("notice", f"pages differ: {shown}")
    else:
        annotate("notice", f"{SAME} {base}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("usage: python3 -I .sitekit/page_diff.py   (in the site's root, at the pull request's merge commit)")
    sys.exit(run(pathlib.Path.cwd()))
