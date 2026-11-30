"""Tests for the card image fallbacks: the page's share image, outlet logos
(news_fetcher/outlet_logos.py), the API fields and the card's image box. No
network and no database."""
import os
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from jinja2 import Environment, FileSystemLoader

from news_fetcher import outlet_logos, scraper

TEMPLATES = os.path.join(os.path.dirname(__file__), "..", "aggregator", "templates")


class PageImageTests(unittest.TestCase):
    def test_og_image_made_absolute(self):
        html = '<head><meta property="og:image" content="/img/lead.jpg"></head>'
        self.assertEqual(scraper.extract_page_image(html, "https://www.cbsnews.com/news/a/"),
                         "https://www.cbsnews.com/img/lead.jpg")

    def test_twitter_then_json_ld(self):
        twitter = '<meta name="twitter:image" content="https://cdn.example.com/t.jpg">'
        self.assertEqual(scraper.extract_page_image(twitter, "https://example.com/a"), "https://cdn.example.com/t.jpg")
        ld = ('<script type="application/ld+json">{"@graph": [{"@type": "NewsArticle",'
              ' "image": [{"url": "https://cdn.example.com/ld.jpg"}]}]}</script>')
        self.assertEqual(scraper.extract_page_image(ld, "https://example.com/a"), "https://cdn.example.com/ld.jpg")

    def test_none_without_an_image(self):
        self.assertIsNone(scraper.extract_page_image("<p>text</p>", "https://example.com/a"))
        self.assertIsNone(scraper.extract_page_image('<meta property="og:image" content="data:x">', "https://e.com/"))

    def test_scrape_result_carries_the_share_image(self):
        page = SimpleNamespace(status_code=200, text='<meta property="og:image" content="https://e.com/i.jpg"><p>short</p>')
        with mock.patch.object(scraper, "_fetch_html", return_value=page), \
             mock.patch.object(scraper, "is_domain_blocked", return_value=False), \
             mock.patch.object(scraper, "update_retry_cache"), \
             mock.patch.object(scraper, "extract_article_html_bs4", return_value=None), \
             mock.patch.object(scraper, "build_variant_urls", return_value=[]):
            result = scraper._scrape_publisher("https://e.com/story", force=True)
        self.assertFalse(result.succeeded)
        self.assertEqual(result.image_url, "https://e.com/i.jpg")


