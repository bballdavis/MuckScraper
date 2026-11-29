# Title
Send a 401 to the sidebar status poll after the session times out

## Body
The sidebar polls `/ollama-status` every 30 seconds. When an OIDC session passes `OIDC_SESSION_LIFETIME_SECONDS` (or the account is otherwise signed out) while the page is open, the route redirects to the login page, `fetch()` follows the redirect and gets a 200 login page, and `r.json()` fails. The sidebar then shows the LLM as offline until the page is reloaded, which looks like an LLM problem rather than a timeout.

This adds `public_or_login_fragment` next to `public_or_login`. It does the same check but answers 401 instead of redirecting. `/ollama-status` uses it, and the sidebar script reloads the page on a 401 (or a followed redirect), so the browser gets the normal login redirect.

`tests/test_routes_require_login.py` counted only login redirects as "not answered" when signed out. It now also accepts 401, which answers nothing either. New `tests/test_ollama_status_session.py` covers the 401 and the `PUBLIC_READ_ACCESS` case. The full suite passes locally.

Background routes that are not under `PUBLIC_READ_ACCESS` (the admin task-status polls) have the same shape; I left them alone to keep this small.

CHANGELOG has an entry under Fixed.
