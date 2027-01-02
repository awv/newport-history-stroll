#!/usr/bin/env python3
"""Zero-dependency static site generator for Newport History Stroll."""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent
AREAS_DIR = ROOT / "areas"
ASSETS_DIR = ROOT / "assets"
DATA_DIR = ROOT / "data"
DIST_DIR = ROOT / "dist"
SITE_TITLE = "History Stroll"
SITE_SUBTITLE = "Newport Cornucopia"
CNAME_DOMAIN = "stroll.newportcornucopia.co.uk"

PREFIX_RE = re.compile(r"^(\d+)[-_ ]+(.+)$")


@dataclass
class Stop:
    order: int
    order_label: str
    slug: str
    title: str
    area_slug: str
    area_title: str
    source_path: Path
    output_rel: str
    body_html: str


@dataclass
class Area:
    order: int
    order_label: str
    slug: str
    title: str
    stops: List[Stop]


def parse_prefixed_name(name: str) -> Tuple[int, str, str]:
    """Return (sort_order, order_label, clean_slug) for a prefixed file/folder name."""
    match = PREFIX_RE.match(name)
    if match:
        order_label = match.group(1)
        order = int(order_label)
        slug = match.group(2).strip().lower()
        slug = re.sub(r"[\s_]+", "-", slug)
        slug = re.sub(r"[^a-z0-9-]+", "", slug).strip("-")
        return order, order_label, slug or name.lower()
    slug = re.sub(r"[\s_]+", "-", name.strip().lower())
    slug = re.sub(r"[^a-z0-9-]+", "", slug).strip("-")
    return 999999, "", slug or "item"


def slug_to_title(slug: str) -> str:
    """Convert hyphenated slug like 'st-woolos' to 'St Woolos'."""
    words = [w for w in re.split(r"[-_\s]+", slug) if w]
    return " ".join(w.capitalize() if not w.isupper() else w for w in words)


def render_inline(text: str) -> str:
    """Render inline Markdown (code, links, bold, italic) safely."""
    placeholders: List[str] = []

    def stash(fragment: str) -> str:
        idx = len(placeholders)
        placeholders.append(fragment)
        return f"\x00{idx}\x00"

    # Inline code first so contents aren't parsed further
    def repl_code(m: re.Match[str]) -> str:
        return stash(f"<code>{html.escape(m.group(1))}</code>")

    text = re.sub(r"`([^`]+)`", repl_code, text)

    # Escape raw HTML
    text = html.escape(text, quote=False)

    # Links [label](url)
    def repl_link(m: re.Match[str]) -> str:
        label = m.group(1)
        url = html.escape(m.group(2).strip(), quote=True)
        if url.startswith(("http://", "https://", "mailto:", "#", "./", "/")):
            return stash(
                f'<a href="{url}" rel="noopener noreferrer">{label}</a>'
            )
        return m.group(0)

    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", repl_link, text)

    # Bold + italic (***text*** or ___text___)
    text = re.sub(r"\*\*\*(.+?)\*\*\*", r"<strong><em>\1</em></strong>", text)
    text = re.sub(r"___(.+?)___", r"<strong><em>\1</em></strong>", text)

    # Bold (**text** or __text__)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"__(.+?)__", r"<strong>\1</strong>", text)

    # Italic (*text* or _text_)
    text = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"(?<![a-zA-Z0-9_])_(?!\s)(.+?)(?<!\s)_(?![a-zA-Z0-9_])", r"<em>\1</em>", text)

    # Restore stashed HTML fragments (allow nested inline formatting inside link labels)
    for idx, fragment in enumerate(placeholders):
        text = text.replace(f"\x00{idx}\x00", fragment)

    return text