class LogoCandidateTests(unittest.TestCase):
    HOME = """<head>
      <link rel="icon" href="/favicon-32.png" sizes="32x32">
      <link rel="icon" type="image/svg+xml" href="/logo.svg">
      <link rel="apple-touch-icon" href="/touch-120.png" sizes="120x120">
      <link rel="apple-touch-icon" href="/touch-180.png" sizes="180x180">
      <link rel="icon" href="https://cdn.cbsnews.com/icon-192.png" sizes="192x192">
      <script type="application/ld+json">{"@type": "NewsMediaOrganization",
        "logo": {"@type": "ImageObject", "url": "/brand.png"}}</script>
    </head>"""

    def test_order_and_svg_skipped(self):
        got = outlet_logos.logo_candidates(self.HOME, "https://www.cbsnews.com/")
        self.assertEqual(got, [
            "https://www.cbsnews.com/touch-180.png",
            "https://www.cbsnews.com/touch-120.png",
            "https://cdn.cbsnews.com/icon-192.png",
            "https://www.cbsnews.com/brand.png",
            "https://www.cbsnews.com/favicon-32.png",
            "https://www.cbsnews.com/apple-touch-icon.png",
            "https://www.cbsnews.com/apple-touch-icon-precomposed.png",
            "https://www.cbsnews.com/favicon.ico",
        ])

    def test_bare_page_falls_back_to_well_known_paths(self):
        self.assertEqual(outlet_logos.logo_candidates("", "https://apnews.com/"),
                         ["https://apnews.com/apple-touch-icon.png",
                          "https://apnews.com/apple-touch-icon-precomposed.png",
                          "https://apnews.com/favicon.ico"])

    def test_manifest_icons_after_the_page_icons_before_json_ld(self):
        page = ('<link rel="manifest" href="/site.webmanifest">'
                '<meta name="msapplication-TileImage" content="/tile-144.png">'
                '<script type="application/ld+json">{"@type": "NewsMediaOrganization",'
                ' "logo": "/brand.png"}</script>')
        icons = ["https://www.texastribune.org/icon-512.png"]
        self.assertEqual(outlet_logos.logo_candidates(page, "https://www.texastribune.org/", icons)[:4], [
            "https://www.texastribune.org/tile-144.png",
            "https://www.texastribune.org/icon-512.png",
            "https://www.texastribune.org/brand.png",
            "https://www.texastribune.org/apple-touch-icon.png",
        ])

    def test_manifest_link_and_its_large_png_icons(self):
        page = '<head><link rel="manifest" href="site.webmanifest"></head>'
        self.assertEqual(outlet_logos.manifest_url(page, "https://www.texastribune.org/"),
                         "https://www.texastribune.org/site.webmanifest")
        self.assertIsNone(outlet_logos.manifest_url("<p>x</p>", "https://e.com/"))
        manifest = (
            '{"icons": ['
            '{"src": "/icon-48.png", "sizes": "48x48", "type": "image/png"},'
            '{"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},'
            '{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},'
            '{"src": "/logo.svg", "sizes": "any", "type": "image/svg+xml"},'
            '{"src": "/maskable.webp", "sizes": "1024x1024", "type": "image/webp"}]}')
        self.assertEqual(outlet_logos._manifest_icons(manifest, "https://www.texastribune.org/site.webmanifest"), [
            "https://www.texastribune.org/maskable.webp",
            "https://www.texastribune.org/icon-512.png",
            "https://www.texastribune.org/icon-192.png",
        ])
        self.assertEqual(outlet_logos._manifest_icons("not json", "https://e.com/m.json"), [])

    def test_resolve_uses_the_manifest_when_the_page_names_no_icon(self):
        pages = {
            "https://www.texastribune.org/": SimpleNamespace(status_code=200, url="https://www.texastribune.org/",
                                                              text='<link rel="manifest" href="/m.json">'),
            "https://www.texastribune.org/m.json": SimpleNamespace(
                status_code=200, text='{"icons": [{"src": "/big.png", "sizes": "512x512", "type": "image/png"}]}'),
        }

        def get(url, **kwargs):
            if url in pages:
                return pages[url]
            if url.endswith("/big.png"):
                return SimpleNamespace(status_code=200, headers={"Content-Type": "image/png"}, close=lambda: None)
            return SimpleNamespace(status_code=404, headers={}, close=lambda: None)

        self.assertEqual(outlet_logos.resolve_logo("https://www.texastribune.org/", session=SimpleNamespace(get=get)),
                         "https://www.texastribune.org/big.png")

    def test_resolve_takes_the_first_real_image(self):
        def get(url, **kwargs):
            if url == "https://example.com/":
                return SimpleNamespace(status_code=200, url=url, close=lambda: None, headers={},
                                       text='<link rel="apple-touch-icon" href="/gone.png">')
            kind = "text/html" if url.endswith("gone.png") else "image/png"
            return SimpleNamespace(status_code=200, headers={"Content-Type": kind}, close=lambda: None)
        session = SimpleNamespace(get=get)
        self.assertEqual(outlet_logos.resolve_logo("https://example.com/news/x?y=1", session=session),
                         "https://example.com/apple-touch-icon.png")

    def test_blocked_site_falls_back_to_the_favicon_service(self):
        def get(url, **kwargs):
            if "google.com/s2/favicons" in url:
                return SimpleNamespace(status_code=200, headers={"Content-Type": "image/png"}, close=lambda: None)
            return SimpleNamespace(status_code=403, url=url, text="Access denied", headers={}, close=lambda: None)
        self.assertEqual(
            outlet_logos.resolve_logo("https://www.washingtonpost.com/world/x/", session=SimpleNamespace(get=get)),
            "https://www.google.com/s2/favicons?domain=washingtonpost.com&sz=128")

    def test_site_root(self):
        self.assertEqual(outlet_logos.site_root("https://www.cbsnews.com/news/a?b=1"), "https://www.cbsnews.com/")
        self.assertIsNone(outlet_logos.site_root("mailto:x@y.z"))
        self.assertIsNone(outlet_logos.site_root(None))


