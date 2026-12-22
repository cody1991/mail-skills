from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_DROP_WITH_CONTENT_TAGS = frozenset(
    {"script", "iframe", "object", "embed", "applet", "noscript", "form", "input", "textarea", "select"}
)
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_DANGEROUS_URI_RE = re.compile(r"^\s*(?:javascript|vbscript|data\s*:\s*text/html)\s*:", re.IGNORECASE)
_META_REFRESH_RE = re.compile(r"refresh", re.IGNORECASE)


class _EmailHTMLSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: list[str] = []
        self._drop_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _DROP_WITH_CONTENT_TAGS:
            if t not in _VOID_TAGS:
                self._drop_depth += 1
            return
        if self._drop_depth > 0:
            return
        if t == "base":
            return
        if t == "meta":
            for k, v in attrs:
                if k.lower() == "http-equiv" and v and _META_REFRESH_RE.search(v):
                    return

        clean_attrs: list[str] = []
        has_target = False
        has_rel = False
        for k, v in attrs:
            kl = k.lower().strip()
            if not kl or kl.startswith("on") or kl == "srcdoc":
                continue
            val = "" if v is None else v
            if kl in ("href", "src", "action", "xlink:href"):
                if _DANGEROUS_URI_RE.match(val):
                    continue
            if t == "a" and kl == "target":
                has_target = True
                val = "_blank"
            if t == "a" and kl == "rel":
                has_rel = True
                val = "noopener noreferrer"
            escaped_val = html.escape(val, quote=True)
            clean_attrs.append(f'{kl}="{escaped_val}"')

        if t == "a":
            if not has_target:
                clean_attrs.append('target="_blank"')
            if not has_rel:
                clean_attrs.append('rel="noopener noreferrer"')

        attr_str = (" " + " ".join(clean_attrs)) if clean_attrs else ""
        self._out.append(f"<{t}{attr_str}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _DROP_WITH_CONTENT_TAGS or t == "base" or self._drop_depth > 0:
            return
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _DROP_WITH_CONTENT_TAGS:
            if t not in _VOID_TAGS and self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or t in _VOID_TAGS or t == "base":
            return
        self._out.append(f"</{t}>")

    def handle_data(self, data: str) -> None:
        if self._drop_depth == 0:
            self._out.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._drop_depth == 0:
            self._out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._drop_depth == 0:
            self._out.append(f"&#{name};")

    def get_html(self) -> str:
        return "".join(self._out).strip()


def sanitize_email_html(raw_html: str, max_chars: int = 250_000) -> str:
    """Sanitize raw email HTML for safe rendering inside a sandboxed iframe."""
    if not raw_html:
        return ""
    if len(raw_html) > max_chars:
        raw_html = raw_html[:max_chars]
    parser = _EmailHTMLSanitizer()
    parser.feed(raw_html)
    parser.close()
    return parser.get_html()