def strip_md_formatting(text: str) -> str:
    """Strip inline Markdown markers for plain-text titles."""
    text = re.sub(r"\*\*\*(.+?)\*\*\*", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text.strip()


def is_quick_facts_heading(text: str) -> bool:
    plain = strip_md_formatting(text).lower().rstrip(":").strip()
    return plain == "quick facts"


def render_list(lines: List[str], start: int, base_indent: int) -> Tuple[str, int]:
    """Render an unordered or ordered list with optional nesting."""
    first = lines[start]
    ul_match = re.match(r"^(\s*)[-*+]\s+(.*)$", first)
    ol_match = re.match(r"^(\s*)\d+[.)]\s+(.*)$", first)
    is_ordered = ol_match is not None
    tag = "ol" if is_ordered else "ul"
    item_re = re.compile(r"^(\s*)\d+[.)]\s+(.*)$") if is_ordered else re.compile(r"^(\s*)[-*+]\s+(.*)$")

    items: List[str] = []
    i = start
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            # Allow a single blank line only if next non-empty line continues the list at same/deeper indent
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                next_line = lines[j]
                m_next = re.match(r"^(\s*)(?:[-*+]|\d+[.)])\s+", next_line)
                if m_next and len(m_next.group(1).expandtabs(4)) >= base_indent:
                    i = j
                    continue
            break

        m = item_re.match(line)
        if not m or len(m.group(1).expandtabs(4)) != base_indent:
            break

        content_parts = [m.group(2).strip()]
        i += 1
        nested_html = ""

        while i < len(lines):
            nxt = lines[i]
            if not nxt.strip():
                break
            nxt_indent = len(nxt.expandtabs(4)) - len(nxt.expandtabs(4).lstrip(" "))
            if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", nxt):
                if nxt_indent > base_indent:
                    sub, i = render_list(lines, i, nxt_indent)
                    nested_html += sub
                    continue
                else:
                    break
            elif nxt_indent > base_indent:
                content_parts.append(nxt.strip())
                i += 1
            else:
                break

        item_body = render_inline(" ".join(content_parts)) + nested_html
        items.append(f"<li>{item_body}</li>")

    return f"<{tag}>\n" + "\n".join(items) + f"\n</{tag}>", i


def render_markdown(md: str) -> Tuple[str, str]:
    """Return (extracted_h1_title, rendered_html) with Quick Facts callout support."""
    # Strip optional YAML frontmatter
    md = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", "", md, flags=re.DOTALL)
    lines = md.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    title = ""
    out: List[str] = []
    in_quick_facts = False
    quick_facts_level = 0
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Headings
        hm = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if hm:
            level = len(hm.group(1))
            raw_heading = hm.group(2).strip()

            # Close Quick Facts section when a same-or-higher heading arrives
            if in_quick_facts and level <= quick_facts_level:
                out.append("</section>")
                in_quick_facts = False

            if level == 1 and not title:
                title = strip_md_formatting(raw_heading)
                i += 1
                continue

            if is_quick_facts_heading(raw_heading):
                in_quick_facts = True
                quick_facts_level = level
                out.append('<section class="quick-facts" aria-label="Quick Facts">')
                out.append(f'<h{level} class="quick-facts-title">{html.escape(strip_md_formatting(raw_heading))}</h{level}>')
                i += 1
                continue

            # Strip outer **...** wrapper inside headings so bold-in-heading renders cleanly
            clean_heading = re.sub(r"^\*\*(.+)\*\*$", r"\1", raw_heading)
            out.append(f"<h{level}>{render_inline(clean_heading)}</h{level}>")
            i += 1
            continue

        # Horizontal rule
        if re.match(r"^(?:[-*_]\s*){3,}$", stripped):
            out.append("<hr>")
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            quote_lines: List[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            quote_html = render_markdown("\n".join(quote_lines))[1]
            out.append(f"<blockquote>{quote_html}</blockquote>")
            continue

        # Lists
        if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", line):
            indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip(" "))
            list_html, i = render_list(lines, i, indent)
            out.append(list_html)
            continue

        # Paragraph
        para_lines: List[str] = []
        while i < len(lines):
            cur = lines[i]
            cur_stripped = cur.strip()
            if not cur_stripped:
                break
            if re.match(r"^#{1,6}\s+", cur_stripped):
                break
            if cur_stripped.startswith(">"):
                break
            if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", cur):
                break
            if re.match(r"^(?:[-*_]\s*){3,}$", cur_stripped):
                break
            para_lines.append(cur_stripped)
            i += 1
        if para_lines:
            out.append(f"<p>{render_inline(' '.join(para_lines))}</p>")

    if in_quick_facts:
        out.append("</section>")

    return title, "\n".join(out)


def load_areas() -> List[Area]:
    areas: List[Area] = []
    if not AREAS_DIR.exists():
        return areas

    for entry in sorted(AREAS_DIR.iterdir()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        order, order_label, area_slug = parse_prefixed_name(entry.name)
        area_title = slug_to_title(area_slug)

        stops: List[Stop] = []
        for md_file in sorted(entry.iterdir()):
            if not md_file.is_file() or md_file.suffix.lower() != ".md" or md_file.name.startswith("."):
                continue
            s_order, s_label, s_slug = parse_prefixed_name(md_file.stem)
            raw_md = md_file.read_text(encoding="utf-8")
            extracted_title, body_html = render_markdown(raw_md)
            stop_title = extracted_title or slug_to_title(s_slug)
            output_rel = f"{area_slug}/{s_slug}.html"
            stops.append(
                Stop(
                    order=s_order,
                    order_label=s_label,
                    slug=s_slug,
                    title=stop_title,
                    area_slug=area_slug,
                    area_title=area_title,
                    source_path=md_file,
                    output_rel=output_rel,
                    body_html=body_html,
                )
            )

        stops.sort(key=lambda s: (s.order, s.slug))
        areas.append(
            Area(
                order=order,
                order_label=order_label,
                slug=area_slug,
                title=area_title,
                stops=stops,
            )
        )

    areas.sort(key=lambda a: (a.order, a.slug))
    return areas


def make_png_icon(size: int) -> bytes:
    """Create a simple crisp heritage-themed PNG icon (deep burgundy rounded badge with 'HS')."""
    bg = (107, 44, 44)  # #6b2c2c
    fg = (250, 248, 244)  # #faf8f4

    # 5x7 pixel bitmaps for 'H' and 'S'
    glyphs = {
        "H": [
            "10001",
            "10001",
            "10001",
            "11111",
            "10001",
            "10001",
            "10001",
        ],
        "S": [
            "01111",
            "10000",
            "10000",
            "01110",
            "00001",
            "00001",
            "11110",
        ],
    }

    scale = max(1, size // 16)
    gap = scale
    text_w = (5 * scale) * 2 + gap
    text_h = 7 * scale
    ox = (size - text_w) // 2
    oy = (size - text_h) // 2

    def in_glyph(x: int, y: int) -> bool:
        rx = x - ox
        ry = y - oy
        if rx < 0 or ry < 0 or rx >= text_w or ry >= text_h:
            return False
        gy = ry // scale
        if rx < 5 * scale:
            gx = rx // scale
            return glyphs["H"][gy][gx] == "1"
        rx2 = rx - (5 * scale + gap)
        if rx2 >= 0 and rx2 < 5 * scale:
            gx = rx2 // scale
            return glyphs["S"][gy][gx] == "1"
        return False

    raw = bytearray()
    for y in range(size):
        raw.append(0)  # filter type 0
        for x in range(size):
            r, g, b = fg if in_glyph(x, y) else bg
            raw.extend((r, g, b, 255))

    def chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <rect width="180" height="180" rx="36" fill="#6b2c2c"/>
  <text x="90" y="114" text-anchor="middle" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif" font-size="82" font-weight="700" fill="#faf8f4" letter-spacing="-2">HS</text>
</svg>
"""


STYLES_CSS = """*, *::before, *::after {
  box-sizing: border-box;
}

:root {
  --bg: #faf9f6;
  --surface: #ffffff;
  --surface-tint: #f3efe6;
  --text: #1c1b18;
  --muted: #656057;
  --border: #e4dfd4;
  --accent: #6b2c2c;
}

html {
  -webkit-text-size-adjust: 100%;
  background: var(--bg);
}

body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  font-size: 16px;
  line-height: 1.6;
  color: var(--text);
  background: var(--bg);
  padding-bottom: env(safe-area-inset-bottom, 0px);
}

a {
  color: var(--accent);
  text-decoration-thickness: 1px;
  text-underline-offset: 2px;
}

.topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  background: rgba(250, 249, 246, 0.94);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  border-bottom: 1px solid var(--border);
  padding-top: env(safe-area-inset-top, 0px);
}

.topbar-inner {
  max-width: 680px;
  margin: 0 auto;
  padding: 12px 18px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.back-link {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 15px;
  font-weight: 600;
  color: var(--accent);
  text-decoration: none;
  padding: 4px 0;
}

.topbar-area {
  font-size: 13px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.container {
  max-width: 680px;
  margin: 0 auto;
  padding: 20px 18px 48px;
}

.site-header {
  padding-top: calc(18px + env(safe-area-inset-top, 0px));
  padding-bottom: 18px;
  margin-bottom: 22px;
  border-bottom: 1px solid var(--border);
  position: relative;
}

.site-header::after {
  content: "";
  display: block;
  width: 44px;
  height: 3px;
  background: var(--accent);
  border-radius: 2px;
  margin-top: 12px;
}

.site-eyebrow {
  margin: 0 0 4px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--accent);
}

.site-header h1 {
  margin: 0;
  font-family: Georgia, "Palatino Linotype", "Book Antiqua", Palatino, serif;
  font-size: 32px;
  font-weight: 700;
  line-height: 1.12;
  letter-spacing: -0.02em;
  color: var(--text);
}

.site-header-row {
  display: flex;
  align-items: center;
  gap: 12px;
}

.site-mark {
  width: 42px;
  height: 42px;
  border-radius: 10px;
  flex-shrink: 0;
  display: block;
}

.area-section {
  margin-bottom: 28px;
}

.area-heading {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: var(--muted);
}

.stop-list {
  list-style: none;
  margin: 0;
  padding: 0;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
}

.stop-list li + li {
  border-top: 1px solid var(--border);
}

.stop-link {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 13px 14px;
  color: var(--text);
  text-decoration: none;
  -webkit-tap-highlight-color: rgba(107, 44, 44, 0.08);
}

.stop-link:active {
  background: var(--surface-tint);
}

.stop-num {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
  min-width: 22px;
  flex-shrink: 0;
}

.stop-title {
  flex: 1;
  font-weight: 500;
}

.stop-chevron {
  color: #b7b0a3;
  font-size: 15px;
  flex-shrink: 0;
}

.empty-state {
  color: var(--muted);
  font-size: 15px;
  background: var(--surface);
  border: 1px dashed var(--border);
  border-radius: 10px;
  padding: 18px;
}

.article h1 {
  margin: 4px 0 18px;
  font-size: 24px;
  line-height: 1.25;
  letter-spacing: -0.015em;
  color: var(--text);
}

.article h2 {
  margin: 26px 0 10px;
  font-size: 19px;
  line-height: 1.3;
  color: var(--text);
}

.article h3 {
  margin: 22px 0 8px;
  font-size: 16px;
  font-weight: 700;
  line-height: 1.35;
  color: var(--text);
}

.article h4,
.article h5,
.article h6 {
  margin: 18px 0 6px;
  font-size: 15px;
  font-weight: 700;
  color: var(--text);
}

.article p {
  margin: 0 0 14px;
}

.article ul,
.article ol {
  margin: 0 0 16px;
  padding-left: 22px;
}

.article li {
  margin-bottom: 8px;
}

.article li > ul,
.article li > ol {
  margin-top: 6px;
  margin-bottom: 6px;
}

.article code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.92em;
  background: var(--surface-tint);
  padding: 1px 4px;
  border-radius: 4px;
}

.article blockquote {
  margin: 16px 0;
  padding: 2px 0 2px 14px;
  border-left: 3px solid var(--border);
  color: var(--muted);
}

.article hr {
  border: 0;
  border-top: 1px solid var(--border);
  margin: 24px 0;
}

.quick-facts {
  background: var(--surface-tint);
  border: 1px solid var(--border);
  border-left: 4px solid var(--accent);
  border-radius: 8px;
  padding: 12px 16px 6px;
  margin: 0 0 22px;
}

.quick-facts .quick-facts-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: var(--accent);
}

