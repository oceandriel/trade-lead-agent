"""Lightweight standard-library website crawler and business email extractor."""

from __future__ import annotations

import gzip
import html
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24}")

IGNORED_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".eot", ".pdf", ".mp4",
)

IGNORED_DOMAINS = {
    "example.com", "example.org", "domain.com", "email.com", "yourdomain.com",
    "sentry.io", "wixpress.com", "wix.com", "squarespace.com", "shopify.com",
    "wordpress.org", "wordpress.com", "w3.org", "schema.org", "googleapis.com",
    "gstatic.com", "cloudflare.com", "facebook.com", "instagram.com", "linkedin.com",
}

FREE_EMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "live.com",
    "aol.com", "icloud.com", "gmx.de", "gmx.net", "web.de", "qq.com", "163.com",
}

HIGH_PRIORITY_PREFIXES = {
    "sales": 35,
    "export": 35,
    "import": 35,
    "purchasing": 35,
    "procurement": 35,
    "buying": 32,
    "sourcing": 32,
    "wholesale": 30,
    "trade": 30,
    "b2b": 30,
    "business": 28,
    "inquiry": 28,
    "inquiries": 28,
    "enquiry": 28,
    "enquiries": 28,
    "info": 24,
    "contact": 24,
    "office": 22,
    "hello": 18,
    "team": 16,
    "service": 12,
}

LOW_PRIORITY_PREFIXES = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon",
    "postmaster", "abuse", "privacy", "gdpr", "legal", "hr", "careers",
    "jobs", "webmaster", "admin", "root", "bounce",
}

PRIORITY_PATH_KEYWORDS = (
    "contact", "kontakt", "contacto", "about", "company", "impressum",
    "imprint", "who-we-are", "product", "wholesale", "b2b", "dealer", "distributor",
)


def normalize_url(url: str) -> str:
    """Ensure URL has http/https scheme and clean whitespace."""
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if not cleaned.startswith(("http://", "https://")):
        cleaned = "https://" + cleaned
    return cleaned


def registrable_host(url: str) -> str:
    """Return lowercase host without leading www."""
    host = urllib.parse.urlparse(normalize_url(url)).netloc.lower()
    host = host.split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    return host


class _PageParser(HTMLParser):
    """Minimal HTML parser extracting title, meta description, text, links, and mailtos."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title_parts: list[str] = []
        self.descriptions: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.mailto_emails: set[str] = set()

        self._skip_depth = 0
        self._in_title = False
        self._current_href: str | None = None
        self._current_anchor: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript", "svg", "template"):
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            if name in ("description", "keywords") or prop == "og:description":
                content = attr_map.get("content", "").strip()
                if content:
                    self.descriptions.append(content)
        elif tag == "a":
            href = attr_map.get("href", "").strip()
            if href.lower().startswith("mailto:"):
                addr = href[7:].split("?", 1)[0].strip()
                if addr:
                    self.mailto_emails.add(addr.lower())
            elif href and not href.startswith(("#", "javascript:", "tel:")):
                abs_url = urllib.parse.urljoin(self.base_url, href)
                self._current_href = abs_url
                self._current_anchor = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("script", "style", "noscript", "svg", "template"):
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if tag == "title":
            self._in_title = False
        elif tag == "a" and self._current_href is not None:
            anchor_text = " ".join(self._current_anchor).strip()
            self.links.append((self._current_href, anchor_text))
            self._current_href = None
            self._current_anchor = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = " ".join(data.split())
        if not cleaned:
            return
        if self._in_title:
            self.title_parts.append(cleaned)
        if self._current_href is not None:
            self._current_anchor.append(cleaned)
        self.text_parts.append(cleaned)


def _decode_body(raw: bytes, headers: Any) -> str:
    encoding = headers.get("Content-Encoding", "").lower() if headers else ""
    if "gzip" in encoding:
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    elif "deflate" in encoding:
        try:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
        except zlib.error:
            try:
                raw = zlib.decompress(raw)
            except zlib.error:
                pass

    charset = "utf-8"
    if headers and hasattr(headers, "get_content_charset"):
        charset = headers.get_content_charset() or "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def fetch_html(url: str, timeout: int = 12) -> tuple[str, str]:
    """Fetch an HTML page and return (final_url, html_text)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if ctype and "html" not in ctype and "xml" not in ctype and "text" not in ctype:
            raise ValueError(f"Unsupported Content-Type: {ctype}")
        raw = resp.read(1_500_000)  # Cap at 1.5 MB per page
        text = _decode_body(raw, resp.headers)
        return resp.geturl() or url, text


