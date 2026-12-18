"""One list of blocks per document, rendered both as Markdown and as plain text, so the two always agree."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_SPACES = re.compile(r"[ \t\u00a0\u2000-\u200b\u3000]+")
_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>|])")


def clean(text: str) -> str:
    """One line of text: control characters out, runs of spaces made one."""
    text = re.sub(r"[\r\n\t\f\v]", " ", str(text or ""))
    text = "".join(ch for ch in text if ch >= " ")
    return _SPACES.sub(" ", text).strip()


@dataclass
class Block:
    kind: str                       # "h", "p", "li", "table", "pre"
    text: str = ""
    level: int = 0                  # heading level (1-6) or list depth (0, 1, 2 ...)
    rows: list[list[str]] = field(default_factory=list)
    ordered: bool = False


def heading(text: str, level: int) -> Block | None:
    text = clean(text)
    return Block("h", text, min(6, max(1, level))) if text else None


def para(text: str) -> Block | None:
    text = clean(text)
    return Block("p", text) if text else None


def item(text: str, depth: int = 0, ordered: bool = False) -> Block | None:
    text = clean(text)
    return Block("li", text, max(0, depth), ordered=ordered) if text else None


def table(rows: list[list]) -> Block | None:
    rows = [[clean(cell) for cell in row] for row in rows]
    rows = [row for row in rows if any(row)]
    if not rows:
        return None
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    keep = [i for i in range(width) if any(row[i] for row in rows)]          # empty columns out
    return Block("table", rows=[[row[i] for i in keep] for row in rows])


def pre(text: str) -> Block | None:
    text = str(text or "").strip("\n")
    return Block("pre", text) if text.strip() else None


def _md_cell(text: str) -> str:
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _md_inline(text: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", text) if any(ch in text for ch in "\\`*_[]<>|") else text


def to_markdown(blocks: list[Block | None]) -> str:
    out: list[str] = []
    previous = ""
    for block in blocks:
        if block is None:
            continue
        if block.kind == "h":
            piece = "#" * block.level + " " + _md_inline(block.text)
        elif block.kind == "p":
            piece = _md_inline(block.text)
        elif block.kind == "li":
            piece = "  " * block.level + ("1. " if block.ordered else "- ") + _md_inline(block.text)
        elif block.kind == "table":
            head, *body = block.rows
            lines = ["| " + " | ".join(_md_cell(c) for c in head) + " |",
                     "| " + " | ".join("---" for _ in head) + " |"]
            lines += ["| " + " | ".join(_md_cell(c) for c in row) + " |" for row in body]
            piece = "\n".join(lines)
        else:
            piece = "```\n" + block.text + "\n```"
        joiner = "\n" if (block.kind == "li" and previous == "li") else "\n\n"
        out.append((joiner if out else "") + piece)
        previous = block.kind
    return "".join(out).strip() + ("\n" if out else "")


def to_text(blocks: list[Block | None]) -> str:
    out: list[str] = []
    previous = ""
    for block in blocks:
        if block is None:
            continue
        if block.kind == "table":
            piece = "\n".join("\t".join(row) for row in block.rows)
        elif block.kind == "li":
            piece = "  " * block.level + "- " + block.text
        else:
            piece = block.text
        joiner = "\n" if (block.kind == "li" and previous == "li") else "\n\n"
        out.append((joiner if out else "") + piece)
        previous = block.kind
    return "".join(out).strip()