.quick-facts ul,
.quick-facts ol {
  margin-bottom: 8px;
}

.stop-footer {
  margin-top: 32px;
  padding-top: 18px;
  border-top: 1px solid var(--border);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.footer-home {
  font-size: 15px;
  font-weight: 600;
  text-decoration: none;
}

.footer-note {
  font-size: 12px;
  color: var(--muted);
}

/* High Street Address Lookup */
.hs-header {
  padding-top: calc(16px + env(safe-area-inset-top, 0px));
  padding-bottom: 16px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--border);
}

.hs-header::after {
  content: "";
  display: block;
  width: 44px;
  height: 3px;
  background: var(--accent);
  border-radius: 2px;
  margin-top: 12px;
}

.hs-header h1 {
  margin: 0;
  font-family: Baskerville, "Times New Roman", serif;
  font-size: 28px;
  font-weight: 700;
  line-height: 1.15;
  color: var(--text);
}

.hs-sub {
  margin: 6px 0 0;
  font-size: 14px;
  color: var(--muted);
}

.hs-controls {
  position: sticky;
  top: 0;
  z-index: 9;
  background: rgba(250, 249, 246, 0.96);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  padding: 10px 0 12px;
  margin: 0 -2px 14px;
  border-bottom: 1px solid var(--border);
}

