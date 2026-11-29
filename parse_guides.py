"""Split saved guide pages into chunks, one per section.

Preview without touching the database: python parse_guides.py <folder>
"""

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

# About 200 tokens, which leaves room under the embedding model's limit of 256.
MAX_CHARS = 700
# A leftover shorter than this joins the chunk before it, which may then reach
# MAX_CHARS plus this much.
MIN_CHARS = 250
# Headings of sections that repeat the others, or that we choose not to serve.
SKIP_SECTIONS = {"roms, roms, roms", "quick recap", "wrapping up"}
# Drops this section's own text but keeps its subsections.
SKIP_TEXT = {"where do you find roms?"}
# Other names people type for a system, added to the chunks about it.
ALIASES = [
    (r"playstation 1\b", "PS1, PSX"),
    (r"playstation 2\b", "PS2"),
    (r"playstation 3\b", "PS3"),
    (r"playstation 4\b", "PS4"),
    (r"playstation portable", "PSP"),
    (r"playstation vita", "PS Vita"),
    (r"nintendo switch", "Switch, NS"),
    (r"nintendo 64", "N64"),
    (r"nintendo 3ds", "3DS"),
    (r"nintendo ds\b", "NDS"),
    (r"wii u", "WiiU"),
    (r"gamecube", "GameCube, GC, NGC"),
    (r"xbox 360", "X360"),
]
VOID = {"area", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
IGNORED = {"figure", "iframe", "nav", "noscript", "script", "style", "svg"}
IGNORED_CLASSES = {"jrh-toc", "callout-buy"}
HEADINGS = {"h2": 2, "h3": 3, "h4": 4}


class Node:
    def __init__(self, tag, attrs):
        self.tag = tag
        self.attrs = {name: value or "" for name, value in attrs}
        self.children = []

    @property
    def classes(self):
        return set(self.attrs.get("class", "").split())

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def text(self):
        if self.tag == "br":
            return " "
        if self.tag in IGNORED:
            return ""
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.root = Node("root", [])
        self.open = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs)
        self.open[-1].children.append(node)
        if tag not in VOID:
            self.open.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.open) - 1, 0, -1):
            if self.open[index].tag == tag:
                del self.open[index:]
                return

    def handle_data(self, data):
        self.open[-1].children.append(data)


def clean(text):
    return " ".join(text.split())


def links_in(node):
    return [
        n.attrs["href"]
        for n in node.walk()
        if n.tag == "a" and n.attrs.get("href", "").startswith("http")
    ]


def events(node):
    """Yield headings, paragraphs and lists in reading order."""
    for child in node.children:
        if not isinstance(child, Node):
            continue
        if child.tag in IGNORED or child.classes & IGNORED_CLASSES:
            continue
        if child.tag in HEADINGS:
            yield "heading", child, clean(child.text())
        elif child.tag in ("ul", "ol"):
            items = [clean(li.text()) for li in child.children if getattr(li, "tag", "") == "li"]
            marks = [f"{n}." if child.tag == "ol" else "-" for n in range(1, len(items) + 1)]
            yield "list", child, "\n".join(f"{m} {i}" for m, i in zip(marks, items) if i)
        elif child.tag == "p":
            yield "text", child, clean(child.text())
        else:
            yield from events(child)


def sections(body):
    """Group the page under its top-level headings, with their subsections."""
    found = []
    for kind, node, text in events(body):
        level = HEADINGS.get(node.tag) if kind == "heading" else None
        if level == 2:
            found.append({"heading": text, "anchor": node.attrs.get("id", ""), "parts": []})
            found[-1]["parts"].append(
                {"heading": "", "anchor": "", "standalone": False, "blocks": []}
            )
        elif not found:
            continue  # Anything before the first heading is page furniture.
        elif level:
            # Collapsible items and FAQ questions are separate topics.
            standalone = bool(
                node.classes & {"jrh-accordion-item__heading", "rank-math-question"}
            )
            found[-1]["parts"].append(
                {
                    "heading": text,
                    "anchor": node.attrs.get("id", ""),
                    "standalone": standalone,
                    "blocks": [],
                }
            )
        elif text:
            found[-1]["parts"][-1]["blocks"].append((kind, text, links_in(node)))
    return found