def is_valid_business_email(email: str) -> bool:
    """Filter out image filenames, placeholders, and obvious noreply addresses."""
    e = email.strip().lower()
    if "@" not in e or len(e) > 120:
        return False
    local, domain = e.split("@", 1)
    if not local or not domain or "." not in domain:
        return False
    if any(e.endswith(ext) for ext in IGNORED_EXTENSIONS):
        return False
    if domain in IGNORED_DOMAINS:
        return False
    if local in ("noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon"):
        return False
    if local.startswith("u00") or "\\" in e:
        return False
    return True


def score_email(email: str, site_host: str, source_url: str, from_mailto: bool) -> tuple[int, str]:
    """Score a candidate email address for B2B outreach suitability."""
    e = email.strip().lower()
    local, domain = e.split("@", 1)
    score = 20
    reasons: list[str] = []

    if site_host and (domain == site_host or domain.endswith("." + site_host)):
        score += 40
        reasons.append("matches company domain")
    elif domain in FREE_EMAIL_DOMAINS:
        score -= 10
        reasons.append("free webmail")

    if local in HIGH_PRIORITY_PREFIXES:
        score += HIGH_PRIORITY_PREFIXES[local]
        reasons.append(f"B2B role prefix ({local}@)")
    elif local in LOW_PRIORITY_PREFIXES:
        score -= 20
        reasons.append(f"low-priority prefix ({local}@)")

    if from_mailto:
        score += 15
        reasons.append("mailto link")

    lower_src = source_url.lower()
    if any(k in lower_src for k in ("contact", "kontakt", "impressum", "about")):
        score += 10
        reasons.append("found on contact/about page")

    return max(0, min(100, score)), ", ".join(reasons) or "extracted from page"


