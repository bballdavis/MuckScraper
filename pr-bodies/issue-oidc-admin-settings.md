# Title
[feat] Configure OIDC sign-in from Settings instead of environment variables

## Body
Today OIDC is configured only through `OIDC_*` environment variables, read once at startup (`aggregator/oidc.py`, `init_app`). Changing the issuer, client secret, groups or role mapping means editing `.env` and recreating the containers, and the client secret sits in the environment. Everything else we added recently (LLM providers, source keys) already has a Settings page with encrypted storage (`config_store`, #38).

Proposal: a Settings › Sign-in page for the same options, stored in `app_settings`, with the client secret encrypted like the other keys, and the environment variables kept as the fallback so existing installs do not change.

What would need to change in `oidc.py`, which is why I would like your view before writing it:
- The config is resolved once at startup and Authlib is registered once, so editing settings would need either a reload of the registration or a restart prompt.
- The Secure cookie flags are set when OIDC starts up, and `expire_oidc_session` closes over the startup config.
- Routes are only registered when OIDC is enabled at startup (the route tests rely on that).
- Guards worth having: refuse to enable without HTTPS, refuse "provider only" unless the saving admin signed in through OIDC, and a CLI recovery command (`disable-oidc`) so a bad setting cannot lock everyone out.

A fork of this has run for a month, so I know the shape works, but it replaces the startup-only design, so I would like to know whether you want that before sending a PR. Happy to do a smaller first step (read settings from the DB at startup only, with a restart note) if you prefer.
