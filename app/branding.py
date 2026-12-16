from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

DEFAULT_BRAND_COLOR = "#0f766e"
MAX_BRANDING_FETCH_BYTES = 2_097_152  # 2 MiB
MAX_BRANDING_REDIRECTS = 5

_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_CSS_BRAND_VAR_RE = re.compile(
    r"--(?:brand|primary|accent|theme)[a-z0-9_-]*\s*:\s*(#[0-9a-fA-F]{6})\b",
    re.IGNORECASE,
)
_INVALID_BODY_CLASS_RE = re.compile(r"[^a-zA-Z0-9 _:/-]+")
_TAILWIND_CONFIG_PREFIX_RE = re.compile(r"^tailwind\.config\s*=\s*\{")
_TAILWIND_CONFIG_FORBIDDEN_RE = re.compile(
    r"(<|>|</|\beval\s*\(|\bFunction\s*\(|\bimport\s*\(|;\s*function\b|\bdocument\.|\bwindow\.|\bfetch\s*\()",
    re.IGNORECASE,
)
_STRIPPED_BLOCK_TAGS: frozenset[str] = frozenset({"script", "iframe", "object", "embed"})
_VOID_TAGS: frozenset[str] = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)


class BrandingError(RuntimeError):
    """Raised when fetching or extracting website branding fails."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _is_disallowed_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _validate_fetch_url(url: str, *, allow_private_hosts: bool) -> None:
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise BrandingError(f"Unsupported URL scheme {scheme!r} for branding fetch: {url}")
    hostname = parsed.hostname
    if not hostname:
        raise BrandingError(f"Website URL missing hostname: {url}")

    if allow_private_hosts:
        return

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise BrandingError(f"Failed to resolve host {hostname!r} for {url}: {exc}") from exc

    if not addr_infos:
        raise BrandingError(f"No DNS records found for host {hostname!r}")

    for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
        ip_str = str(sockaddr[0])
        if _is_disallowed_ip(ip_str):
            raise BrandingError(f"Refusing to fetch disallowed non-public IP {ip_str} for {url}")


def fetch_website_html(
    url: str,
    *,
    timeout_seconds: float = 15.0,
    allow_private_hosts: bool = False,
) -> tuple[str, str]:
    """Fetch website HTML safely (SSRF-protected, size-bounded, validated redirects)."""
    opener = urllib.request.build_opener(_NoRedirectHandler())
    current_url = url.strip()

    for hop in range(MAX_BRANDING_REDIRECTS + 1):
        _validate_fetch_url(current_url, allow_private_hosts=allow_private_hosts)
        request = urllib.request.Request(
            current_url,
            method="GET",
            headers={"User-Agent": "ClinicBlogBrandingCloner/1.0"},
        )
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                final_url = str(response.geturl())
                charset = response.headers.get_content_charset() or "utf-8"
                raw_bytes = response.read(MAX_BRANDING_FETCH_BYTES + 1)
                if len(raw_bytes) > MAX_BRANDING_FETCH_BYTES:
                    raise BrandingError(
                        f"Website HTML exceeded {MAX_BRANDING_FETCH_BYTES} bytes for {final_url}"
                    )
                return raw_bytes.decode(charset, errors="replace"), final_url
        except urllib.error.HTTPError as exc:
            if exc.code in _REDIRECT_STATUS_CODES:
                location = exc.headers.get("Location") if exc.headers else None
                if not location:
                    raise BrandingError(
                        f"Redirect HTTP {exc.code} missing Location header for {current_url}"
                    ) from exc
                if hop >= MAX_BRANDING_REDIRECTS:
                    raise BrandingError(
                        f"Exceeded maximum redirects ({MAX_BRANDING_REDIRECTS}) for {url}"
                    ) from exc
                current_url = urllib.parse.urljoin(current_url, location.strip())
                continue
            raise BrandingError(f"Website returned HTTP {exc.code} for {current_url}") from exc
        except urllib.error.URLError as exc:
            raise BrandingError(f"Failed to fetch website {current_url}: {exc.reason}") from exc

    raise BrandingError(f"Failed to fetch website {url}")


def _sanitize_body_class(raw_class: str) -> str:
    cleaned = _INVALID_BODY_CLASS_RE.sub("", raw_class)
    return " ".join(cleaned.split())


def _is_allowed_tailwind_cdn_url(raw_src: str) -> str | None:
    cleaned = raw_src.strip()
    if not cleaned:
        return None
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        return None
    if (parsed.hostname or "").lower() != "cdn.tailwindcss.com":
        return None
    return cleaned


def _has_balanced_braces(text: str) -> bool:
    depth = 0
    in_string: str | None = None
    escaped = False
    started = False
    end_idx = -1

    for idx, ch in enumerate(text):
        if in_string is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_string:
                in_string = None
            continue

        if ch in {"'", '"'}:
            in_string = ch
        elif ch == "{":
            started = True
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
            if depth == 0 and started:
                end_idx = idx
                break

    if not started or depth != 0 or in_string is not None or end_idx == -1:
        return False

    trailing = text[end_idx + 1 :].strip()
    return trailing in {"", ";"}


def _is_safe_tailwind_config(raw_body: str) -> bool:
    trimmed = raw_body.strip()
    if not trimmed:
        return False
    if not _TAILWIND_CONFIG_PREFIX_RE.match(trimmed):
        return False
    if _TAILWIND_CONFIG_FORBIDDEN_RE.search(trimmed):
        return False
    brace_start = trimmed.find("{")
    if brace_start == -1:
        return False
    return _has_balanced_braces(trimmed[brace_start:])


def _rewrite_url_attr(value: str, base_url: str) -> str | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    lower = cleaned.lower()
    if lower.startswith(("javascript:", "vbscript:", "data:")):
        return None
    if lower.startswith(("#", "mailto:", "tel:")):
        return cleaned
    return urllib.parse.urljoin(base_url, cleaned)


def _format_attrs(attrs: list[tuple[str, str | None]], base_url: str) -> str:
    rendered: list[str] = []
    for raw_name, raw_val in attrs:
        name = raw_name.lower()
        if name.startswith("on"):
            continue
        if raw_val is None:
            rendered.append(name)
            continue
        val = raw_val
        if name in {"href", "src"}:
            rewritten = _rewrite_url_attr(val, base_url)
            if rewritten is None:
                continue
            val = rewritten
        escaped = html.escape(val, quote=True)
        rendered.append(f'{name}="{escaped}"')
    return (" " + " ".join(rendered)) if rendered else ""


class _BrandingHTMLParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=False)
        self._base_url = base_url

        self.head_assets: list[str] = []
        self.theme_color: str | None = None
        self.body_class: str = ""
        self.css_texts: list[str] = []

        self._body_seen = False
        self._in_style = False
        self._current_style_parts: list[str] = []

        self._script_mode: str | None = None  # "tailwind_cdn" | "tailwind_config"
        self._script_src: str | None = None
        self._script_parts: list[str] = []

        self._capture_target: str | None = None
        self._capture_depth = 0
        self._skip_depth = 0

        self.header_parts: list[str] = []
        self.nav_parts: list[str] = []
        self.footer_parts: list[str] = []

        self._header_done = False
        self._nav_done = False
        self._footer_done = False

    def _active_buffer(self) -> list[str] | None:
        if self._capture_target == "header":
            return self.header_parts
        if self._capture_target == "nav":
            return self.nav_parts
        if self._capture_target == "footer":
            return self.footer_parts
        return None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if lower == "body" and not self._body_seen:
            self._body_seen = True
            raw_cls = attr_map.get("class", "")
            if raw_cls:
                self.body_class = _sanitize_body_class(raw_cls)

        if (
            lower == "meta"
            and self.theme_color is None
            and attr_map.get("name", "").strip().lower() == "theme-color"
        ):
            candidate = attr_map.get("content", "").strip()
            if _HEX_COLOR_RE.fullmatch(candidate):
                self.theme_color = candidate.lower()

        if lower == "link":
            rel_tokens = attr_map.get("rel", "").lower().split()
            href = attr_map.get("href", "").strip()
            if "stylesheet" in rel_tokens and href:
                formatted = _format_attrs(attrs, self._base_url)
                if 'href="' in formatted:
                    self.head_assets.append(f"<link{formatted}>")

        if lower == "style" and not self._in_style:
            self._in_style = True
            self._current_style_parts = [f"<style{_format_attrs(attrs, self._base_url)}>"]

        if lower == "script" and self._capture_target is None and self._script_mode is None:
            src_val = attr_map.get("src", "").strip()
            id_val = attr_map.get("id", "").strip()
            allowed_cdn = _is_allowed_tailwind_cdn_url(src_val)
            if allowed_cdn is not None:
                self._script_mode = "tailwind_cdn"
                self._script_src = allowed_cdn
                self._script_parts = []
                return
            if id_val == "tailwind-config" and not src_val:
                self._script_mode = "tailwind_config"
                self._script_src = None
                self._script_parts = []
                return

        if self._capture_target is None:
            if lower == "header" and not self._header_done:
                self._capture_target = "header"
                self._capture_depth = 1
                self.header_parts.append(f"<header{_format_attrs(attrs, self._base_url)}>")
                return
            if lower == "nav" and not self._nav_done and not self._header_done:
                self._capture_target = "nav"
                self._capture_depth = 1
                self.nav_parts.append(f"<nav{_format_attrs(attrs, self._base_url)}>")
                return
            if lower == "footer" and not self._footer_done:
                self._capture_target = "footer"
                self._capture_depth = 1
                self.footer_parts.append(f"<footer{_format_attrs(attrs, self._base_url)}>")
                return
            return

        if lower in _STRIPPED_BLOCK_TAGS:
            if lower not in _VOID_TAGS:
                self._skip_depth += 1
            return

        if self._skip_depth > 0:
            if lower not in _VOID_TAGS:
                self._skip_depth += 1
            return

        if lower == self._capture_target:
            self._capture_depth += 1

        buf = self._active_buffer()
        if buf is not None:
            buf.append(f"<{lower}{_format_attrs(attrs, self._base_url)}>")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()

        if lower == "script" and self._script_mode is not None:
            body = "".join(self._script_parts)
            if self._script_mode == "tailwind_cdn" and self._script_src and not body.strip():
                safe_src = html.escape(self._script_src, quote=True)
                self.head_assets.append(f'<script src="{safe_src}"></script>')
            elif self._script_mode == "tailwind_config" and _is_safe_tailwind_config(body):
                self.head_assets.append(f'<script id="tailwind-config">{body.strip()}</script>')
            self._script_mode = None
            self._script_src = None
            self._script_parts = []
            return

        if lower == "style" and self._in_style:
            self._in_style = False
            self._current_style_parts.append("</style>")
            self.head_assets.append("".join(self._current_style_parts))
            self._current_style_parts = []

        if self._capture_target is None:
            return

        if self._skip_depth > 0:
            self._skip_depth -= 1
            return

        if lower in _VOID_TAGS:
            return

        buf = self._active_buffer()
        if buf is not None:
            buf.append(f"</{lower}>")

        if lower == self._capture_target:
            self._capture_depth -= 1
            if self._capture_depth <= 0:
                if self._capture_target == "header":
                    self._header_done = True
                elif self._capture_target == "nav":
                    self._nav_done = True
                elif self._capture_target == "footer":
                    self._footer_done = True
                self._capture_target = None
                self._capture_depth = 0

    def handle_data(self, data: str) -> None:
        if self._script_mode is not None:
            self._script_parts.append(data)
            return
        if self._in_style:
            self._current_style_parts.append(data)
            self.css_texts.append(data)
        if self._capture_target is not None and self._skip_depth == 0:
            buf = self._active_buffer()
            if buf is not None:
                buf.append(data)

    def handle_entityref(self, name: str) -> None:
        ref = f"&{name};"
        if self._script_mode is not None:
            self._script_parts.append(ref)
            return
        if self._in_style:
            self._current_style_parts.append(ref)
        if self._capture_target is not None and self._skip_depth == 0:
            buf = self._active_buffer()
            if buf is not None:
                buf.append(ref)

    def handle_charref(self, name: str) -> None:
        ref = f"&#{name};"
        if self._script_mode is not None:
            self._script_parts.append(ref)
            return
        if self._in_style:
            self._current_style_parts.append(ref)
        if self._capture_target is not None and self._skip_depth == 0:
            buf = self._active_buffer()
            if buf is not None:
                buf.append(ref)


def parse_branding_from_html(html_text: str, base_url: str) -> dict[str, str]:
    """Extract stylesheets, header/nav, footer, body_class, and brand_color from website HTML."""
    parser = _BrandingHTMLParser(base_url)
    parser.feed(html_text)
    parser.close()

    header_html = "".join(parser.header_parts).strip()
    if not header_html:
        header_html = "".join(parser.nav_parts).strip()
    footer_html = "".join(parser.footer_parts).strip()
    head_assets_html = "\n".join(parser.head_assets).strip()

    brand_color = parser.theme_color
    if brand_color is None:
        combined_css = "\n".join(parser.css_texts)
        match = _CSS_BRAND_VAR_RE.search(combined_css)
        if match:
            brand_color = match.group(1).lower()
    if brand_color is None or not _HEX_COLOR_RE.fullmatch(brand_color):
        brand_color = DEFAULT_BRAND_COLOR

    return {
        "head_assets_html": head_assets_html,
        "header_html": header_html,
        "footer_html": footer_html,
        "brand_color": brand_color,
        "body_class": parser.body_class,
    }


def clone_website_branding(
    url: str,
    *,
    timeout_seconds: float = 15.0,
    allow_private_hosts: bool = False,
) -> dict[str, str]:
    """Fetch a clinic website safely and extract reusable branding fragments."""
    html_text, final_url = fetch_website_html(
        url,
        timeout_seconds=timeout_seconds,
        allow_private_hosts=allow_private_hosts,
    )
    return parse_branding_from_html(html_text, final_url)
