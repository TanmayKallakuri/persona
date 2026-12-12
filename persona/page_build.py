"""Builds the persona page: the template with the persona put into its one data block."""

from __future__ import annotations

import json

BLOCK_OPEN = '<script id="persona-data" type="application/json">'
BLOCK_CLOSE = "</script>"


def embed(persona: object) -> str:
    """The persona as JSON that cannot end the block it sits in: ASCII only, and every
    <, > and & written as its \\u escape."""
    text = json.dumps(persona, ensure_ascii=True, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def build_page(template: str, persona: object) -> str:
    """The template with the content of its data block replaced. Raises ValueError when
    the template does not hold exactly one such block."""
    if template.count(BLOCK_OPEN) != 1:
        raise ValueError("The template must hold exactly one persona-data block.")
    start = template.index(BLOCK_OPEN) + len(BLOCK_OPEN)
    end = template.find(BLOCK_CLOSE, start)
    if end < 0:
        raise ValueError("The template's persona-data block is not closed.")
    return template[:start] + embed(persona) + template[end:]
