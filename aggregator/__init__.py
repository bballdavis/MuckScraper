from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_login import LoginManager
from flask_wtf import CSRFProtect
from cryptography.fernet import Fernet
import os
import logging

logger = logging.getLogger(__name__)

db = SQLAlchemy()
migrate = Migrate()
login = LoginManager()
login.login_view = "auth.login"
csrf = CSRFProtect()

# SECRET_KEY values shipped in .env.sample, current and earlier.
PLACEHOLDER_SECRET_KEYS = {
    "replace_with_a_generated_secret_key",
    "generate_with_python3_-c_import_secrets_print_secrets.token_hex_32",
}
# CONFIG_ENCRYPTION_KEY value shipped in .env.sample.
PLACEHOLDER_CONFIG_ENCRYPTION_KEYS = {
    "replace_with_a_generated_encryption_key",
}


def create_app(engine_options=None):
    """`engine_options` sizes the connection pool, for the scheduler's
    worker threads."""
    app = Flask(__name__)

    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("DATABASE_URL", "")
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    if engine_options:
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options

    secret_key = os.environ.get("SECRET_KEY")
    if not secret_key:
        raise RuntimeError(
            "SECRET_KEY environment variable must be set (see .env.sample)"
        )
    # The .env.sample placeholders are public, so a session signed with one
    # can be forged by anyone. install.sh replaces them; a hand-made .env may not.
    if secret_key in PLACEHOLDER_SECRET_KEYS:
        raise RuntimeError(
            "SECRET_KEY is still the .env.sample placeholder. Generate one with "
            "python3 -c \"import secrets; print(secrets.token_hex(32))\" "
            "and put it in .env"
        )
    app.config["SECRET_KEY"] = secret_key

    # Saved API keys are encrypted with CONFIG_ENCRYPTION_KEY and nothing else,
    # so a placeholder or malformed key is refused here, not at the first save.
    config_key = os.environ.get("CONFIG_ENCRYPTION_KEY", "").strip()
    if config_key in PLACEHOLDER_CONFIG_ENCRYPTION_KEYS:
        raise RuntimeError(
            "CONFIG_ENCRYPTION_KEY is still the .env.sample placeholder. Generate one with "
            "python3 -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\" "
            "and put it in .env"
        )
    if config_key:
        try:
            Fernet(config_key.encode())
        except ValueError:
            raise RuntimeError("CONFIG_ENCRYPTION_KEY is not a valid Fernet key (see .env.sample)")

    from aggregator.display_time import configured_timezone_name
    app.config["DISPLAY_TIMEZONE"] = configured_timezone_name()

    # Off by default: every page needs an account. On: signed-out visitors can
    # read Headlines, story pages and article summaries (aggregator/permissions.py).
    from aggregator.permissions import public_read_access_from_env
    app.config["PUBLIC_READ_ACCESS"] = public_read_access_from_env()

    db.init_app(app)
    migrate.init_app(app, db)
    login.init_app(app)
    csrf.init_app(app)

    # Optional OIDC sign-in, configured in Settings › Sign-in.
    from aggregator.oidc import init_app as init_oidc
    init_oidc(app)

    @login.user_loader
    def load_user(id):
        from aggregator.models import User
        user = User.query.get(int(id))
        # A disabled account loses any session it already had.
        return user if user and user.is_active else None

    def _sidebar_topics():
        # The sidebar's topic list, for pages in the app frame (_app_page.html)
        # that don't pass `topics` themselves.
        from aggregator.models import Topic
        return Topic.query.filter_by(is_active=True).order_by(Topic.sort_order).all()

    def _sidebar_pinned():
        # The reader's pinned sources, for the sidebar's Sources group
        # (aggregator/pinned_sources.py). Signed-out visitors have none.
        from flask_login import current_user
        if not current_user.is_authenticated:
            return []
        from aggregator import pinned_sources
        return pinned_sources.outlets(current_user.id)

    @app.context_processor
    def inject_permissions():
        from aggregator.models import ROLE_LABELS
        from aggregator.permissions import can, public_read_enabled
        from aggregator import navigation
        from aggregator.article_copies import copy_label
        from aggregator.breaking import chip_details
        return {"can": can, "copy_label": copy_label, "breaking_details": chip_details, "public_read": public_read_enabled(), "role_labels": ROLE_LABELS,
                "current_back": navigation.current_back, "incoming_back": navigation.incoming_back,
                "feed_back_url": navigation.feed_back_url,
                "article_back_anchor": navigation.article_back_anchor, "menu_back": navigation.menu_back,
                "sidebar_topics": _sidebar_topics, "sidebar_pinned": _sidebar_pinned}

    @app.url_defaults
    def static_version(endpoint, values):
        # Stamp static URLs with the file's mtime so browsers fetch new CSS
        # and JS after a deploy instead of reusing a cached copy.
        if endpoint == "static" and "filename" in values and "v" not in values:
            try:
                values["v"] = int(os.path.getmtime(os.path.join(app.static_folder, values["filename"])))
            except OSError:
                pass

    @app.errorhandler(403)
    def forbidden(_error):
        from flask import render_template
        return render_template("forbidden.html"), 403

    from aggregator.filters import register_filters
    register_filters(app)

    from aggregator.blueprints.public import public
    from aggregator.blueprints.admin import admin
    from aggregator.blueprints.auth import auth
    app.register_blueprint(public)
    from aggregator.blueprints.reading import reading
    app.register_blueprint(reading)
    from aggregator.blueprints.reader_sources import reader_sources
    app.register_blueprint(reader_sources)
    from aggregator import app_links
    app_links.register(app)
    app.register_blueprint(admin,  url_prefix='/admin')
    app.register_blueprint(auth,   url_prefix='/auth')

    # Old nested back-link addresses (before 2026-11-23) redirect once to
    # their one-level form, so crawlers stop walking the queue they built.
    from flask import redirect as _redirect
    from aggregator.navigation import nested_back_redirect

    @app.before_request
    def _flatten_nested_back():
        target = nested_back_redirect()
        if target:
            return _redirect(target, code=301)

    # Provider keys and models saved in Settings › LLM providers override
    # the environment in this process (app, scheduler and scripts alike).
    from aggregator import config_store
    config_store.install()

    return app


def create_db(app):
    with app.app_context():
        db.session.execute(db.text("CREATE EXTENSION IF NOT EXISTS vector"))
        db.session.commit()
        db.create_all()
