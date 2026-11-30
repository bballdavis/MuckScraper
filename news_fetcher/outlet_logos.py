# news_fetcher/outlet_logos.py
"""Images for cards that have none.

A card shows, in order: its article's image, another article's image in the
same story, the outlet's logo, then the outlet's name set as a masthead. Two
passes here fill the gaps behind that chain, and both run on every fetch run:

- `retry_missing_images` fetches each recent article that has no image once
  more and reads the page's og:image (scraper.extract_page_image). New
  articles get this at ingestion from the page the scraper already fetched;
  this covers the ones whose scrape was deferred, blocked or failed early.
- `refresh_outlet_logos` resolves each outlet's icon from its home page
  (apple-touch-icon, a large rel=icon, the web app manifest's large PNG icons,
  the msapplication tile, the JSON-LD publisher logo, then the small icons and
  well-known paths, then Google's favicon service) and stores the URL on the
  outlet, so the web cards and /api/v1 serve the same one. SVG is skipped: the
  iOS app's image views can't draw it. Each candidate's pixels are checked
  (`analyze_logo`): a blank image is passed over, as a site's blank
  placeholder at /apple-touch-icon.png used to be taken for the logo, and a
  logo that is pale on a transparent background is marked `light`, so the web
  draws it on a dark tile instead of losing it on a white one.
"""

import json
import logging
import re
from io import BytesIO
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

# A found logo is looked up again after a month; a miss after a week.
LOGO_RECHECK_DAYS = 30
MISSING_LOGO_RECHECK_DAYS = 7
LOGOS_PER_RUN = 40
# Smallest rel=icon worth showing on a card; apple-touch-icons are always big.
MIN_ICON_SIZE = 96
# Icons the manifest lists below this are too small to fit a menu tile well.
MANIFEST_MIN_ICON_SIZE = 144
IMAGE_RETRY_DAYS = 3
IMAGE_RETRIES_PER_RUN = 40
TIMEOUT = 8
# Logos are small; a larger body is not read for its pixels.
MAX_LOGO_BYTES = 1_000_000
# An image thinner than this is a tracking pixel, not a logo.
MIN_LOGO_SIDE = 8
# Mean brightness (0-255) of a transparent logo's visible pixels above which it
# would vanish on a white tile.
LIGHT_LOGO_LUMINANCE = 190

_ORG_TYPES = {"Organization", "NewsMediaOrganization", "Corporation", "WebSite"}
# Tried when the home page names no icon, or can't be read (bot walls, 403s).
WELL_KNOWN_ICON_PATHS = ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/favicon.ico")


def site_root(url):
    """https://host/ for an article or outlet URL, or None."""
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}/"


def _icon_size(tag):
    sizes = re.findall(r"(\d+)\s*x\s*\d+", tag.get("sizes") or "", re.I)
    return max((int(s) for s in sizes), default=0)


def _is_svg(url, tag=None):
    if tag is not None and "svg" in (tag.get("type") or "").lower():
        return True
    return urlparse(url).path.lower().endswith(".svg")


def _absolute(href, base_url):
    if not href or not href.strip() or href.strip().startswith("data:"):
        return None
    url = urljoin(base_url, href.strip())
    return url if urlparse(url).scheme in ("http", "https") else None


def _json_ld_logo(soup, base_url):
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            payload = json.loads(script.string or script.get_text() or "")
        except Exception:
            continue
        items = payload if isinstance(payload, list) else [payload]
        items += [g for item in items if isinstance(item, dict) for g in item.get("@graph", []) or []]
        for item in items:
            if not isinstance(item, dict):
                continue
            kinds = item.get("@type")
            kinds = set(kinds) if isinstance(kinds, list) else {kinds}
            owners = [item] if kinds & _ORG_TYPES else []
            if isinstance(item.get("publisher"), dict):
                owners.append(item["publisher"])
            for owner in owners:
                logo = owner.get("logo")
                if isinstance(logo, dict):
                    logo = logo.get("url") or logo.get("contentUrl")
                url = _absolute(logo, base_url) if isinstance(logo, str) else None
                if url and not _is_svg(url):
                    return url
    return None


