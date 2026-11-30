"""The Breaking poller: reads the general RSS feeds every
BREAKING_POLL_MINUTES (scheduler.py) and stores their headlines as
FeedEntries (aggregator/breaking.py). Headlines only: no scraping, no Google
News link lookups, no model call. Conditional GETs keep it cheap.

Then it decides which recent entries are breaking. An event counts when
MIN_OUTLETS or more different outlets carry it within CLUSTER_SPAN (matched
on shared title words, like the story grouper's quick check), or when a
feed marks it ("BREAKING:", "LIVE:", "Developing", "Live updates"), and it
doesn't match a story we already had before it was published. Each event
shows once, as the entry that reported it first.

Headlines the pipeline would refuse (ingestion blocks, betting and gambling,
promos, opinion, roundups; see is_junk()) are neither stored nor counted.
"""
import logging
import os
import re
from datetime import datetime, timedelta
from urllib.parse import urlparse

from sqlalchemy.orm import defer

from aggregator import breaking, feed_health
from aggregator.models import FeedEntry, RssFeed, Story, db

logger = logging.getLogger(__name__)

POLL_MINUTES = max(1, int(os.environ.get("BREAKING_POLL_MINUTES", "5") or 5))
MIN_OUTLETS = 3
CLUSTER_SPAN = timedelta(minutes=90)
# Stories this old or newer, made before an event began, mean it isn't new.
STORY_LOOKBACK = timedelta(hours=24)
MAX_ENTRIES_PER_FEED = 30

_MARKER = re.compile(r"^\s*(breaking(\s+news)?|live|developing|just in)\b\s*[:|\-–—]|\blive updates\b", re.I)

# feed URL -> (etag, modified, body hash), for conditional GETs and for feeds
# that ignore them but send the same bytes. Per process.
_validators = {}
# One session for the poller: ~100 feeds every few minutes, several on the
# same hosts, so connections (and their TLS handshakes) are reused.
_session = None


def _http():
    global _session
    if _session is None:
        import requests
        _session = requests.Session()
    return _session


# low_value_article_reason() results Breaking keeps: live blogs and video
# pages of a news event are what it is looking for, even though the pipeline
# skips them as articles. LOW_VALUE_URL_PREFIXES (shopping, stock tips) are
# still dropped; they share the "low_value_url" reason.
_KEPT_REASONS = {"low_value_title", "low_value_url", "video_asset"}


def is_junk(title, url, blocks):
    """Whether Breaking should ignore a headline: it matches an active
    ingestion block (Settings › Blocklist) or is content the pipeline refuses
    as news. `blocks` is an IngestionBlocks; hits aren't counted here, since
    ingestion counts them when it reads the same feed."""
    from aggregator.article_signals import LOW_VALUE_URL_PREFIXES, low_value_article_reason
    if blocks.blocks_url(url, count=False) or blocks.blocks_title(title, count=False):
        return True
    reason = low_value_article_reason(title, url)
    if reason == "low_value_url":
        parsed = urlparse(url or "")
        host_path = parsed.netloc.lower().removeprefix("www.") + parsed.path.lower()
        return any(host_path.startswith(prefix) for prefix in LOW_VALUE_URL_PREFIXES)
    return bool(reason) and reason not in _KEPT_REASONS


def is_marked(title):
    return bool(_MARKER.search(title or ""))


def _tokens(title):
    from news_fetcher.story_grouper import normalize_title_tokens
    return normalize_title_tokens(_MARKER.sub("", title or ""))


def same_event(tokens_a, tokens_b):
    """Looser than titles_are_near_duplicates: outlets word a breaking event
    differently, but share its names and nouns."""
    shared = tokens_a & tokens_b
    if len(shared) < 3:
        return False
    return len(shared) / max(1, min(len(tokens_a), len(tokens_b))) >= 0.4


def cluster(entries):
    """Group entries (oldest first) into events. Returns a list of lists of
    entries; each list's first entry reported it first.

    The result is what comparing every entry with every earlier event gives
    (the first event, in order, with a member that is the same_event()), found
    faster in two ways. Entries are visited oldest first, so events begin in
    time order and the ones still open to an entry (their first entry less
    than CLUSTER_SPAN older) are a suffix of the list: `start` moves past the
    closed ones. And a token index over the members finds those that share
    three or more words with the entry, instead of testing all of them (the
    plain loop was every entry against every event in the window, quadratic,
    every poll)."""
    events = []        # [[(entry, tokens)]]
    members = []       # member id -> (event index, token count)
    index = {}         # token -> [member id]
    start = 0
    for entry in sorted(entries, key=lambda e: (e.published_at, e.id or 0)):
        tokens = _tokens(entry.title)
        while start < len(events) and entry.published_at - events[start][0][0].published_at > CLUSTER_SPAN:
            start += 1
        shared = {}
        for token in tokens:
            for member in index.get(token, ()):
                shared[member] = shared.get(member, 0) + 1
        found = None
        for member, count in shared.items():
            event_no, size = members[member]
            if event_no < start or count < 3:
                continue
            if count / max(1, min(len(tokens), size)) >= 0.4 and (found is None or event_no < found):
                found = event_no
        if found is None:
            found = len(events)
            events.append([])
        events[found].append((entry, tokens))
        member = len(members)
        members.append((found, len(tokens)))
        for token in tokens:
            index.setdefault(token, []).append(member)
    return [[e for e, _ in event] for event in events]


