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
  padding-top: calc(12px + env(safe-area-inset-top, 0px));
  padding-bottom: 16px;
  margin-bottom: 20px;
  border-bottom: 1px solid var(--border);
}

.site-header h1 {
  margin: 0 0 2px;
  font-size: 26px;
  line-height: 1.2;
  letter-spacing: -0.02em;
  color: var(--text);
}

.site-subtitle {
  margin: 0;
  font-size: 14px;
  color: var(--muted);
}

.offline-status {
  margin-top: 10px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
}

.offline-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #c5bfb3;
  flex-shrink: 0;
}

.offline-status.is-ready .offline-dot {
  background: #2f7d4d;
}

.offline-status.is-error .offline-dot {
  background: #a43434;
}

.offline-refresh {
  background: none;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 12px;
  color: var(--accent);
  cursor: pointer;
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
"""


SW_REGISTER_JS = """(function () {
  var statusEl = document.getElementById('offline-status');
  var textEl = document.getElementById('offline-text');
  var refreshBtn = document.getElementById('offline-refresh');

  function setStatus(cls, text, showRefresh) {
    if (!statusEl || !textEl) return;
    statusEl.className = 'offline-status' + (cls ? ' ' + cls : '');
    textEl.textContent = text;
    if (refreshBtn) refreshBtn.hidden = !showRefresh;
  }

  if (!('serviceWorker' in navigator)) {
    return;
  }

  window.addEventListener('load', function () {
    navigator.serviceWorker.register('./sw.js').then(function (reg) {
      if (reg.active && !reg.installing && !reg.waiting) {
        setStatus('is-ready', 'Saved for offline use', false);
      } else {
        setStatus('', 'Saving for offline use…', false);
      }

      reg.addEventListener('updatefound', function () {
        var nw = reg.installing;
        if (!nw) return;
        nw.addEventListener('statechange', function () {
          if (nw.state === 'installed') {
            if (navigator.serviceWorker.controller) {
              setStatus('is-ready', 'Update ready', true);
            } else {
              setStatus('is-ready', 'Saved for offline use', false);
            }
          }
        });
      });

      navigator.serviceWorker.ready.then(function () {
        if (!reg.waiting) {
          setStatus('is-ready', 'Saved for offline use', false);
        }
      });
    }).catch(function () {
      setStatus('is-error', 'Offline caching unavailable', false);
    });
  });

  if (refreshBtn) {
    refreshBtn.addEventListener('click', function () {
      window.location.reload();
    });
  }
})();
"""


def render_head(title: str, root_prefix: str) -> str:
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
  <link rel="manifest" href="{root_prefix}manifest.json">
  <link rel="icon" type="image/png" sizes="192x192" href="{root_prefix}icon-192.png">
  <link rel="apple-touch-icon" sizes="180x180" href="{root_prefix}icon-180.png">
  <link rel="stylesheet" href="{root_prefix}styles.css">
</head>"""


def render_index(areas: List[Area]) -> str:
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

    return f"""{render_head(SITE_TITLE, "./")}
<body>
  <main class="container">
    <header class="site-header">
      <h1>{html.escape(SITE_TITLE)}</h1>
      <p class="site-subtitle">{html.escape(SITE_SUBTITLE)}</p>
      <div id="offline-status" class="offline-status" aria-live="polite">
        <span class="offline-dot" aria-hidden="true"></span>
        <span id="offline-text">Checking offline cache…</span>
        <button id="offline-refresh" class="offline-refresh" type="button" hidden>Reload</button>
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


def render_stop(stop: Stop) -> str:
    page_title = f"{stop.title} — {SITE_TITLE}"
    return f"""{render_head(page_title, "../")}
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

    manifest = {
        "name": f"Newport {SITE_TITLE}",
        "short_name": SITE_TITLE,
        "start_url": "./index.html",
        "scope": "./",
        "display": "standalone",
        "background_color": "#faf9f6",
        "theme_color": "#faf9f6",
        "icons": [
            {"src": "./icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "./icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    }
    (DIST_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # Index & stop pages
    (DIST_DIR / "index.html").write_text(render_index(areas), encoding="utf-8")

    precache_urls = [
        "./",
        "./index.html",
        "./styles.css",
        "./manifest.json",
        "./icon-180.png",
        "./icon-192.png",
        "./icon-512.png",
    ]

    for area in areas:
        for stop in area.stops:
            out_path = DIST_DIR / stop.output_rel
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(render_stop(stop), encoding="utf-8")
            precache_urls.append(f"./{stop.output_rel}")

    # Compute content hash for cache busting
    hasher = hashlib.sha256()
    for rel in sorted(p.relative_to(DIST_DIR).as_posix() for p in DIST_DIR.rglob("*") if p.is_file()):
        hasher.update(rel.encode("utf-8"))
        hasher.update((DIST_DIR / rel).read_bytes())
    cache_version = hasher.hexdigest()[:10]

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

  event.respondWith(
    caches.match(event.request, {{ ignoreSearch: true }}).then((cached) => {{
      if (cached) return cached;
      return fetch(event.request)
        .then((response) => {{
          if (response && response.status === 200) {{
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
          }}
          return response;
        }})
        .catch(() => {{
          if (event.request.mode === 'navigate') {{
            return caches.match('./index.html');
          }}
        }});
    }})
  );
}});
"""
    (DIST_DIR / "sw.js").write_text(sw_js, encoding="utf-8")

    total_stops = sum(len(a.stops) for a in areas)
    print(f"Built {len(areas)} area(s), {total_stops} stop(s) -> {DIST_DIR} (cache {cache_version})")


if __name__ == "__main__":
    build()
