"""Turn an email body into the plain text that is checked, stored (briefly) and given to extraction.
HTML becomes text; reply history (lines quoted with ">"), signatures (after a "-- " line) and the usual
mobile footers are dropped. The forwarded message itself is kept: in phase 0 it IS the content."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

MAX_CHARS = 20_000  # an item longer than this is cut here (logged by the caller); emails rarely are


class _Text(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self._BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag in self._BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def html_to_text(body: str) -> str:
    p = _Text()
    p.feed(body)
    p.close()
    return html.unescape("".join(p.out))


_FOOTERS = re.compile(r"(?im)^(?:sent from my \w+.*|get outlook for \w+.*)$")


def normalise(body: str, *, is_html: bool = False) -> str:
    text = html_to_text(body) if is_html else body
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in text.split("\n"):
        if line.rstrip() == "--":  # RFC 3676 signature separator ("-- "); everything after it is signature
            break
        if line.lstrip().startswith(">"):
            continue
        lines.append(line.rstrip())
    text = _FOOTERS.sub("", "\n".join(lines))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:MAX_CHARS]