def _outlet(name, logo=None, id=1):
    return SimpleNamespace(id=id, name=name, logo_url=logo, bias_score=3.0)


def _article(outlet, image=None, date=datetime(2026, 10, 22), roundup=False, title=""):
    return SimpleNamespace(outlet=outlet, image_url=image, date=date, is_roundup=roundup, title=title)


def _png(color, size=(64, 64), mark=None):
    """A PNG: `color` (RGBA) everywhere, with a `mark` (RGBA) square in the middle."""
    import io
    from PIL import Image
    image = Image.new("RGBA", size, color)
    if mark:
        for x in range(20, 44):
            for y in range(20, 44):
                image.putpixel((x, y), mark)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


class LogoPixelTests(unittest.TestCase):
    def test_blank_images_are_blank(self):
        self.assertEqual(outlet_logos.analyze_logo(_png((0, 0, 0, 0))), "blank")          # fully transparent
        self.assertEqual(outlet_logos.analyze_logo(_png((255, 255, 255, 255))), "blank")  # flat white
        self.assertEqual(outlet_logos.analyze_logo(_png((0, 0, 0, 0), size=(1, 1))), "blank")
        self.assertEqual(outlet_logos.analyze_logo(_png((9, 9, 9, 255), size=(1, 1))), "blank")  # a tracking pixel

    def test_pale_marks_on_transparent_are_light(self):
        self.assertEqual(outlet_logos.analyze_logo(_png((0, 0, 0, 0), mark=(255, 255, 255, 255))), "light")

    def test_everything_a_white_tile_shows_is_dark(self):
        self.assertEqual(outlet_logos.analyze_logo(_png((0, 0, 0, 0), mark=(20, 30, 90, 255))), "dark")
        self.assertEqual(outlet_logos.analyze_logo(_png((20, 30, 90, 255))), "dark")  # opaque square
        # A white logo on a white background with a dark mark is a normal logo.
        self.assertEqual(outlet_logos.analyze_logo(_png((255, 255, 255, 255), mark=(0, 0, 0, 255))), "dark")
        # Pale mark on an opaque dark background brings its own contrast.
        self.assertEqual(outlet_logos.analyze_logo(_png((10, 10, 40, 255), mark=(255, 255, 255, 255))), "dark")

    def test_unreadable_bytes_give_no_verdict(self):
        self.assertIsNone(outlet_logos.analyze_logo(b"not an image"))


class LogoResolveTests(unittest.TestCase):
    """A site's blank placeholder is skipped (thehill.com serves a 1px
    transparent /apple-touch-icon.png) and the tone comes with the URL."""

    @staticmethod
    def _image(body):
        return SimpleNamespace(status_code=200, headers={"Content-Type": "image/png"}, close=lambda: None,
                               iter_content=lambda size: iter([body]))

    def _session(self, images):
        def get(url, **kwargs):
            if url == "https://thehill.example/":
                return SimpleNamespace(status_code=403, url=url, text="", headers={}, close=lambda: None)
            if url in images:
                return self._image(images[url])
            return SimpleNamespace(status_code=404, headers={}, close=lambda: None)
        return SimpleNamespace(get=get)

    def test_blank_placeholder_is_skipped_for_the_next_candidate(self):
        session = self._session({
            "https://thehill.example/apple-touch-icon.png": _png((0, 0, 0, 0), size=(1, 1)),
            "https://thehill.example/favicon.ico": _png((0, 0, 0, 0), mark=(20, 30, 90, 255)),
        })
        self.assertEqual(outlet_logos.resolve_logo_with_tone("https://thehill.example/", session=session),
                         ("https://thehill.example/favicon.ico", "dark"))
        self.assertEqual(outlet_logos.resolve_logo("https://thehill.example/", session=session),
                         "https://thehill.example/favicon.ico")

    def test_only_blank_icons_means_no_logo(self):
        session = self._session({"https://thehill.example/apple-touch-icon.png": _png((0, 0, 0, 0))})
        self.assertEqual(outlet_logos.resolve_logo_with_tone("https://thehill.example/", session=session), (None, None))

    def test_a_pale_logo_comes_back_light(self):
        session = self._session({
            "https://thehill.example/apple-touch-icon.png": _png((0, 0, 0, 0), mark=(250, 250, 250, 255))})
        self.assertEqual(outlet_logos.resolve_logo_with_tone("https://thehill.example/", session=session),
                         ("https://thehill.example/apple-touch-icon.png", "light"))


