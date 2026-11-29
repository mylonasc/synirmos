"""CommonMark structure reused by standalone and repository text adapters.

Offsets are original decoded-text characters. Link locations conservatively
enclose the parser's inline block: markdown-it exposes block maps, not exact
inline token coordinates. No substring search fabricates finer source spans.
"""

import hashlib
import re
from bisect import bisect_right
from typing import Literal

from markdown_it import MarkdownIt

from ..core.models import FrozenModel


class MarkdownHeading(FrozenModel):
    level: int
    text: str
    slug: str
    line: int
    end_line: int
    offset: int
    end_offset: int


class MarkdownLink(FrozenModel):
    kind: Literal["link", "image"]
    text: str
    target: str
    line: int
    offset: int
    end_offset: int
    title: str | None = None
    location_precision: Literal["enclosing-block"] = "enclosing-block"


class MarkdownCodeBlock(FrozenModel):
    language: str | None
    info: str
    content: str
    line: int
    end_line: int
    offset: int
    end_offset: int
    content_sha256: str


class MarkdownSection(FrozenModel):
    ordinal: int
    level: int
    heading: str | None
    slug: str | None
    start_line: int
    end_line: int
    start_offset: int
    end_offset: int


class MarkdownDocument(FrozenModel):
    headings: tuple[MarkdownHeading, ...] = ()
    links: tuple[MarkdownLink, ...] = ()
    code_blocks: tuple[MarkdownCodeBlock, ...] = ()
    sections: tuple[MarkdownSection, ...] = ()
    sections_truncated: bool = False


class MarkdownParser:
    def __init__(self, *, max_sections: int = 500) -> None:
        if max_sections < 1:
            raise ValueError("max_sections must be positive")
        self.max_sections = max_sections
        self._markdown = MarkdownIt("commonmark")

    def parse(self, text: str) -> MarkdownDocument:
        starts = [0, *(m.end() for m in re.finditer(r"\r\n|\r|\n", text))]
        tokens = self._markdown.parse(text)
        headings, links, blocks = [], [], []
        seen_slugs = {}
        for position, token in enumerate(tokens):
            if token.map is None:
                continue
            start_line, end_line = token.map
            start = starts[start_line]
            end = starts[end_line] if end_line < len(starts) else len(text)
            if token.type == "heading_open":
                inline = tokens[position + 1] if position + 1 < len(tokens) else None
                title = _plain_inline(inline)
                headings.append(
                    MarkdownHeading(
                        level=int(token.tag[1:]),
                        text=title,
                        slug=_unique_slug(title, seen_slugs),
                        line=start_line + 1,
                        end_line=max(start_line + 1, end_line),
                        offset=start,
                        end_offset=end,
                    )
                )
            elif token.type in {"fence", "code_block"}:
                info = (token.info or "").strip()
                blocks.append(
                    MarkdownCodeBlock(
                        language=info.split()[0] if info else None,
                        info=info,
                        content=token.content,
                        line=start_line + 1,
                        end_line=max(start_line + 1, end_line),
                        offset=start,
                        end_offset=end,
                        content_sha256=hashlib.sha256(token.content.encode("utf-8")).hexdigest(),
                    )
                )
            elif token.type == "inline":
                links.extend(_inline_links(token, start=start, end=end, line=start_line + 1))
        sections = _sections(text, starts, headings)
        return MarkdownDocument(
            headings=tuple(headings[: self.max_sections]),
            links=tuple(links),
            code_blocks=tuple(blocks),
            sections=tuple(sections[: self.max_sections]),
            sections_truncated=len(headings) > self.max_sections
            or len(sections) > self.max_sections,
        )


def _inline_links(token, *, start: int, end: int, line: int) -> list[MarkdownLink]:
    children = token.children or []
    links, index = [], 0
    while index < len(children):
        child = children[index]
        if child.type == "link_open":
            close, label = index + 1, []
            while close < len(children) and children[close].type != "link_close":
                if children[close].type in {"text", "code_inline", "image"}:
                    label.append(children[close].content)
                close += 1
            links.append(
                MarkdownLink(
                    kind="link",
                    text="".join(label).strip(),
                    target=(child.attrs or {}).get("href", ""),
                    title=(child.attrs or {}).get("title"),
                    line=line,
                    offset=start,
                    end_offset=end,
                )
            )
            index = close
        elif child.type == "image":
            links.append(
                MarkdownLink(
                    kind="image",
                    text=(child.content or "").strip(),
                    target=(child.attrs or {}).get("src", ""),
                    title=(child.attrs or {}).get("title"),
                    line=line,
                    offset=start,
                    end_offset=end,
                )
            )
        index += 1
    return links


def _plain_inline(token) -> str:
    if token is None:
        return ""
    parts = []
    for child in token.children or []:
        if child.type in {"text", "code_inline", "image"}:
            parts.append(child.content)
        elif child.type in {"softbreak", "hardbreak"}:
            parts.append(" ")
    return "".join(parts).strip() or (token.content or "").strip()


def _unique_slug(text: str, seen: dict[str, int]) -> str:
    base = re.sub(r"[^\w\s-]", "", text.strip().lower(), flags=re.UNICODE)
    base = re.sub(r"[\s_]+", "-", base).strip("-") or "section"
    count = seen.get(base, 0)
    seen[base] = count + 1
    return base if count == 0 else f"{base}-{count}"


def _sections(
    text: str, starts: list[int], headings: list[MarkdownHeading]
) -> list[MarkdownSection]:
    sections = []
    if text and (not headings or headings[0].offset > 0):
        end = headings[0].offset if headings else len(text)
        sections.append(
            MarkdownSection(
                ordinal=0,
                level=0,
                heading=None,
                slug=None,
                start_line=1,
                end_line=max(1, bisect_right(starts, max(end - 1, 0))),
                start_offset=0,
                end_offset=end,
            )
        )
    for position, heading in enumerate(headings):
        end = headings[position + 1].offset if position + 1 < len(headings) else len(text)
        sections.append(
            MarkdownSection(
                ordinal=len(sections),
                level=heading.level,
                heading=heading.text,
                slug=heading.slug,
                start_line=heading.line,
                end_line=max(1, bisect_right(starts, max(heading.offset, end - 1))),
                start_offset=heading.offset,
                end_offset=end,
            )
        )
    return sections