def units(parts):
    """Join what must stay together: a list or heading with its lead-in."""
    result = []
    glue_next = False
    for part in parts:
        blocks = list(part["blocks"])
        if part["heading"] and blocks:
            blocks.insert(0, ("subheading", part["heading"], []))
        for kind, text, links in blocks:
            if result and (glue_next or kind == "list"):
                result[-1][0] += "\n" + text
                result[-1][1] += links
            else:
                result.append([text, list(links)])
            glue_next = kind == "subheading" or text.endswith(":")
    return result


def pack(items):
    """Fill chunks up to MAX_CHARS without splitting a unit."""
    packed = []
    for text, links in items:
        if packed and len(packed[-1][0]) + len(text) < MAX_CHARS:
            packed[-1][0] += "\n" + text
            packed[-1][1] += links
        else:
            packed.append([text, list(links)])
    index = 1
    while index < len(packed):
        before, (text, links) = packed[index - 1], packed[index]
        if len(text) < MIN_CHARS and len(before[0]) + len(text) < MAX_CHARS + MIN_CHARS:
            before[0] += "\n" + text
            before[1] += links
            del packed[index]
        else:
            index += 1
    return packed


def split_section(section):
    """Return (heading path, anchor, text, links) for each chunk of a section."""
    name = section["heading"]
    if name.lower() in SKIP_SECTIONS:
        return []
    parts = [dict(p) for p in section["parts"]]
    anchor = section["anchor"]
    if name.lower() in SKIP_TEXT:
        # Name what is left after its subsection, not the text we dropped.
        parts = parts[1:]
        if not parts:
            return []
        name, anchor = parts[0]["heading"], parts[0]["anchor"]
        parts[0]["heading"] = ""
    whole = units(parts)
    size = sum(len(text) for text, _ in whole)
    # A short section stays whole, except FAQs, where each question is its own.
    separate = any(p["standalone"] for p in parts) and (size > MAX_CHARS or name == "FAQ")
    if not separate:
        return [(name, anchor, text, links) for text, links in pack(whole)]
    chunks = []
    for part in parts:
        heading = f"{name} > {part['heading']}" if part["heading"] else name
        own = units([{**part, "heading": ""}])
        own_anchor = part["anchor"] or anchor
        chunks += [(heading, own_anchor, text, links) for text, links in pack(own)]
    return chunks


def parse_guide(html, source):
    """Return the chunks of one saved page."""
    builder = TreeBuilder()
    builder.feed(html)
    nodes = list(builder.root.walk())
    body = next((n for n in nodes if "jrh-post__body" in n.classes), None)
    if body is None:
        raise ValueError(f"{source}: no article body found")
    title = next(clean(n.text()) for n in nodes if n.tag == "h1")
    url = next((n.attrs["href"] for n in nodes if n.attrs.get("rel") == "canonical"), None)
    modified = next(
        (
            n.attrs["content"][:10]
            for n in nodes
            if n.attrs.get("property") == "article:modified_time"
        ),
        None,
    )

    chunks, seen = [], {}
    for section in sections(body):
        for heading, anchor, text, links in split_section(section):
            lines = [f"Guide: {title} > {heading}"]
            # The first line of a chunk often names the system, as well as headings.
            about = f"{heading}\n{text.splitlines()[0]}".lower()
            names = [alias for pattern, alias in ALIASES if re.search(pattern, about)]
            if names:
                lines.append(f"Also called: {', '.join(names)}")
            seen[anchor] = seen.get(anchor, 0) + 1
            suffix = f"-{seen[anchor]}" if seen[anchor] > 1 else ""
            chunks.append(
                {
                    "id": f"{source}#{anchor}{suffix}",
                    "source": source,
                    "url": f"{url}#{anchor}" if url else None,
                    "heading": heading,
                    "content": "\n".join(lines + [text]),
                    "links": list(dict.fromkeys(links)),
                    "modified": modified,
                }
            )
    return chunks


def parse_folder(folder):
    paths = sorted(Path(folder).glob("*.html"))
    return [c for p in paths for c in parse_guide(p.read_text(encoding="utf-8"), p.stem)]


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    for chunk in parse_folder(sys.argv[1]):
        print(f"\n--- {chunk['id']} ({len(chunk['links'])} links)\n{chunk['content']}")