def manifest_url(html, page_url):
    """The web app manifest the home page links to, or None."""
    try:
        soup = BeautifulSoup(html or "", "html.parser")
    except Exception:
        return None
    for tag in soup.find_all("link", href=True):
        if "manifest" in [r.lower() for r in (tag.get("rel") or [])]:
            return _absolute(tag["href"], page_url)
    return None


def _manifest_icons(text, base_url):
    """Large PNG, JPEG or WebP icons from a web app manifest's JSON, best first."""
    try:
        payload = json.loads(text or "")
    except Exception:
        return []
    icons = payload.get("icons") if isinstance(payload, dict) else None
    found = []
    for icon in icons if isinstance(icons, list) else []:
        if not isinstance(icon, dict):
            continue
        kind = str(icon.get("type") or "").lower()
        url = _absolute(icon.get("src"), base_url) if isinstance(icon.get("src"), str) else None
        if not url or _is_svg(url) or (kind and not kind.startswith("image/")) or "svg" in kind:
            continue
        size = max((int(s) for s in re.findall(r"(\d+)\s*x\s*\d+", str(icon.get("sizes") or ""), re.I)), default=0)
        if size >= MANIFEST_MIN_ICON_SIZE:
            found.append((size, url))
    return [url for _, url in sorted(found, key=lambda t: -t[0])]


def logo_candidates(html, page_url, manifest_icons=()):
    """Icon URLs from a home page, best first, without duplicates. `manifest_icons`
    are the web app manifest's icons (see `_manifest_icons`), which the caller
    fetches because this function only reads the HTML."""
    try:
        soup = BeautifulSoup(html or "", "html.parser")
    except Exception:
        soup = BeautifulSoup("", "html.parser")

    touch, large, small = [], [], []
    for tag in soup.find_all("link", href=True):
        rels = [r.lower() for r in (tag.get("rel") or [])]
        url = _absolute(tag["href"], page_url)
        if not url or _is_svg(url, tag):
            continue
        size = _icon_size(tag)
        if any(r.startswith("apple-touch-icon") for r in rels):
            touch.append((size, url))
        elif "icon" in rels:
            (large if size >= MIN_ICON_SIZE else small).append((size, url))

    # Windows tile icons are PNGs of 144px or more, usually set for the news
    # brand, when the page has no touch icon of its own.
    tile = soup.find("meta", attrs={"name": re.compile(r"^msapplication-TileImage$", re.I)})
    tile_url = _absolute(tile.get("content"), page_url) if tile and tile.get("content") else None
    if tile_url and not _is_svg(tile_url):
        large.append((MANIFEST_MIN_ICON_SIZE, tile_url))

    ordered = [url for _, url in sorted(touch, key=lambda t: -t[0])]
    ordered += [url for _, url in sorted(large, key=lambda t: -t[0])]
    ordered += list(manifest_icons)
    ld_logo = _json_ld_logo(soup, page_url)
    if ld_logo:
        ordered.append(ld_logo)
    ordered += [url for _, url in sorted(small, key=lambda t: -t[0])]
    root = site_root(page_url)
    if root:
        ordered += [urljoin(root, path) for path in WELL_KNOWN_ICON_PATHS]

    seen, out = set(), []
    for url in ordered:
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def analyze_logo(data):
    """What a logo's pixels say: "blank" (nothing to see, or a 1px tracker),
    "light" (pale marks on a transparent background, lost on white), "dark"
    (everything else, which a white tile shows fine), or None when the bytes
    are not an image Pillow can read."""
    try:
        from PIL import Image
        image = Image.open(BytesIO(data))
        image.load()
        width, height = image.size
        rgba = image.convert("RGBA")
    except Exception:
        return None
    if min(width, height) < MIN_LOGO_SIDE:
        return "blank"
    rgba.thumbnail((48, 48))
    raw = rgba.tobytes()
    pixels = [raw[i:i + 4] for i in range(0, len(raw), 4)]
    ink = [(r, g, b) for r, g, b, a in pixels if a >= 64]
    if len(ink) < 0.02 * len(pixels):
        return "blank"
    lums = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in ink]
    mean = sum(lums) / len(lums)
    if 1 - len(ink) / len(pixels) < 0.1:
        # Opaque: the image brings its own background. Only a flat near-white
        # square shows nothing.
        return "blank" if mean >= 245 and max(lums) - min(lums) <= 12 else "dark"
    return "light" if mean >= LIGHT_LOGO_LUMINANCE else "dark"


