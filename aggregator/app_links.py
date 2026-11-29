"""Links between this site and its native apps (any app that reads the API):
the files that let a phone open this site's /story/<id> and /pair links in an
installed app, and the /pair page the pairing QR code on Settings › API points
at.

Which apps are set in the environment, and all of it is off until you do:

  ASSOCIATED_APPS          iOS apps, "<TEAM ID>.<bundle id>", comma-separated
                           (IOS_APP_IDS is still read, for installs that set it).
                           Serves /.well-known/apple-app-site-association. The
                           app also needs the Associated Domains entitlement
                           for this host.
  ASSOCIATED_ANDROID_APPS  Android apps, "<package>:<SHA-256 cert fingerprint>",
                           comma-separated. Serves /.well-known/assetlinks.json.
  APP_SCHEME               the URL scheme an app registers (e.g. "myapp"), so the
                           /pair page can offer an Open in the app button when
                           the phone doesn't hand the link to the app by itself.
"""
import os
import re
from urllib.parse import urlencode

from flask import abort, jsonify, make_response, render_template_string, request

LINK_PATHS = ["/story/*", "/pair"]
# Never a real app: a scheme from the environment must not become a link that
# runs script or opens a page.
_BLOCKED_SCHEMES = {"http", "https", "javascript", "data", "file", "blob", "about", "vbscript"}
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]{1,31}$")
# What create_pairing_code makes (aggregator/api/auth.py): the page shows
# nothing it didn't mint, so a hand-made link can't put text on it.
_CODE = re.compile(r"^[A-Z0-9]{6,16}$")


def _listed(*names):
    for name in names:
        values = [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]
        if values:
            return values
    return []


def app_ids():
    return _listed("ASSOCIATED_APPS", "IOS_APP_IDS")


def android_apps():
    """{package: [fingerprints]} from ASSOCIATED_ANDROID_APPS."""
    apps = {}
    for entry in _listed("ASSOCIATED_ANDROID_APPS"):
        package, _, fingerprint = entry.partition(":")
        if package and fingerprint:
            apps.setdefault(package.strip(), []).append(fingerprint.strip().upper())
    return apps


def app_scheme():
    """The configured URL scheme, or "" when unset or not usable."""
    scheme = os.environ.get("APP_SCHEME", "").strip().lower().removesuffix("://").removesuffix(":")
    return scheme if _SCHEME.match(scheme) and scheme not in _BLOCKED_SCHEMES else ""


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
  .button { display: inline-block; margin: 16px 0 4px; padding: 12px 20px; border-radius: 10px;
            background: #b3261e; color: #fff; text-decoration: none; font-weight: 600; }
  code { word-break: break-all; }
</style>
</head>
<body>
<main>
  <h1>Pair a device</h1>
  {%- if not code %}
  <p>This page opens from the QR code on the server's Settings › API page. That code has no pairing code in it, or it has expired. Make a new one there.</p>
  {%- else %}
  <p>Open your app to pair it with this server. The code works once and expires a few minutes after it was made.</p>
  {%- if open_url %}
  <a class="button" href="{{ open_url }}">Open in the app</a>
  <p class="muted">Nothing happens? Install the app first, then scan the QR code again, or enter the code below in its pairing screen.</p>
  {%- else %}
  <p class="muted">Scan the QR code from inside the app, or enter the code below in its pairing screen.</p>
  {%- endif %}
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
    an installed app: the code to type, and an Open button if APP_SCHEME is
    set. Public, because the phone has no session; it only repeats what the
    link carries, and the code is single-use and expires."""
    code = request.args.get("code", "").strip().upper()
    code = code if _CODE.match(code) else ""
    server = _web_address(request.args.get("server"))
    scheme = app_scheme()
    open_url = ""
    if code and scheme:
        # No ProxyFix here, so a TLS proxy shows up only in X-Forwarded-Proto.
        proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip() or request.scheme
        params = {"code": code, "site": f"{proto}://{request.host}"}
        if server:
            params["server"] = server
        open_url = f"{scheme}://pair?" + urlencode(params)
    response = make_response(render_template_string(_PAIR_PAGE, code=code, server=server, open_url=open_url))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def register(app):
    """Serve the association files at the paths phones check, and /pair."""
    for path in ("/.well-known/apple-app-site-association", "/apple-app-site-association"):
        app.add_url_rule(path, f"apple_app_site_association{path.count('/')}", association_file)
    app.add_url_rule("/.well-known/assetlinks.json", "assetlinks", assetlinks_file)
    app.add_url_rule("/pair", "app_pair_page", pair_page)