.hs-search-wrap {
  position: relative;
  display: flex;
  align-items: center;
}

.hs-search {
  width: 100%;
  appearance: none;
  -webkit-appearance: none;
  font-family: inherit;
  font-size: 16px;
  padding: 11px 40px 11px 14px;
  border: 1.5px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  color: var(--text);
}

.hs-search:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(107, 44, 44, 0.12);
}

.hs-clear {
  position: absolute;
  right: 8px;
  width: 28px;
  height: 28px;
  border: 0;
  border-radius: 50%;
  background: var(--surface-tint);
  color: var(--muted);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.hs-filter-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 10px;
  flex-wrap: wrap;
}

.hs-pills {
  display: inline-flex;
  gap: 6px;
}

.hs-pill {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--muted);
  font-family: inherit;
  font-size: 13px;
  font-weight: 600;
  padding: 5px 11px;
  border-radius: 999px;
  cursor: pointer;
}

.hs-pill.active {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--bg);
}

.hs-count {
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.hs-list {
  list-style: none;
  margin: 0;
  padding: 0;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
}

.hs-list li + li {
  border-top: 1px solid var(--border);
}

.hs-item {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 13px 14px;
  background: none;
  border: 0;
  text-align: left;
  font-family: inherit;
  color: var(--text);
  cursor: pointer;
  -webkit-tap-highlight-color: rgba(107, 44, 44, 0.08);
}

.hs-item:active {
  background: var(--surface-tint);
}

.hs-item-main {
  flex: 1;
  min-width: 0;
}

.hs-item-top {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.hs-addr {
  font-family: Baskerville, "Times New Roman", serif;
  font-size: 18px;
  font-weight: 700;
  color: var(--text);
}

.hs-side {
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface-tint);
  color: var(--accent);
}

.hs-latest {
  margin-top: 2px;
  font-size: 14px;
  color: var(--text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.hs-years {
  margin-top: 2px;
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.hs-detail-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 14px;
}

.hs-back-btn {
  border: 0;
  background: none;
  padding: 4px 0;
  font-family: inherit;
  font-size: 15px;
  font-weight: 600;
  color: var(--accent);
  cursor: pointer;
}

.hs-sort-btn {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--muted);
  font-family: inherit;
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 999px;
  cursor: pointer;
}

.hs-detail-head {
  padding-bottom: 14px;
  margin-bottom: 18px;
  border-bottom: 1px solid var(--border);
}

.hs-detail-head h2 {
  margin: 4px 0 4px;
  font-family: Baskerville, "Times New Roman", serif;
  font-size: 28px;
  line-height: 1.15;
  color: var(--text);
}

.hs-timeline {
  list-style: none;
  margin: 0;
  padding: 0 0 0 18px;
  border-left: 2px solid var(--border);
}

.hs-span {
  position: relative;
  padding: 0 0 18px 16px;
}

.hs-span::before {
  content: "";
  position: absolute;
  left: -24px;
  top: 6px;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--bg);
  border: 2px solid var(--accent);
}

.hs-span.is-current::before {
  background: var(--accent);
}

.hs-span-years {
  font-size: 13px;
  font-weight: 700;
  color: var(--accent);
  font-variant-numeric: tabular-nums;
}

.hs-span-name {
  font-size: 16px;
  font-weight: 600;
  color: var(--text);
  margin-top: 2px;
}

.hs-span-extra {
  font-size: 13px;
  color: var(--muted);
  margin-top: 2px;
}

.hs-span-trade {
  display: inline-block;
  margin-top: 5px;
  font-size: 11px;
  font-weight: 600;
  color: var(--muted);
  background: var(--surface-tint);
  padding: 2px 7px;
  border-radius: 4px;
}

.hs-match {
  background: #f3df9b;
  color: #1c1b18;
  padding: 0 2px;
  border-radius: 2px;
}

.hs-empty {
  padding: 24px 16px;
  text-align: center;
  color: var(--muted);
  background: var(--surface);
  border: 1px dashed var(--border);
  border-radius: 10px;
}

/* QR Code Share / Poster Page */
.qr-page {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: flex-start;
  padding: calc(18px + env(safe-area-inset-top, 0px)) 18px 36px;
}

.qr-card {
  width: 100%;
  max-width: 440px;
  background: var(--surface);
  border: 2px solid var(--accent);
  border-radius: 14px;
  padding: 28px 24px 24px;
  text-align: center;
  box-shadow: 0 8px 28px rgba(28, 27, 24, 0.08);
}

.qr-brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.qr-brand img {
  width: 36px;
  height: 36px;
  border-radius: 8px;
}

.qr-brand-text {
  text-align: left;
  line-height: 1.2;
}

.qr-brand-top {
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--accent);
}

.qr-brand-sub {
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
}

.qr-card h1 {
  margin: 0 0 8px;
  font-family: Baskerville, "Times New Roman", serif;
  font-size: 28px;
  line-height: 1.15;
  color: var(--text);
}

.qr-lead {
  margin: 0 0 20px;
  font-size: 15px;
  color: var(--muted);
}

