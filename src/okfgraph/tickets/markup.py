"""
Markup conversion helpers for ticket descriptions and comments:
- Atlassian Document Format (ADF) JSON -> Markdown
- HTML -> Markdown (stdlib html.parser, zero external dependencies)
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any


def adf_to_markdown(adf: Any) -> str:
    """Convert an Atlassian Document Format (ADF) dict (or plain string) into Markdown."""
    if adf is None:
        return ""
    if isinstance(adf, str):
        return adf.strip()
    if not isinstance(adf, dict):
        return str(adf)

    out = _render_adf_node(adf, list_depth=0)
    # Collapse 3+ consecutive newlines into 2
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def _render_adf_node(node: dict[str, Any], list_depth: int = 0) -> str:
    ntype = node.get("type", "")
    content = node.get("content") or []
    attrs = node.get("attrs") or {}

    if ntype == "doc":
        parts = [_render_adf_node(child, list_depth) for child in content]
        return "\n\n".join(p for p in parts if p)

    if ntype == "paragraph":
        inner = "".join(_render_adf_node(c, list_depth) for c in content).strip()
        return inner

    if ntype == "heading":
        level = max(1, min(6, int(attrs.get("level", 2))))
        inner = "".join(_render_adf_node(c, list_depth) for c in content).strip()
        return f"{'#' * level} {inner}" if inner else ""

    if ntype == "text":
        text = str(node.get("text", ""))
        marks = node.get("marks") or []
        for mark in marks:
            mtype = mark.get("type", "")
            mattrs = mark.get("attrs") or {}
            if mtype == "code":
                text = f"`{text}`"
            elif mtype == "strong":
                text = f"**{text}**"
            elif mtype == "em":
                text = f"*{text}*"
            elif mtype == "strike":
                text = f"~~{text}~~"
            elif mtype == "link":
                href = mattrs.get("href", "")
                text = f"[{text}]({href})" if href else text
        return text

    if ntype == "hardBreak":
        return "\n"

    if ntype == "mention":
        mention_text = attrs.get("text") or attrs.get("id") or "user"
        if not str(mention_text).startswith("@"):
            mention_text = f"@{mention_text}"
        return str(mention_text)

    if ntype == "emoji":
        return str(attrs.get("text") or attrs.get("shortName") or "")

    if ntype == "inlineCard" or ntype == "blockCard":
        url = attrs.get("url", "")
        return url

    if ntype == "codeBlock":
        lang = attrs.get("language") or ""
        inner = "".join(_render_adf_node(c, list_depth) for c in content)
        return f"```{lang}\n{inner.rstrip()}\n```"

    if ntype in ("blockquote", "panel"):
        inner_parts = [_render_adf_node(c, list_depth) for c in content]
        inner = "\n\n".join(p for p in inner_parts if p)
        quoted = "\n".join(f"> {line}" if line else ">" for line in inner.splitlines())
        return quoted

    if ntype == "bulletList":
        lines = []
        for item in content:
            lines.append(_render_list_item(item, prefix="- ", list_depth=list_depth))
        return "\n".join(lines)

    if ntype == "orderedList":
        lines = []
        start = int(attrs.get("order", 1))
        for idx, item in enumerate(content, start=start):
            lines.append(_render_list_item(item, prefix=f"{idx}. ", list_depth=list_depth))
        return "\n".join(lines)

    if ntype == "listItem":
        return _render_list_item(node, prefix="- ", list_depth=list_depth)

    if ntype == "rule":
        return "---"

    if ntype == "table":
        return _render_adf_table(content)

    # Unknown node: recurse into children
    if content:
        parts = [_render_adf_node(c, list_depth) for c in content]
        return "\n".join(p for p in parts if p)

    return str(node.get("text", ""))


def _render_list_item(item: dict[str, Any], prefix: str, list_depth: int) -> str:
    indent = "  " * list_depth
    children = item.get("content") or []
    first_line = ""
    extra_lines: list[str] = []

    for idx, child in enumerate(children):
        ctype = child.get("type", "")
        if ctype in ("bulletList", "orderedList"):
            sub = _render_adf_node(child, list_depth=list_depth + 1)
            if sub:
                extra_lines.append(sub)
        else:
            rendered = _render_adf_node(child, list_depth=list_depth)
            if idx == 0 or not first_line:
                first_line = rendered
            elif rendered:
                extra_lines.append(f"{indent}  {rendered}")

    head = f"{indent}{prefix}{first_line}"
    if extra_lines:
        return head + "\n" + "\n".join(extra_lines)
    return head


def _render_adf_table(rows: list[dict[str, Any]]) -> str:
    rendered_rows: list[list[str]] = []
    for row in rows:
        if row.get("type") != "tableRow":
            continue
        cells: list[str] = []
        for cell in row.get("content") or []:
            cell_parts = [_render_adf_node(c) for c in (cell.get("content") or [])]
            cell_text = " ".join(p.strip() for p in cell_parts if p.strip())
            cell_text = cell_text.replace("|", "\\|").replace("\n", " ")
            cells.append(cell_text)
        if cells:
            rendered_rows.append(cells)

    if not rendered_rows:
        return ""

    col_count = max(len(r) for r in rendered_rows)
    norm_rows = [r + [""] * (col_count - len(r)) for r in rendered_rows]

    header = "| " + " | ".join(norm_rows[0]) + " |"
    divider = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm_rows[1:]]
    return "\n".join([header, divider] + body)


class _HTMLToMarkdownParser(HTMLParser):
    """Lightweight stdlib HTML-to-Markdown converter."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._href_stack: list[str] = []
        self._list_stack: list[tuple[str, int]] = []
        self._in_pre = False
        self._in_code = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = dict(attrs)
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(t[1])
            self.parts.append(f"\n\n{'#' * level} ")
        elif t == "p" or t == "div":
            self.parts.append("\n\n")
        elif t == "br":
            self.parts.append("\n")
        elif t == "hr":
            self.parts.append("\n\n---\n\n")
        elif t in ("strong", "b"):
            self.parts.append("**")
        elif t in ("em", "i"):
            self.parts.append("*")
        elif t == "pre":
            self._in_pre = True
            self.parts.append("\n\n```\n")
        elif t == "code":
            if not self._in_pre:
                self._in_code = True
                self.parts.append("`")
        elif t == "blockquote":
            self.parts.append("\n\n> ")
        elif t == "ul":
            self._list_stack.append(("ul", 0))
            self.parts.append("\n")
        elif t == "ol":
            self._list_stack.append(("ol", 0))
            self.parts.append("\n")
        elif t == "li":
            indent = "  " * max(0, len(self._list_stack) - 1)
            if self._list_stack and self._list_stack[-1][0] == "ol":
                kind, idx = self._list_stack[-1]
                idx += 1
                self._list_stack[-1] = (kind, idx)
                self.parts.append(f"\n{indent}{idx}. ")
            else:
                self.parts.append(f"\n{indent}- ")
        elif t == "a":
            href = attr_map.get("href") or ""
            self._href_stack.append(href)
            self.parts.append("[")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "blockquote"):
            self.parts.append("\n\n")
        elif t in ("strong", "b"):
            self.parts.append("**")
        elif t in ("em", "i"):
            self.parts.append("*")
        elif t == "pre":
            self._in_pre = False
            self.parts.append("\n```\n\n")
        elif t == "code":
            if self._in_code:
                self._in_code = False
                self.parts.append("`")
        elif t in ("ul", "ol"):
            if self._list_stack:
                self._list_stack.pop()
            self.parts.append("\n")
        elif t == "a":
            href = self._href_stack.pop() if self._href_stack else ""
            if href:
                self.parts.append(f"]({href})")
            else:
                self.parts.append("]")

    def handle_data(self, data: str) -> None:
        if self._in_pre:
            self.parts.append(data)
        else:
            # Collapse internal whitespace slightly while keeping spaces
            cleaned = re.sub(r"[ \t\r\n]+", " ", data)
            self.parts.append(cleaned)

    def get_markdown(self) -> str:
        raw = "".join(self.parts)
        lines = [line.rstrip() for line in raw.splitlines()]
        text = "\n".join(lines)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def html_to_markdown(html: str | None) -> str:
    """Convert an HTML fragment into clean Markdown using stdlib html.parser."""
    if not html:
        return ""
    parser = _HTMLToMarkdownParser()
    parser.feed(str(html))
    parser.close()
    return parser.get_markdown()
