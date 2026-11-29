"""Tests for the app-link files and the /pair page (aggregator/app_links.py)."""
import os
import unittest
from unittest import mock

from flask import Flask

from aggregator import app_links

IOS = "/.well-known/apple-app-site-association"
ANDROID = "/.well-known/assetlinks.json"
ENV = ("ASSOCIATED_APPS", "IOS_APP_IDS", "ASSOCIATED_ANDROID_APPS", "APP_SCHEME")


def _client():
    app = Flask(__name__)
    app_links.register(app)
    return app.test_client()


def _env(**values):
    """A clean environment with only `values` set."""
    return mock.patch.dict(os.environ, {name: values.get(name, "") for name in ENV})


class AppLinksTests(unittest.TestCase):
    def test_off_without_apps(self):
        with _env():
            client = _client()
            self.assertEqual(client.get(IOS).status_code, 404)
            self.assertEqual(client.get(ANDROID).status_code, 404)

    def test_lists_ios_apps_with_story_and_pair_paths(self):
        with _env(ASSOCIATED_APPS="ABCDE12345.com.example.App, X.y"):
            client = _client()
            for path in (IOS, "/apple-app-site-association"):
                response = client.get(path)
                self.assertEqual(response.status_code, 200, path)
                self.assertEqual(response.mimetype, "application/json")
                details = response.get_json()["applinks"]["details"][0]
                self.assertEqual(details["appIDs"], ["ABCDE12345.com.example.App", "X.y"])
                self.assertEqual(details["components"], [{"/": "/story/*"}, {"/": "/pair"}])

    def test_the_old_ios_variable_still_works_and_the_new_one_wins(self):
        with _env(IOS_APP_IDS="OLD.com.example.App"):
            self.assertEqual(_client().get(IOS).get_json()["applinks"]["details"][0]["appIDs"], ["OLD.com.example.App"])
        with _env(IOS_APP_IDS="OLD.com.example.App", ASSOCIATED_APPS="NEW.com.example.App"):
            self.assertEqual(_client().get(IOS).get_json()["applinks"]["details"][0]["appIDs"], ["NEW.com.example.App"])

    def test_android_asset_links_group_fingerprints_by_package(self):
        with _env(ASSOCIATED_ANDROID_APPS="com.example.app:aa:bb:cc, com.example.app:dd:ee, com.other:11:22"):
            data = _client().get(ANDROID).get_json()
        self.assertEqual([t["target"]["package_name"] for t in data], ["com.example.app", "com.other"])
        self.assertEqual(data[0]["target"]["sha256_cert_fingerprints"], ["AA:BB:CC", "DD:EE"])
        self.assertEqual(data[0]["relation"], ["delegate_permission/common.handle_all_urls"])
        self.assertEqual(data[0]["target"]["namespace"], "android_app")


class PairPageTests(unittest.TestCase):
    def _get(self, query, **env):
        with _env(**env):
            return _client().get("/pair" + query, headers={"X-Forwarded-Proto": "https"})

    def test_shows_the_code_and_server_without_an_open_button_by_default(self):
        response = self._get("?code=ABCDE23456&server=https%3A%2F%2Fapi.example.com")
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("ABCDE23456", body)
        self.assertIn("https://api.example.com", body)
        self.assertNotIn("Open in the app", body)
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_open_button_uses_the_configured_scheme_and_this_site(self):
        body = self._get("?code=ABCDE23456&server=https%3A%2F%2Fapi.example.com", APP_SCHEME="myapp").get_data(as_text=True)
        self.assertIn('href="myapp://pair?code=ABCDE23456&amp;site=https%3A%2F%2Flocalhost&amp;server=https%3A%2F%2Fapi.example.com"', body)

    def test_unusable_schemes_are_ignored(self):
        for scheme in ("javascript", "https", "my app", "x", ""):
            body = self._get("?code=ABCDE23456", APP_SCHEME=scheme).get_data(as_text=True)
            self.assertNotIn("Open in the app", body, scheme)
        self.assertEqual(self._get("?code=ABCDE23456", APP_SCHEME="MyApp://").get_data(as_text=True).count("myapp://pair"), 1)

    def test_only_a_real_looking_code_and_web_server_are_shown(self):
        body = self._get("?code=%3Cscript%3E&server=javascript%3Aalert(1)").get_data(as_text=True)
        self.assertNotIn("<script>", body)
        self.assertNotIn("javascript:", body)
        self.assertIn("no pairing code", body)


if __name__ == "__main__":
    unittest.main()