.qr-box {
  width: 100%;
  max-width: 280px;
  aspect-ratio: 1 / 1;
  margin: 0 auto 18px;
  padding: 10px;
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: 10px;
}

.qr-box svg {
  width: 100%;
  height: 100%;
  display: block;
}

.qr-url {
  margin: 0;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.01em;
  color: var(--accent);
  word-break: break-all;
}

.qr-actions {
  margin-top: 18px;
  display: flex;
  gap: 10px;
  justify-content: center;
  flex-wrap: wrap;
}

.qr-btn {
  display: inline-block;
  padding: 10px 16px;
  border-radius: 8px;
  font-family: inherit;
  font-size: 14px;
  font-weight: 600;
  text-decoration: none;
  cursor: pointer;
  border: 1px solid var(--accent);
}

.qr-btn-primary {
  background: var(--accent);
  color: var(--bg);
}

.qr-btn-secondary {
  background: var(--surface);
  color: var(--accent);
}

@media print {
  @page { size: A4 portrait; margin: 14mm; }
  html, body { background: #faf9f6 !important; }
  .qr-page { min-height: auto; padding: 0; }
  .qr-card {
    max-width: 100%;
    box-shadow: none;
    padding: 36px 28px 32px;
    border-width: 3px;
  }
  .qr-box { max-width: 380px; }
  .qr-actions { display: none !important; }
}
"""


SW_REGISTER_JS = """(function () {
  if (!('serviceWorker' in navigator)) return;
  window.addEventListener('load', function () {
    navigator.serviceWorker.register('./sw.js').catch(function () {});
  });
})();
"""


def render_head(title: str, root_prefix: str, version: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>{html.escape(title)}</title>
  <meta name="description" content="Reference notes for the Newport History Stroll.">
  <meta name="theme-color" content="#faf9f6">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="default">
  <meta name="apple-mobile-web-app-title" content="{html.escape(SITE_TITLE)}">
  <link rel="manifest" href="{root_prefix}manifest.json?v={version}">
  <link rel="icon" type="image/png" sizes="192x192" href="{root_prefix}icon-192.png?v={version}">
  <link rel="apple-touch-icon" sizes="180x180" href="{root_prefix}icon-180.png?v={version}">
  <link rel="stylesheet" href="{root_prefix}styles.css?v={version}">
</head>"""


def render_index(areas: List[Area], version: str) -> str:
    sections_html: List[str] = []
    for area in areas:
        if not area.stops:
            continue
        rows: List[str] = []
        for stop in area.stops:
            num_html = f'<span class="stop-num">{html.escape(stop.order_label)}</span>' if stop.order_label else ""
            rows.append(
                f'<li><a class="stop-link" href="./{html.escape(stop.output_rel, quote=True)}">'
                f'{num_html}'
                f'<span class="stop-title">{html.escape(stop.title)}</span>'
                f'<span class="stop-chevron" aria-hidden="true">›</span>'
                f'</a></li>'
            )
        sections_html.append(
            f'<section class="area-section">'
            f'<h2 class="area-heading">{html.escape(area.title)}</h2>'
            f'<ul class="stop-list">{"".join(rows)}</ul>'
            f'</section>'
        )

    content = "\n".join(sections_html) if sections_html else (
        '<p class="empty-state">No stops yet. Add Markdown files inside <code>areas/01-area-name/</code> to populate this list.</p>'
    )

    return f"""{render_head(SITE_TITLE, "./", version)}
<body>
  <main class="container">
    <header class="site-header">
      <div class="site-header-row">
        <img class="site-mark" src="./icon-180.png?v={version}" alt="" width="42" height="42">
        <div>
          <p class="site-eyebrow">{html.escape(SITE_SUBTITLE)}</p>
          <h1>{html.escape(SITE_TITLE)}</h1>
        </div>
      </div>
    </header>
    {content}
  </main>
  <script>
{SW_REGISTER_JS}
  </script>
</body>
</html>
"""


def render_stop(stop: Stop, version: str) -> str:
    page_title = f"{stop.title} — {SITE_TITLE}"
    return f"""{render_head(page_title, "../", version)}
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="back-link" href="../index.html">← {html.escape(SITE_TITLE)}</a>
      <span class="topbar-area">{html.escape(stop.area_title)}</span>
    </div>
  </header>
  <main class="container">
    <article class="article">
      <h1>{html.escape(stop.title)}</h1>
      {stop.body_html}
    </article>
    <footer class="stop-footer">
      <a class="footer-home" href="../index.html">← All stops</a>
      <span class="footer-note">{html.escape(SITE_SUBTITLE)}</span>
    </footer>
  </main>
  <script>
    if ('serviceWorker' in navigator) {{
      window.addEventListener('load', function () {{
        navigator.serviceWorker.register('../sw.js').catch(function () {{}});
      }});
    }}
  </script>
</body>
</html>
"""


def render_high_street_page(version: str) -> str:
    page_title = "High Street Address Lookup — Newport History Stroll"
    return f"""{render_head(page_title, "../", version)}
<body>
  <main class="container">
    <header class="hs-header">
      <div class="site-header-row">
        <img class="site-mark" src="../icon-180.png?v={version}" alt="" width="42" height="42">
        <div>
          <p class="site-eyebrow">{html.escape(SITE_SUBTITLE)} · {html.escape(SITE_TITLE)}</p>
          <h1>High Street Address Lookup</h1>
        </div>
      </div>
      <p class="hs-sub">Search any street number, shop, pub, trade, or year (1744–2026).</p>
    </header>

    <div id="list-view">
      <div class="hs-controls">
        <div class="hs-search-wrap">
          <input id="hs-search" class="hs-search" type="search" inputmode="search" autocomplete="off" autocorrect="off" spellcheck="false" placeholder="e.g. 33, Heathcock, draper, 1882…">
          <button id="hs-clear" class="hs-clear" type="button" aria-label="Clear search" hidden>×</button>
        </div>
        <div class="hs-filter-row">
          <div class="hs-pills" role="group" aria-label="Side of street">
            <button type="button" class="hs-pill active" data-side="All">All</button>
            <button type="button" class="hs-pill" data-side="East">East</button>
            <button type="button" class="hs-pill" data-side="West">West</button>
          </div>
          <span id="hs-count" class="hs-count">Loading…</span>
        </div>
      </div>
      <ul id="hs-list" class="hs-list"></ul>
      <div id="hs-empty" class="hs-empty" hidden>No matching High Street addresses found.</div>
    </div>

    <div id="detail-view" hidden>
      <div class="hs-detail-bar">
        <button id="hs-back" class="hs-back-btn" type="button">← All addresses</button>
        <button id="hs-sort" class="hs-sort-btn" type="button">Newest first</button>
      </div>
      <div id="hs-detail-head" class="hs-detail-head"></div>
      <ol id="hs-timeline" class="hs-timeline"></ol>
    </div>
  </main>
  <script>
  (function () {{
    var DATA_URL = '../data/high-street.json?v={version}';
    var plots = [];
    var activeSide = 'All';
    var newestFirst = true;
    var currentPlot = null;

    var searchEl = document.getElementById('hs-search');
    var clearEl = document.getElementById('hs-clear');
    var countEl = document.getElementById('hs-count');
    var listEl = document.getElementById('hs-list');
    var emptyEl = document.getElementById('hs-empty');
    var listView = document.getElementById('list-view');
    var detailView = document.getElementById('detail-view');
    var detailHead = document.getElementById('hs-detail-head');
    var timelineEl = document.getElementById('hs-timeline');
    var backBtn = document.getElementById('hs-back');
    var sortBtn = document.getElementById('hs-sort');

    function esc(str) {{
      return String(str).replace(/[&<>"']/g, function (c) {{
        return {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c];
      }});
    }}

    function highlight(text, query) {{
      var safe = esc(text);
      if (!query || /^\\d+[a-z]?$/i.test(query)) return safe;
      var q = query.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\\\$&');
      try {{
        return safe.replace(new RegExp('(' + q + ')', 'ig'), '<mark class="hs-match">$1</mark>');
      }} catch (e) {{
        return safe;
      }}
    }}

    function formatRange(y0, y1) {{
      return y0 === y1 ? String(y0) : y0 + '–' + y1;
    }}

    function scorePlot(p, q) {{
      if (!q) return 1;
      var ql = q.toLowerCase();
      var addrLower = p.a.toLowerCase();
      var numMatch = q.match(/^(?:no\\.?\\s*)?(\\d+)([a-z]?)$/i);
      if (numMatch) {{
        var targetNum = parseInt(numMatch[1], 10);
        var targetSub = (numMatch[2] || '').toLowerCase();
        var pm = p.a.match(/^No\\.\\s*(\\d+)(?:(-\\d+)|([a-z]*))/i);
        if (pm) {{
          var pn = parseInt(pm[1], 10);
          var psub = (pm[3] || '').toLowerCase();
          if (pn === targetNum && psub === targetSub) return 100;
          if (pn === targetNum) return 80;
          if (String(pn).indexOf(String(targetNum)) === 0) return 40;
        }}
        if (targetNum >= 1700 && targetNum <= 2100) {{
          var inYear = p.p.some(function (sp) {{ return targetNum >= sp[0] && targetNum <= sp[1]; }});
          if (inYear) return 20;
        }}
        return 0;
      }}

      if (addrLower === ql) return 100;
      if (addrLower.indexOf(ql) !== -1) return 85;
      if (p.l.toLowerCase().indexOf(ql) !== -1) return 70;
      for (var i = 0; i < p.p.length; i++) {{
        var sp = p.p[i];
        if (
          sp[2].toLowerCase().indexOf(ql) !== -1 ||
          sp[3].toLowerCase().indexOf(ql) !== -1 ||
          sp[4].toLowerCase().indexOf(ql) !== -1 ||
          sp[5].toLowerCase().indexOf(ql) !== -1
        ) {{
          return 50;
        }}
      }}
      return 0;
    }}

    function renderList() {{
      var q = searchEl.value.trim();
      clearEl.hidden = !q;

      var matched = [];
      for (var i = 0; i < plots.length; i++) {{
        var p = plots[i];
        if (activeSide !== 'All' && p.s !== activeSide) continue;
        var sc = scorePlot(p, q);
        if (sc > 0) matched.push({{ p: p, sc: sc, idx: i }});
      }}

      if (q) {{
        matched.sort(function (a, b) {{
          return b.sc - a.sc || a.idx - b.idx;
        }});
      }}

      countEl.textContent = matched.length + (matched.length === 1 ? ' address' : ' addresses');
      if (!matched.length) {{
        listEl.innerHTML = '';
        emptyEl.hidden = false;
        return;
      }}
      emptyEl.hidden = true;

      var html = '';
      for (var j = 0; j < matched.length; j++) {{
        var p = matched[j].p;
        var snippet = p.l;
        var snippetNote = '';
        if (q && !/^(?:no\\.?\\s*)?\\d+[a-z]?$/i.test(q)) {{
          var ql = q.toLowerCase();
          for (var k = p.p.length - 1; k >= 0; k--) {{
            var sp = p.p[k];
            if (
              sp[2].toLowerCase().indexOf(ql) !== -1 ||
              sp[3].toLowerCase().indexOf(ql) !== -1 ||
              sp[4].toLowerCase().indexOf(ql) !== -1 ||
              sp[5].toLowerCase().indexOf(ql) !== -1
            ) {{
              snippet = sp[2];
              snippetNote = ' (' + formatRange(sp[0], sp[1]) + ')';
              break;
            }}
          }}
        }}
        html += '<li><button type="button" class="hs-item" data-idx="' + matched[j].idx + '">'
          + '<div class="hs-item-main">'
          + '<div class="hs-item-top"><span class="hs-addr">' + esc(p.a) + '</span>'
          + '<span class="hs-side">' + esc(p.s) + '</span></div>'
          + '<div class="hs-latest">' + highlight(snippet, q) + esc(snippetNote) + '</div>'
          + '<div class="hs-years">Records: ' + formatRange(p.y0, p.y1) + '</div>'
          + '</div>'
          + '<span class="stop-chevron" aria-hidden="true">›</span>'
          + '</button></li>';
      }}
      listEl.innerHTML = html;
    }}

    function renderDetail(plot) {{
      currentPlot = plot;
      var q = searchEl.value.trim();
      detailHead.innerHTML = '<span class="hs-side">' + esc(plot.s) + ' Side</span>'
        + '<h2>' + esc(plot.a) + '</h2>'
        + '<div class="hs-years">Recorded ' + formatRange(plot.y0, plot.y1) + ' · ' + plot.p.length + (plot.p.length === 1 ? ' entry' : ' entries') + '</div>';

      var spans = plot.p.slice();
      if (newestFirst) spans.reverse();
      sortBtn.textContent = newestFirst ? 'Newest first' : 'Oldest first';

      var html = '';
      for (var i = 0; i < spans.length; i++) {{
        var sp = spans[i];
        var isCurrent = sp[1] === plot.y1 && plot.y1 >= 2025;
        html += '<li class="hs-span' + (isCurrent ? ' is-current' : '') + '">'
          + '<div class="hs-span-years">' + formatRange(sp[0], sp[1]) + '</div>'
          + '<div class="hs-span-name">' + highlight(sp[2], q) + '</div>'
          + (sp[3] ? '<div class="hs-span-extra">' + highlight(sp[3], q) + '</div>' : '')
          + (sp[4] ? '<span class="hs-span-trade">' + highlight(sp[4], q) + '</span>' : '')
          + '</li>';
      }}
      timelineEl.innerHTML = html;

      listView.hidden = true;
      detailView.hidden = false;
      window.scrollTo(0, 0);
    }}

    listEl.addEventListener('click', function (e) {{
      var btn = e.target.closest('.hs-item');
      if (!btn) return;
      var idx = parseInt(btn.getAttribute('data-idx'), 10);
      if (!isNaN(idx) && plots[idx]) {{
        renderDetail(plots[idx]);
      }}
    }});

    backBtn.addEventListener('click', function () {{
      detailView.hidden = true;
      listView.hidden = false;
      currentPlot = null;
    }});

    sortBtn.addEventListener('click', function () {{
      newestFirst = !newestFirst;
      if (currentPlot) renderDetail(currentPlot);
    }});

    searchEl.addEventListener('input', renderList);
    clearEl.addEventListener('click', function () {{
      searchEl.value = '';
      renderList();
      searchEl.focus();
    }});

    document.querySelectorAll('.hs-pill').forEach(function (pill) {{
      pill.addEventListener('click', function () {{
        activeSide = pill.getAttribute('data-side');
        document.querySelectorAll('.hs-pill').forEach(function (b) {{
          b.classList.toggle('active', b === pill);
        }});
        renderList();
      }});
    }});

    fetch(DATA_URL)
      .then(function (r) {{ return r.json(); }})
      .then(function (data) {{
        plots = data;
        renderList();
      }})
      .catch(function () {{
        countEl.textContent = 'Unable to load data';
      }});

    if ('serviceWorker' in navigator) {{
      window.addEventListener('load', function () {{
        navigator.serviceWorker.register('../sw.js').catch(function () {{}});
      }});
    }}
  }})();
  </script>
</body>
</html>
"""


def render_qr_page(version: str, qr_svg: str) -> str:
    page_title = "Scan for High Street Lookup — Newport History Stroll"
    return f"""{render_head(page_title, "../", version)}
<body>
  <main class="qr-page">
    <div class="qr-card">
      <div class="qr-brand">
        <img src="../icon-180.png?v={version}" alt="" width="36" height="36">
        <div class="qr-brand-text">
          <div class="qr-brand-top">{html.escape(SITE_SUBTITLE)}</div>
          <div class="qr-brand-sub">{html.escape(SITE_TITLE)}</div>
        </div>
      </div>
      <h1>High Street Lookup</h1>
      <p class="qr-lead">Scan with your phone camera to explore any High Street address from 1744 to 2026.</p>
      <div class="qr-box" role="img" aria-label="QR code linking to stroll.newportcornucopia.co.uk/high-street/">
        {qr_svg}
      </div>
      <p class="qr-url">stroll.newportcornucopia.co.uk/high-street</p>
      <div class="qr-actions">
        <a class="qr-btn qr-btn-primary" href="../high-street/">Open lookup page</a>
        <button class="qr-btn qr-btn-secondary" type="button" onclick="window.print()">Print A4 poster</button>
      </div>
    </div>
  </main>
  <script>
    if ('serviceWorker' in navigator) {{
      window.addEventListener('load', function () {{
        navigator.serviceWorker.register('../sw.js').catch(function () {{}});
      }});
    }}
  </script>
</body>
</html>
"""


def build() -> None:
    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    areas = load_areas()

    # Static files
    (DIST_DIR / "styles.css").write_text(STYLES_CSS, encoding="utf-8")
    for icon_name in ("icon-180.png", "icon-192.png", "icon-512.png"):
        src_icon = ASSETS_DIR / icon_name
        if src_icon.exists():
            shutil.copy2(src_icon, DIST_DIR / icon_name)
        else:
            size = int(icon_name.split("-")[1].split(".")[0])
            (DIST_DIR / icon_name).write_bytes(make_png_icon(size))
    (DIST_DIR / ".nojekyll").write_text("", encoding="utf-8")
    (DIST_DIR / "CNAME").write_text(f"{CNAME_DOMAIN}\n", encoding="utf-8")

    # Copy optional High Street dataset & QR SVG
    hs_json_src = DATA_DIR / "high_street.json"
    qr_svg_src = ASSETS_DIR / "high-street-qr.svg"
    has_hs = hs_json_src.exists()
    qr_svg = qr_svg_src.read_text(encoding="utf-8") if qr_svg_src.exists() else ""
    if qr_svg.startswith("<?xml"):
        qr_svg = qr_svg[qr_svg.find("<svg"):]

    # Compute asset/content hash BEFORE rendering HTML so cache-busting query strings are consistent
    hasher = hashlib.sha256()
    hasher.update(STYLES_CSS.encode("utf-8"))
    for icon_name in ("icon-180.png", "icon-192.png", "icon-512.png"):
        hasher.update((DIST_DIR / icon_name).read_bytes())
    if has_hs:
        hasher.update(hs_json_src.read_bytes())
    if qr_svg:
        hasher.update(qr_svg.encode("utf-8"))
    for area in areas:
        hasher.update(area.slug.encode("utf-8"))
        for stop in area.stops:
            hasher.update(stop.output_rel.encode("utf-8"))
            hasher.update(stop.body_html.encode("utf-8"))
    cache_version = hasher.hexdigest()[:10]

    manifest = {
        "name": f"Newport {SITE_TITLE}",
        "short_name": SITE_TITLE,
        "start_url": "./index.html",
        "scope": "./",
        "display": "standalone",
        "background_color": "#faf9f6",
        "theme_color": "#faf9f6",
        "icons": [
            {"src": f"./icon-192.png?v={cache_version}", "sizes": "192x192", "type": "image/png"},
            {"src": f"./icon-512.png?v={cache_version}", "sizes": "512x512", "type": "image/png"},
        ],
    }
    (DIST_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # Index & stop pages
    (DIST_DIR / "index.html").write_text(render_index(areas, cache_version), encoding="utf-8")

    precache_urls = [
        "./",
        "./index.html",
        f"./styles.css?v={cache_version}",
        f"./manifest.json?v={cache_version}",
        f"./icon-180.png?v={cache_version}",
        f"./icon-192.png?v={cache_version}",
        f"./icon-512.png?v={cache_version}",
    ]

    if has_hs:
        (DIST_DIR / "data").mkdir(parents=True, exist_ok=True)
        shutil.copy2(hs_json_src, DIST_DIR / "data" / "high-street.json")
        (DIST_DIR / "high-street").mkdir(parents=True, exist_ok=True)
        (DIST_DIR / "high-street" / "index.html").write_text(
            render_high_street_page(cache_version), encoding="utf-8"
        )
        precache_urls.append("./high-street/index.html")
        precache_urls.append(f"./data/high-street.json?v={cache_version}")

    if qr_svg:
        (DIST_DIR / "qr").mkdir(parents=True, exist_ok=True)
        (DIST_DIR / "qr" / "index.html").write_text(
            render_qr_page(cache_version, qr_svg), encoding="utf-8"
        )
        precache_urls.append("./qr/index.html")

    for area in areas:
        for stop in area.stops:
            out_path = DIST_DIR / stop.output_rel
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(render_stop(stop, cache_version), encoding="utf-8")
            precache_urls.append(f"./{stop.output_rel}")

    sw_js = f"""const CACHE_NAME = 'history-stroll-{cache_version}';
const PRECACHE_URLS = {json.dumps(precache_urls, indent=2)};

self.addEventListener('install', (event) => {{
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_URLS))
  );
  self.skipWaiting();
}});

self.addEventListener('activate', (event) => {{
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((key) => key !== CACHE_NAME)
          .map((key) => caches.delete(key))
      )
    )
  );
  self.clients.claim();
}});

self.addEventListener('fetch', (event) => {{
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;

  // Network-first for HTML pages so online updates show immediately; offline falls back to cache
  if (event.request.mode === 'navigate' || url.pathname.endsWith('.html')) {{
    event.respondWith(
      fetch(event.request)
        .then((response) => {{
          if (response && response.status === 200) {{
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
          }}
          return response;
        }})
        .catch(() =>
          caches.match(event.request, {{ ignoreSearch: true }})
            .then((cached) => cached || caches.match('./index.html'))
        )
    );
    return;
  }}

  // Cache-first for versioned static assets (styles, icons, manifest)
  event.respondWith(
    caches.match(event.request).then((cached) => {{
      if (cached) return cached;
      return fetch(event.request)
        .then((response) => {{
          if (response && response.status === 200) {{
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
          }}
          return response;
        }})
        .catch(() => caches.match(event.request, {{ ignoreSearch: true }}));
    }})
  );
}});
"""
    (DIST_DIR / "sw.js").write_text(sw_js, encoding="utf-8")

    total_stops = sum(len(a.stops) for a in areas)
    print(f"Built {len(areas)} area(s), {total_stops} stop(s) -> {DIST_DIR} (cache {cache_version})")


if __name__ == "__main__":
    build()
