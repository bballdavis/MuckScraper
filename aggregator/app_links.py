"""Links between this site and its native apps (any app that reads the API):
the files that let a phone open this site's /story/<id> and /pair links in an
installed app, and the /pair page the pairing QR code on Settings › API points
at.

Which apps are yours is set in Settings › API (Open links in apps), and can
also come from the environment; both are used, and all of it is off until one
is set:

  iOS apps       "<TEAM ID>.<bundle id>". Serves
                 /.well-known/apple-app-site-association. The app also needs
                 the Associated Domains entitlement for this host.
                 Environment: ASSOCIATED_APPS, comma-separated (IOS_APP_IDS is
                 still read, for installs that set it).
  Android apps   "<package>:<SHA-256 cert fingerprint>". Serves
                 /.well-known/assetlinks.json.
                 Environment: ASSOCIATED_ANDROID_APPS, comma-separated.

Apps open from the https link itself (universal links); there is no per-app
URL scheme to configure. A phone that doesn't hand the link to an app lands
on /pair, which shows the code to enter by hand.
"""
import os
import re

from flask import abort, jsonify, make_response, render_template_string, request

LINK_PATHS = ["/story/*", "/pair"]
# What create_pairing_code makes (aggregator/api/auth.py): the page shows
# nothing it didn't mint, so a hand-made link can't put text on it.
_CODE = re.compile(r"^[A-Z0-9]{6,16}$")


_IOS_ID = re.compile(r"^[A-Za-z0-9]{10}\.[A-Za-z0-9][A-Za-z0-9.-]*$")
_ANDROID = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+:([0-9A-Fa-f]{2}:){31}[0-9A-Fa-f]{2}$")


def _listed(*names):
    for name in names:
        values = [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]
        if values:
            return values
    return []


def _saved(key):
    """What Settings › API saved. Empty outside the web app, or if the
    database can't be read: the environment still applies then."""
    try:
        from aggregator.api import settings as api_settings
        return list(api_settings.load()[key])
    except Exception:
        try:
            from aggregator import db
            db.session.rollback()
        except Exception:
            pass
        return []


def _both(saved, from_env):
    return list(dict.fromkeys(saved + from_env))


def env_apps():
    return _listed("ASSOCIATED_APPS", "IOS_APP_IDS")


def env_android_apps():
    return _listed("ASSOCIATED_ANDROID_APPS")


def app_ids():
    return _both(_saved("associated_apps"), env_apps())


def parse_entries(text, pattern, what, example):
    """Entries typed into Settings › API, one per line (commas work too).
    Raises ValueError saying which one is wrong."""
    entries = [e.strip() for e in re.split(r"[\n,]+", text or "") if e.strip()]
    for entry in entries:
        if not pattern.match(entry):
            raise ValueError(f"'{entry}' isn't a {what}. It looks like {example}.")
    return list(dict.fromkeys(entries))


def parse_ios_apps(text):
    return parse_entries(text, _IOS_ID, "iOS app", "ABCDE12345.com.example.app (team ID, a dot, then the bundle id)")


def parse_android_apps(text):
    return parse_entries(text, _ANDROID, "Android app",
                         "com.example.app:AA:BB:… (package, then the 32-byte SHA-256 certificate fingerprint)")


def android_apps():
    """{package: [fingerprints]} from Settings › API and ASSOCIATED_ANDROID_APPS."""
    apps = {}
    for entry in _both(_saved("associated_android_apps"), env_android_apps()):
        package, _, fingerprint = entry.partition(":")
        if package and fingerprint:
            apps.setdefault(package.strip(), []).append(fingerprint.strip().upper())
    return apps


def association_file():
    ids = app_ids()
    if not ids:
        abort(404)
    response = jsonify({
        "applinks": {
            "details": [{"appIDs": ids, "components": [{"/": path} for path in LINK_PATHS]}],
        },
    })
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


def assetlinks_file():
    apps = android_apps()
    if not apps:
        abort(404)
    response = jsonify([
        {"relation": ["delegate_permission/common.handle_all_urls"],
         "target": {"namespace": "android_app", "package_name": package, "sha256_cert_fingerprints": prints}}
        for package, prints in apps.items()
    ])
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


_PAIR_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<meta name="referrer" content="no-referrer">
<title>Pair a device</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 16px/1.5 system-ui, sans-serif; margin: 0; padding: 32px 20px; display: flex; justify-content: center; }
  main { max-width: 420px; width: 100%; }
  h1 { font-size: 22px; margin: 0 0 8px; }
  .code { font: 700 28px/1.2 ui-monospace, monospace; letter-spacing: .08em; margin: 16px 0 4px; }
  .muted { color: GrayText; font-size: 14px; }
  code { word-break: break-all; }
</style>
</head>
<body>
<main>
  <h1>Pair a device</h1>
  {%- if not code %}
  <p>This page opens from the QR code on the server's Settings › API page. That code has no pairing code in it, or it has expired. Make a new one there.</p>
  {%- else %}
  <p>Enter this code in your app to pair it with this server. It works once and expires a few minutes after it was made.</p>
  <p class="muted">Open the app and scan the QR code there, or enter the code below in its pairing screen. An app set up for this site's links opens by itself when you scan with the camera.</p>
  <div class="code">{{ code }}</div>
  {%- if server %}<p class="muted">Server: <code>{{ server }}</code></p>{%- endif %}
  {%- endif %}
</main>
</body>
</html>
"""


def _web_address(value):
    value = (value or "").strip()
    return value if value.startswith(("https://", "http://")) and " " not in value else ""


def pair_page():
    """What a phone's camera lands on when the QR code's link isn't handed to
    an installed app: the code to type. Public, because the phone has no
    session; it only repeats what the link carries, and the code is
    single-use and expires."""
    code = request.args.get("code", "").strip().upper()
    code = code if _CODE.match(code) else ""
    server = _web_address(request.args.get("server"))
    response = make_response(render_template_string(_PAIR_PAGE, code=code, server=server))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def register(app):
    """Serve the association files at the paths phones check, and /pair."""
    for path in ("/.well-known/apple-app-site-association", "/apple-app-site-association"):
        app.add_url_rule(path, f"apple_app_site_association{path.count('/')}", association_file)
    app.add_url_rule("/.well-known/assetlinks.json", "assetlinks", assetlinks_file)
    app.add_url_rule("/pair", "app_pair_page", pair_page)
