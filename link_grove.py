"""Find broken local Markdown links, unknown heading anchors and unreachable pages."""

import argparse
import html
import json
import os
import re
import sys
import unicodedata
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit


SKIP = {".git", ".venv", "node_modules", "vendor", "__pycache__"}
DOC_TYPES = {".md", ".markdown"}
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+|$)(.*)")
BOOKMARK = re.compile(r"""<(?:a|h[1-6])\b[^>]*?\b(?:id|name)=["']([^"']+)["']""", re.I)
INLINE_CODE = re.compile(r"(?<!\x60)(\x60+)(?!\x60)(.+?)\1(?!\x60)")
LABEL = r"((?:\\.|[^\[\]\\]|\[[^\]]*\])*)"
DEST = r"(<[^>]*>|(?:\\.|[^()\s\\]|\([^()\s]*\))*)"
TITLE = r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?"""
INLINE = re.compile(r"(?<!\\)!?\[" + LABEL + r"\]\(\s*" + DEST + TITLE + r"\s*\)")
DEFINITION = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*" + DEST + TITLE + r"\s*$")
REFERENCE = re.compile(r"(?<!\\)!?\[" + LABEL + r"\]\[([^\]]*)\]")


@dataclass(frozen=True)
class Issue:
    page: str
    line: int
    target: str
    reason: str


@dataclass
class Document:
    bookmarks: set
    links: list
    undefined: list


def visible_lines(text):
    """Discard fenced code, indented code and HTML comments, preserving line numbers."""
    fence = None
    comment = False
    for n, line in enumerate(text.splitlines(), 1):
        if fence:
            if re.fullmatch(r" {0,3}" + fence + fence[0] + r"*[ \t]*", line):
                fence = None
            continue
        start = FENCE.match(line)
        if start and not comment:
            fence = start[1]
            continue
        if line.startswith(("    ", "\t")) and not comment:
            continue
        output = ""
        while line:
            if comment:
                _, end, line = line.partition("-->")
                comment = not end
            else:
                chunk, start, line = line.partition("<!--")
                output += chunk
                comment = bool(start)
        yield n, output


def slug(title):
    title = INLINE.sub(lambda match: match[1], title)
    title = re.sub(r"<[^>]*>", "", title)
    title = re.sub(r"(?<!\w)_([^_]+)_(?!\w)", r"\1", title)
    title = html.unescape(title).strip().lower()
    return "".join("-" if c == " " else c for c in title
                   if c in "-_ " or unicodedata.category(c)[0] in "LNM")


def destination(raw):
    if raw.startswith("<") and raw.endswith(">"):
        raw = raw[1:-1]
    return html.unescape(re.sub(r"\\([()\\])", r"\1", raw))


def ref_key(name):
    return " ".join(name.split()).casefold()


def parse(text):
    bookmarks = set()
    definitions = {}
    refs, links = [], []
    for n, raw in visible_lines(text):
        line = INLINE_CODE.sub("", raw)
        heading = HEADING.match(raw)
        if heading:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", heading[1])
            stem = slug(title)
            candidate = stem
            suffix = 0
            while candidate in bookmarks:
                suffix += 1
                candidate = f"{stem}-{suffix}"
            if candidate:
                bookmarks.add(candidate)
        bookmarks.update(BOOKMARK.findall(line))
        definition = DEFINITION.fullmatch(line)
        if definition:
            definitions.setdefault(ref_key(definition[1]), destination(definition[2]))
            continue
        for match in INLINE.finditer(line):
            links.append((n, destination(match[2])))
        for match in REFERENCE.finditer(line):
            refs.append((n, ref_key(match[2] or match[1])))
    undefined = []
    for n, key in refs:
        if key in definitions:
            links.append((n, definitions[key]))
        else:
            undefined.append((n, key))
    return Document(bookmarks, sorted(links), undefined)


def directory_page(path):
    if path.is_dir():
        for filename in ("README.md", "index.md"):
            if (path / filename).is_file():
                return path / filename
    return path


def require_local(path, root):
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("outside root")
    return resolved


def resolve_link(root, page, raw, docs):
    """Return relative file URL target, None for a remote, or raise on a broken link."""
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc or raw.startswith("//"):
        return None
    path = unquote(parts.path, errors="strict")
    fragment = unquote(parts.fragment, errors="strict")
    if not path:
        candidate = root / page
    elif path.startswith("/"):
        candidate = root / path.lstrip("/")
    else:
        candidate = (root / page).parent / path
    candidate = require_local(candidate, root)
    target = require_local(directory_page(candidate), root)
    if not target.exists():
        raise ValueError("missing path")
    target_name = target.relative_to(root).as_posix()
    if fragment and target.suffix.lower() in DOC_TYPES:
        if target_name not in docs:
            raise ValueError("target not scanned")
        if fragment not in docs[target_name].bookmarks:
            raise ValueError("missing anchor")
    return target_name


def check(root, entry=None):
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    docs = {}

    def fail(exc):
        raise exc

    for folder, dirs, filenames in os.walk(root, onerror=fail):
        dirs[:] = sorted(d for d in dirs if d not in SKIP)
        for filename in sorted(filenames):
            path = Path(folder, filename)
            if path.suffix.lower() in DOC_TYPES and not path.is_symlink() and path.is_file():
                docs[path.relative_to(root).as_posix()] = parse(path.read_text(encoding="utf-8-sig"))
    if not docs:
        raise ValueError("no Markdown pages found")
    issues, edges = [], set()
    total = 0
    for page, doc in docs.items():
        for line, name in doc.undefined:
            issues.append(Issue(page, line, name, "undefined reference"))
        for line, raw in doc.links:
            try:
                target = resolve_link(root, page, raw, docs)
            except (ValueError, OSError, RuntimeError) as exc:
                reason = str(exc) if str(exc) in {
                    "outside root", "missing path", "missing anchor", "target not scanned"
                } else "invalid target"
                issues.append(Issue(page, line, raw, reason))
                total += 1
                continue
            if target is not None:
                total += 1
                if target in docs and target != page:
                    edges.add((page, target))
    issues.sort(key=lambda item: (item.page, item.line))
    if entry:
        start = require_local(root / entry, root).relative_to(root).as_posix()
        if start not in docs:
            raise ValueError("entry must be a scanned Markdown page")
        children = {page: [] for page in docs}
        for left, right in edges:
            children[left].append(right)
        reached = {start}
        queue = deque([start])
        while queue:
            for child in children[queue.popleft()]:
                if child not in reached:
                    queue.append(child)
                    reached.add(child)
        for page in sorted(set(docs) - reached):
            issues.append(Issue(page, 0, start, "unreachable page"))
    return {"pages": sorted(docs), "links": total, "edges": sorted(edges),
            "issues": [asdict(d) for d in issues]}


def dot(report):
    def quote(value):
        return json.dumps(value, ensure_ascii=False)

    broken = {issue["page"] for issue in report["issues"]}
    yield "digraph documentation {"
    yield "  rankdir=LR;"
    yield '  node [shape=box style="filled,rounded" fillcolor="#c8f4e4"];'
    for page in report["pages"]:
        style = ' [fillcolor="#ffdcc5"]' if page in broken else ""
        yield f"  {quote(page)}{style};"
    for source, target in report["edges"]:
        yield f"  {quote(source)} -> {quote(target)};"
    yield "}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path.cwd())
    parser.add_argument("--entry", help="relative page from which to test reachability")
    parser.add_argument("--format", choices=["text", "json", "dot"], default="text")
    args = parser.parse_args(argv)
    try:
        report = check(args.root, args.entry)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"link-grove: {exc}", file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.format == "dot":
        print("\n".join(dot(report)))
    else:
        for item in report["issues"]:
            location = item["page"] + (":" + str(item["line"]) if item["line"] else "")
            print(f"{location}  {item['reason']}  {item['target']!r}")
        print(f"{len(report['pages'])} pages | {report['links']} local links | "
              f"{len(report['issues'])} issues")
    return int(bool(report["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