def _read_body(response):
    """A response's bytes up to MAX_LOGO_BYTES, or b"" when it is longer or
    can't be read."""
    chunks = getattr(response, "iter_content", None)
    if chunks is None:
        return b""
    data = b""
    try:
        for chunk in chunks(65536):
            data += chunk
            if len(data) > MAX_LOGO_BYTES:
                return b""
    except requests.RequestException:
        return b""
    return data


def _probe_logo(url, session):
    """("ok", tone), ("blank", None) or ("missing", None) for an icon URL.
    tone is analyze_logo's answer, None when the body wasn't read."""
    try:
        response = session.get(url, headers=_headers(), timeout=TIMEOUT, stream=True, allow_redirects=True)
    except requests.RequestException:
        return "missing", None
    try:
        kind = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not (response.status_code == 200 and kind.startswith("image/") and "svg" not in kind):
            return "missing", None
        data = _read_body(response)
        tone = analyze_logo(data) if data else None
        return ("blank", None) if tone == "blank" else ("ok", tone)
    finally:
        response.close()


def _is_image(url, session):
    return _probe_logo(url, session)[0] == "ok"


def _headers():
    from news_fetcher.scraper import HEADERS_DEFAULT
    return HEADERS_DEFAULT


def _manifest_text(url, session):
    try:
        response = session.get(url, headers=_headers(), timeout=TIMEOUT)
        return response.text if response.status_code == 200 else ""
    except requests.RequestException:
        return ""


def resolve_logo_with_tone(site_url, session=None):
    """(url, tone) of the first icon of `site_url`'s home page that really is
    an image with something in it, or (None, None)."""
    session = session or requests
    root = site_root(site_url)
    if not root:
        return None, None
    html, page_url = "", root
    try:
        response = session.get(root, headers=_headers(), timeout=TIMEOUT)
        if response.status_code == 200:
            html, page_url = response.text, response.url or root
    except requests.RequestException as exc:
        logger.info("  [Logos] Home page failed for %s: %s", root, exc)
    manifest = manifest_url(html, page_url)
    icons = _manifest_icons(_manifest_text(manifest, session), manifest) if manifest else []
    for candidate in logo_candidates(html, page_url, icons) + [favicon_service_url(root)]:
        state, tone = _probe_logo(candidate, session)
        if state == "ok":
            return candidate, tone
        if state == "blank":
            logger.info("  [Logos] Skipping blank icon %s", candidate)
    return None, None


def resolve_logo(site_url, session=None):
    """The first icon of `site_url`'s home page that really is an image."""
    return resolve_logo_with_tone(site_url, session)[0]


def favicon_service_url(site_url):
    """Google's favicon service for the site: the last resort when the
    publisher's own server turns the lookup away, as bot walls do (the
    Washington Post's cards had no logo on 2026-10-22). It serves a PNG up to
    128px, and 404s for a site it has no icon for."""
    host = urlparse(site_url).netloc.lower().removeprefix("www.")
    return f"https://www.google.com/s2/favicons?domain={host}&sz=128"


def _outlet_site(outlet):
    if site_root(outlet.url):
        return outlet.url
    newest = max((a for a in outlet.articles if site_root(a.url)), key=lambda a: a.date or datetime.min, default=None)
    return newest.url if newest else None


def outlets_due(now=None):
    from aggregator.models import Outlet
    now = now or datetime.utcnow()
    found_before = now - timedelta(days=LOGO_RECHECK_DAYS)
    missing_before = now - timedelta(days=MISSING_LOGO_RECHECK_DAYS)
    return (
        Outlet.query
        .filter(
            (Outlet.logo_checked_at.is_(None))
            | ((Outlet.logo_url.isnot(None)) & (Outlet.logo_checked_at < found_before))
            | ((Outlet.logo_url.is_(None)) & (Outlet.logo_checked_at < missing_before))
        )
        .order_by(Outlet.logo_checked_at.asc().nullsfirst(), Outlet.id)
        .limit(LOGOS_PER_RUN)
        .all()
    )