def extract_emails_from_html(
    html_text: str,
    *,
    source_url: str,
    site_host: str,
    mailto_emails: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Extract and score business emails from HTML content."""
    unescaped = html.unescape(html_text)
    found_regex = {m.group(0).lower() for m in EMAIL_RE.finditer(unescaped)}
    mailtos = {e.lower() for e in (mailto_emails or set())}
    all_candidates = found_regex | mailtos

    results: list[dict[str, Any]] = []
    for email in sorted(all_candidates):
        if not is_valid_business_email(email):
            continue
        is_mailto = email in mailtos
        sc, reason = score_email(email, site_host, source_url, is_mailto)
        results.append(
            {
                "email": email,
                "source_url": source_url,
                "score": sc,
                "reason": reason,
            }
        )
    return results


def _select_subpages(links: list[tuple[str, str]], base_url: str, site_host: str, max_pages: int = 3) -> list[str]:
    """Pick top internal contact/about/product pages to crawl."""
    candidates: list[tuple[int, str]] = []
    seen: set[str] = {base_url.rstrip("/")}

    for href, anchor in links:
        parsed = urllib.parse.urlparse(href)
        if parsed.scheme not in ("http", "https"):
            continue
        if registrable_host(href) != site_host:
            continue
        clean_url = urllib.parse.urlunparse(
            (parsed.scheme, parsed.netloc, parsed.path, "", "", "")
        ).rstrip("/")
        if not clean_url or clean_url in seen:
            continue
        lower_path = parsed.path.lower()
        if any(lower_path.endswith(ext) for ext in IGNORED_EXTENSIONS):
            continue

        rank = 0
        combined = f"{lower_path} {anchor.lower()}"
        if any(k in combined for k in ("contact", "kontakt", "contacto", "impressum", "imprint")):
            rank += 50
        if any(k in combined for k in ("about", "company", "who-we-are", "ueber-uns")):
            rank += 35
        if any(k in combined for k in ("product", "wholesale", "b2b", "dealer", "catalog")):
            rank += 20
        if rank > 0:
            seen.add(clean_url)
            candidates.append((rank, clean_url))

    candidates.sort(key=lambda x: (-x[0], len(x[1])))
    return [u for _, u in candidates[:max_pages]]


@dataclass(slots=True)
class WebsiteAnalysisResult:
    """Structured output from analyzing a prospect's website."""

    status: str  # crawled | no_website | failed
    error: str = ""
    site_title: str = ""
    site_description: str = ""
    site_summary: str = ""
    pages_crawled: int = 0
    emails: list[dict[str, Any]] = field(default_factory=list)
    best_email: str = ""


def analyze_website(
    website_url: str,
    *,
    timeout: int = 12,
    max_subpages: int = 3,
    fetcher: Any = None,
) -> WebsiteAnalysisResult:
    """Crawl homepage + key contact/about pages and extract business emails & summary."""
    norm_url = normalize_url(website_url)
    if not norm_url:
        return WebsiteAnalysisResult(status="no_website")

    fetch_fn = fetcher or fetch_html
    site_host = registrable_host(norm_url)

    try:
        final_url, home_html = fetch_fn(norm_url, timeout=timeout)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, OSError) as exc:
        return WebsiteAnalysisResult(status="failed", error=str(exc)[:300])

    home_parser = _PageParser(final_url)
    home_parser.feed(home_html)

    site_title = " ".join(home_parser.title_parts).strip()[:250]
    site_description = " | ".join(dict.fromkeys(home_parser.descriptions))[:500]
    text_snippets: list[str] = [" ".join(home_parser.text_parts)[:2500]]

    email_map: dict[str, dict[str, Any]] = {}
    for item in extract_emails_from_html(
        home_html,
        source_url=final_url,
        site_host=site_host,
        mailto_emails=home_parser.mailto_emails,
    ):
        email_map[item["email"]] = item

    pages_crawled = 1
    subpages = _select_subpages(home_parser.links, final_url, site_host, max_pages=max_subpages)

    # Fallback probe for /contact if no contact-like link was detected on homepage.
    if not subpages:
        parsed_home = urllib.parse.urlparse(final_url)
        root = f"{parsed_home.scheme}://{parsed_home.netloc}"
        subpages = [f"{root}/contact", f"{root}/about"]

    for sub_url in subpages:
        try:
            sub_final, sub_html = fetch_fn(sub_url, timeout=timeout)
        except Exception:
            continue
        pages_crawled += 1
        sub_parser = _PageParser(sub_final)
        sub_parser.feed(sub_html)
        sub_text = " ".join(sub_parser.text_parts)[:1500]
        if sub_text:
            text_snippets.append(f"[{urllib.parse.urlparse(sub_final).path or '/'}] {sub_text}")
        for item in extract_emails_from_html(
            sub_html,
            source_url=sub_final,
            site_host=site_host,
            mailto_emails=sub_parser.mailto_emails,
        ):
            existing = email_map.get(item["email"])
            if not existing or item["score"] > existing["score"]:
                email_map[item["email"]] = item

    ranked_emails = sorted(
        email_map.values(),
        key=lambda x: (-x["score"], x["email"]),
    )
    best_email = ranked_emails[0]["email"] if ranked_emails else ""
    summary = "\n\n".join(text_snippets)[:4500]

    return WebsiteAnalysisResult(
        status="crawled",
        site_title=site_title,
        site_description=site_description,
        site_summary=summary,
        pages_crawled=pages_crawled,
        emails=ranked_emails,
        best_email=best_email,
    )