class SerializerTests(unittest.TestCase):
    def test_outlet_has_logo_url(self):
        from aggregator.api import serializers as ser
        self.assertEqual(ser.outlet(_outlet("CBS News", "https://cbsnews.com/i.png"))["logo_url"], "https://cbsnews.com/i.png")
        self.assertIsNone(ser.outlet(_outlet("CBS News", "javascript:x"))["logo_url"])
        self.assertIsNone(ser.outlet(None, "CBS")["logo_url"])

    def test_story_logo_is_the_newest_outlet_with_one(self):
        from aggregator.api import serializers as ser
        story = SimpleNamespace(site_articles=[
            _article(_outlet("Old", "https://old.com/i.png"), date=datetime(2026, 10, 1)),
            _article(_outlet("No logo"), date=datetime(2026, 10, 22)),
            _article(_outlet("New", "https://new.com/i.png"), date=datetime(2026, 10, 20)),
            _article(None, date=datetime(2026, 10, 21)),
        ])
        self.assertEqual(ser._story_logo(story), "https://new.com/i.png")
        self.assertIsNone(ser._story_logo(SimpleNamespace(site_articles=[_article(_outlet("x"))])))

    def test_source_name_goes_with_the_logo(self):
        # The app names this outlet on a photo's fallback tile (2026-10-27).
        from aggregator.api import serializers as ser
        story = SimpleNamespace(site_articles=[
            _article(_outlet("No logo"), date=datetime(2026, 10, 22)),
            _article(_outlet("CBS News", "https://cbsnews.com/i.png"), date=datetime(2026, 10, 20)),
        ])
        self.assertEqual(ser._story_source_name(story), "CBS News")
        # No logo anywhere: the newest outlet, drawn as a masthead.
        story = SimpleNamespace(site_articles=[
            _article(_outlet("The Hill"), date=datetime(2026, 10, 1)),
            _article(_outlet("Washington Post"), date=datetime(2026, 10, 22)),
        ])
        self.assertEqual(ser._story_source_name(story), "Washington Post")
        self.assertIsNone(ser._story_source_name(SimpleNamespace(site_articles=[_article(None)])))


class CardImageTemplateTests(unittest.TestCase):
    def render(self, articles):
        env = Environment(loader=FileSystemLoader(TEMPLATES))
        env.globals.update(url_for=lambda *a, **k: "/", current_back=lambda: "", can=lambda r: False)
        from aggregator.story_image import image_focus, lead_image, object_position
        env.filters["object_position"] = object_position
        photo = lead_image(articles, "")
        story = SimpleNamespace(articles=articles, display_articles=articles,
                                lead_image_url=photo, lead_image_focus=image_focus(articles, photo))
        tpl = env.from_string("{% from 'story_card_macros.html' import card_image with context %}{{ card_image(story) }}")
        return tpl.render(story=story)

    def test_photo_from_another_article(self):
        html = self.render([_article(_outlet("CBS News", "https://cbs.com/l.png")),
                            _article(_outlet("AP"), image="https://ap.com/p.jpg"),
                            _article(_outlet("Roundup"), image="https://r.com/p.jpg", roundup=True)])
        self.assertIn('src="https://ap.com/p.jpg"', html)
        self.assertNotIn("r.com", html)
        self.assertNotIn("is-fallback", html)
        # The logo stays in the page, hidden, for when the photo fails to load.
        self.assertIn('class="story-logo" src="https://cbs.com/l.png"', html)

    def test_logo_then_name_then_icon(self):
        html = self.render([_article(_outlet("AP")), _article(_outlet("CBS News", "https://cbs.com/l.png"))])
        self.assertIn("is-fallback", html)
        self.assertIn('src="https://cbs.com/l.png"', html)
        self.assertIn(">CBS News<", html)
        self.assertNotIn("story-photo", html)

        html = self.render([_article(_outlet("AP"))])
        self.assertIn(">AP<", html)
        self.assertNotIn("story-logo", html)

        html = self.render([_article(None)])
        self.assertIn("story-image-placeholder", html)


if __name__ == "__main__":
    unittest.main()