def refresh_outlet_logos(now=None, session=None, resolve=resolve_logo_with_tone):
    """Look up the logo of each outlet that is due. One lookup per domain.
    `resolve` returns (url, tone); a bare url (or None) is accepted too."""
    from aggregator import db
    now = now or datetime.utcnow()
    stats = {"checked": 0, "found": 0, "missing": 0}
    by_domain = {}
    for outlet in outlets_due(now):
        site = _outlet_site(outlet)
        domain = urlparse(site).netloc.lower().removeprefix("www.") if site else None
        if domain and domain not in by_domain:
            found = resolve(site, session=session)
            by_domain[domain] = found if isinstance(found, tuple) else (found, None)
        url, tone = by_domain.get(domain) or (None, None) if domain else (None, None)
        # A failed recheck keeps the logo already found; the cards fall back
        # to the placeholder if it ever stops loading.
        if url:
            outlet.logo_url, outlet.logo_tone = url, tone
        outlet.logo_checked_at = now
        stats["checked"] += 1
        stats["found" if outlet.logo_url else "missing"] += 1
    db.session.commit()
    logger.info("  [Logos] %s outlets checked, %s logos found", stats["checked"], stats["found"])
    return stats


def backfill_logo_tones(session=None, limit=LOGOS_PER_RUN):
    """Look at the logos stored before tones existed: one probe per distinct
    URL, `limit` outlets a run. A blank one is dropped and the outlet queued
    for a fresh lookup (which skips blanks), so a site's placeholder stops
    showing as an empty tile."""
    from aggregator import db
    from aggregator.models import Outlet
    session = session or requests
    stats = {"checked": 0, "blank": 0}
    seen = {}
    rows = (Outlet.query.filter(Outlet.logo_url.isnot(None), Outlet.logo_url != "", Outlet.logo_tone.is_(None))
            .order_by(Outlet.id).limit(limit).all())
    for outlet in rows:
        if outlet.logo_url not in seen:
            seen[outlet.logo_url] = _probe_logo(outlet.logo_url, session)
        state, tone = seen[outlet.logo_url]
        stats["checked"] += 1
        if state == "blank":
            outlet.logo_url, outlet.logo_tone, outlet.logo_checked_at = None, None, None
            stats["blank"] += 1
        else:
            # An unreadable or missing logo is left as "dark" so it isn't
            # probed every run; the monthly recheck sets the real tone.
            outlet.logo_tone = tone or "dark"
    db.session.commit()
    if rows:
        logger.info("  [Logos] %s stored logos checked, %s blank", stats["checked"], stats["blank"])
    return stats


def articles_missing_images(now=None):
    from aggregator.models import Article
    now = now or datetime.utcnow()
    return (
        Article.query
        .filter(
            (Article.image_url.is_(None)) | (Article.image_url == ""),
            Article.image_checked_at.is_(None),
            Article.date >= now - timedelta(days=IMAGE_RETRY_DAYS),
        )
        .order_by(Article.date.desc())
        .limit(IMAGE_RETRIES_PER_RUN)
        .all()
    )


def retry_missing_images(now=None, fetch=None):
    """Read the og:image of each recent article that has no image, once."""
    from aggregator import db
    from news_fetcher import scraper
    now = now or datetime.utcnow()
    fetch = fetch or scraper._fetch_html
    stats = {"checked": 0, "found": 0}
    for article in articles_missing_images(now):
        article.image_checked_at = now
        stats["checked"] += 1
        if article.is_roundup or scraper.is_domain_blocked(article.url) or scraper.should_skip(article.url):
            continue
        try:
            response = fetch(article.url)
        except Exception as exc:
            logger.info("  [Images] Page fetch failed for %s: %s", (article.url or "")[:60], exc)
            continue
        image = scraper.extract_page_image(response.text, article.url)
        if image:
            article.image_url = image
            stats["found"] += 1
    db.session.commit()
    logger.info("  [Images] %s imageless articles retried, %s images found", stats["checked"], stats["found"])
    return stats


def refresh_card_images():
    """The scheduler's step: article images first, then outlet logos."""
    images = retry_missing_images()
    backfill_logo_tones()
    return {"article_images": images, "outlet_logos": refresh_outlet_logos()}