def _outlet_key(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


class _StoryTokens:
    """The recent stories' headlines and titles, tokenised once per poll and
    indexed by word, so an event is compared only with the stories that share
    three or more words with it (it was every story, for every event)."""

    def __init__(self, stories):
        self.sets = []      # [(created_at, tokens)] per headline / title
        self.index = {}     # token -> [position in sets]
        for title, headline, created_at in stories:
            for text in (headline, title):
                if not text:
                    continue
                tokens = _tokens(text)
                for token in tokens:
                    self.index.setdefault(token, []).append(len(self.sets))
                self.sets.append((created_at, tokens))

    def covers(self, tokens, published_at):
        """Whether a story made before `published_at` covers the event."""
        shared = {}
        for token in tokens:
            for pos in self.index.get(token, ()):
                shared[pos] = shared.get(pos, 0) + 1
        for pos, count in shared.items():
            if count < 3:
                continue
            created_at, story_tokens = self.sets[pos]
            if created_at and created_at >= published_at:
                continue
            if count / max(1, min(len(tokens), len(story_tokens))) >= 0.4:
                return True
        return False


def _already_a_story(tokens, published_at, stories):
    """Whether a story made before this event began already covers it.
    `stories` is a _StoryTokens."""
    return stories.covers(tokens, published_at)


# entry id -> whether is_junk() said so, under the blocks it was asked with.
# An entry's title and URL never change, so it is asked again only when a
# Blocklist rule has (the answer was recomputed for every entry every poll).
_junk_verdicts = {"signature": None, "by_id": {}}


def _junk_cached(entry, blocks):
    signature = (tuple(blocks.sources), tuple(blocks.title_keywords))
    if _junk_verdicts["signature"] != signature:
        _junk_verdicts["signature"] = signature
        _junk_verdicts["by_id"] = {}
    verdicts = _junk_verdicts["by_id"]
    if entry.id not in verdicts:
        verdicts[entry.id] = is_junk(entry.title, entry.url, blocks)
    return verdicts[entry.id]


def mark_breaking(now=None):
    """Recompute outlet_count, cluster_id and is_breaking for recent entries.
    Commits."""
    now = now or datetime.utcnow()
    since = now - breaking.WINDOW - CLUSTER_SPAN
    from aggregator.blocklist import IngestionBlocks
    blocks = IngestionBlocks()
    entries = []
    # The text and image columns aren't used here; leave them in the database.
    rows = (FeedEntry.query.options(defer(FeedEntry.content), defer(FeedEntry.image_url), defer(FeedEntry.link))
            .filter(FeedEntry.published_at >= since).all())
    # Entries that left the window no longer need their verdict kept.
    live = {e.id for e in rows}
    for stale in [i for i in _junk_verdicts["by_id"] if i not in live]:
        del _junk_verdicts["by_id"][stale]
    for e in rows:
        # Stored before a block was added, or before the filter existed.
        if _junk_cached(e, blocks):
            e.is_breaking = False
            e.cluster_id = None
            continue
        entries.append(e)
    stories = None  # tokenised on the first event that needs it
    flagged = 0
    for event in cluster(entries):
        first = event[0]
        outlets = {_outlet_key(e.source_name) for e in event}
        is_event = len(outlets) >= MIN_OUTLETS or any(is_marked(e.title) for e in event)
        if is_event and first.published_at >= now - breaking.WINDOW and stories is None:
            stories = _StoryTokens(
                Story.query.with_entities(Story.title, Story.headline, Story.created_at)
                .filter(Story.created_at >= since - STORY_LOOKBACK).all())
        is_breaking = (is_event and first.published_at >= now - breaking.WINDOW
                       and not _already_a_story(_tokens(first.title), first.published_at, stories))
        for e in event:
            e.cluster_id = first.id
            e.outlet_count = len(outlets)
            e.is_breaking = is_breaking and e is first
        flagged += int(is_breaking)
    db.session.commit()
    return flagged


def poll_feeds(now=None):
    """Read every enabled general feed, store new headlines, link the ones the
    pipeline has scraped since, flag breaking events and prune old entries.
    Returns a small metrics dict."""
    from news_fetcher.rss_fetcher import read_feed_headlines_ex
    now = now or datetime.utcnow()
    from aggregator.blocklist import IngestionBlocks
    blocks = IngestionBlocks()
    feeds = {}
    for row in RssFeed.query.filter_by(bucket="general", enabled=True).all():
        feeds.setdefault(row.url, row.fallback_url)
    metrics = {"feeds": len(feeds), "unchanged": 0, "failed": 0, "new": 0}
    for url, fallback in feeds.items():
        etag, modified, body_hash = _validators.get(url, (None, None, None))
        try:
            articles, read_url, etag, modified, body_hash = read_feed_headlines_ex(
                url, max_entries=MAX_ENTRIES_PER_FEED, fallback_url=fallback, etag=etag, modified=modified,
                session=_http(), body_hash=body_hash)
        except Exception as e:
            db.session.rollback()
            metrics["failed"] += 1
            logger.warning("[Breaking] %s failed: %s", url[:60], e)
            feed_health.record_feed_read(url, feed_health.STATUS_ERROR, error=str(e))
            continue
        if read_url == url:
            _validators[url] = (etag, modified, body_hash)
        if articles is None:
            metrics["unchanged"] += 1
            feed_health.record_feed_read(url, feed_health.STATUS_OK)
            continue
        if read_url != url:
            status = feed_health.STATUS_FALLBACK
        else:
            status = feed_health.STATUS_OK if articles else feed_health.STATUS_EMPTY
        feed_health.record_feed_read(url, status, items=len(articles))
        articles = [a for a in articles if not is_junk(a.get("title"), a.get("url"), blocks)]
        metrics["new"] += breaking.store_headlines(articles, read_url, now)
    breaking.link_scraped(now)
    metrics["breaking"] = mark_breaking(now)
    breaking.prune(now)
    logger.info("[Breaking] Polled %(feeds)s feeds: %(new)s new headlines, %(unchanged)s unchanged, "
                "%(failed)s failed, %(breaking)s breaking", metrics)
    return metrics
