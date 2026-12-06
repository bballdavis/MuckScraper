"""The faster paths added for worker CPU (docs/PERFORMANCE.md) give the same
answers as the plain loops they replaced: the recent-story pool, Breaking's
clustering and story check, the copy detector's hashed shingles, the feed body
hash, the sanitiser and the in-memory scrape retry cache."""
import random
import re
import string
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from news_fetcher import breaking_feed, copy_detector, recent_pool, scraper, story_grouper

RNG_SEED = 1234


def _vocab(n=400, seed=RNG_SEED):
    rng = random.Random(seed)
    return [''.join(rng.choices(string.ascii_lowercase, k=rng.randint(4, 8))) for _ in range(n)]


def _title(rng, vocab, low=7, high=12):
    # A small vocabulary, so titles share words the way news titles do.
    return ' '.join(rng.choices(vocab, k=rng.randint(low, high))).title()


# -- recent-story pool: title scan -------------------------------------------

def _reference_title_scan(article_title, stories):
    """The loop find_matching_story_with_metadata runs over a list of stories:
    every near-duplicate (the caller picks among them by story_priority) and
    the overlap candidates."""
    near_duplicates, overlap = [], []
    for story in stories:
        titles = [story.title] + ([story.headline] if story.headline else [])
        max_shared, near = 0, False
        for title in titles:
            shared = story_grouper.shared_title_tokens(article_title, title)
            max_shared = max(max_shared, len(shared))
            if story_grouper.titles_are_near_duplicates(article_title, title):
                near = True
                break
        if near:
            near_duplicates.append(story)
        elif max_shared >= 3:
            overlap.append((max_shared, story))
    return near_duplicates, overlap


def _pool_of(stories):
    pool = recent_pool.RecentStories(None, None, [(s.id, s.title, s.headline) for s in stories])
    pool._objects = {s.id: s for s in stories}
    return pool


def test_title_index_finds_what_the_scan_finds():
    rng, vocab = random.Random(RNG_SEED), _vocab(60)
    stories = [SimpleNamespace(id=i + 1, title=_title(rng, vocab),
                               headline=_title(rng, vocab) if rng.random() < 0.5 else None)
               for i in range(400)]
    pool = _pool_of(stories)
    hits = 0
    for _ in range(300):
        article = _title(rng, vocab)
        if rng.random() < 0.3:  # a rewording of a story, so near duplicates occur
            base = rng.choice(stories).title.split()
            article = ' '.join(base[:-1] + [rng.choice(vocab)])
        expected = _reference_title_scan(article, stories)
        got = pool.title_matches(article, story_grouper.titles_are_near_duplicates)
        assert [x.id for x in got[0]] == [x.id for x in expected[0]]
        assert [(n, s.id) for n, s in got[1]] == [(n, s.id) for n, s in expected[1]]
        hits += bool(expected[0]) or bool(expected[1])
    assert hits > 20  # the comparison was not vacuous


def test_pool_append_makes_a_new_story_matchable():
    pool = _pool_of([SimpleNamespace(id=1, title="Quiet Day At The Zoo Today", headline=None)])
    new = SimpleNamespace(id=2, title="Senate Passes Sweeping Infrastructure Spending Bill Friday", headline=None)
    assert new not in pool
    pool.append(new)
    assert new in pool
    found, _ = pool.title_matches("Senate Passes Infrastructure Spending Bill Friday Night",
                                  story_grouper.titles_are_near_duplicates)
    assert found == [new]


# -- recent-story pool: embeddings -------------------------------------------

def _unit_rows(n, seed=1):
    rows = np.random.default_rng(seed).normal(size=(n, recent_pool.DIM)).astype("float32")
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


def test_embedding_store_best_is_the_highest_cosine():
    store = recent_pool._EmbeddingStore()
    rows = _unit_rows(200)
    for i, row in enumerate(rows):
        store.add(i + 1, 1000 + i // 3, row * 2.5)  # length must not matter
    query = rows[17] + np.random.default_rng(2).normal(scale=0.02, size=recent_pool.DIM).astype("float32")
    story_id, similarity = store.best(query)
    cos = rows @ (query / np.linalg.norm(query))
    assert story_id == 1000 + int(np.argmax(cos)) // 3
    assert similarity == pytest.approx(float(cos.max()), abs=1e-5)
    # the article's own row can be left out, as grouping review needs
    _, with_self = store.best(rows[17])
    _, without_self = store.best(rows[17], exclude_article_id=18)
    assert with_self == pytest.approx(1.0, abs=1e-5) and without_self < 0.5


def test_embedding_store_drops_unsaved_rows_and_survives_growth():
    store = recent_pool._EmbeddingStore()
    for i, row in enumerate(_unit_rows(3000)):
        store.add(i + 1 if i % 2 else None, 5, row)
    assert store.n == 3000
    store.drop_unsaved()
    assert store.n == 1500
    assert set(store.article_ids[:store.n]) == set(range(2, 3001, 2))


# -- Breaking -----------------------------------------------------------------

def _reference_cluster(entries):
    """breaking_feed.cluster as it was: every entry against every event."""
    events = []
    for entry in sorted(entries, key=lambda e: (e.published_at, e.id or 0)):
        tokens = breaking_feed._tokens(entry.title)
        for event in events:
            first = event[0][0]
            if entry.published_at - first.published_at > breaking_feed.CLUSTER_SPAN:
                continue
            if any(breaking_feed.same_event(tokens, other) for _, other in event):
                event.append((entry, tokens))
                break
        else:
            events.append([(entry, tokens)])
    return [[e.id for e, _ in event] for event in events]


def test_cluster_matches_the_quadratic_version():
    rng, vocab = random.Random(RNG_SEED), _vocab(80)
    now = datetime(2026, 11, 30, 12, 0)
    entries = []
    for i in range(700):
        entries.append(SimpleNamespace(id=i + 1, title=_title(rng, vocab, 6, 10),
                                       published_at=now - timedelta(minutes=rng.randint(0, 900))))
    # outlets rewording one event
    for e in range(60):
        base = _title(rng, vocab, 8, 10).split()
        when = now - timedelta(minutes=rng.randint(0, 800))
        for o in range(rng.randint(2, 5)):
            words = base[:]
            rng.shuffle(words)
            entries.append(SimpleNamespace(id=len(entries) + 1, title=' '.join(words[:-1] + [rng.choice(vocab)]),
                                           published_at=when + timedelta(minutes=rng.randint(0, 120))))
    expected = _reference_cluster(entries)
    got = [[e.id for e in event] for event in breaking_feed.cluster(entries)]
    assert got == expected
    assert any(len(event) > 1 for event in got)


def test_story_check_matches_the_scan():
    rng, vocab = random.Random(RNG_SEED + 1), _vocab(80)
    now = datetime(2026, 11, 30, 12, 0)
    stories = [(_title(rng, vocab), _title(rng, vocab) if rng.random() < 0.5 else None,
                now - timedelta(minutes=rng.randint(0, 2000))) for _ in range(500)]
    index = breaking_feed._StoryTokens(stories)
    for _ in range(300):
        title = _title(rng, vocab, 6, 10)
        if rng.random() < 0.4:
            title = ' '.join(rng.choice(stories)[0].split()[:-1] + [rng.choice(vocab)])
        published = now - timedelta(minutes=rng.randint(0, 2000))
        tokens = breaking_feed._tokens(title)
        expected = any(
            same_story
            for story_title, headline, created_at in stories
            if not (created_at and created_at >= published)
            for same_story in [breaking_feed.same_event(tokens, breaking_feed._tokens(t))
                               for t in (headline, story_title) if t]
        )
        assert index.covers(tokens, published) == expected


# -- copy detector --------------------------------------------------------------

def test_hashed_shingles_give_the_same_containment():
    rng, vocab = random.Random(RNG_SEED), _vocab(300)
    a = ' '.join(rng.choices(vocab, k=300))
    b = ' '.join(a.split()[:200] + rng.choices(vocab, k=100))
    plain = copy_detector.containment(copy_detector.shingles(a), copy_detector.shingles(b))
    hashed = copy_detector.containment(copy_detector.shingle_hashes(a), copy_detector.shingle_hashes(b))
    assert hashed == pytest.approx(plain)
    assert 0.4 < plain < 1.0


# -- feeds ----------------------------------------------------------------------

class _Response:
    def __init__(self, body, status=200):
        self.content, self.status_code, self.url = body, status, "https://feed.example/rss"
        self.headers = {}


RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>'
       b'<item><title>One</title><link>https://x.example/1</link></item></channel></rss>')


def test_same_feed_body_is_not_parsed_again():
    from news_fetcher import rss_fetcher
    with mock.patch.object(rss_fetcher.requests, "get", return_value=_Response(RSS)):
        first = rss_fetcher.parse_feed("https://feed.example/rss")
        assert first.status == 200 and first.entries and first["body_hash"]
        with mock.patch.object(rss_fetcher.feedparser, "parse", side_effect=AssertionError("parsed again")):
            again = rss_fetcher.parse_feed("https://feed.example/rss", body_hash=first["body_hash"])
        assert again.status == 304 and again["body_hash"] == first["body_hash"]
        changed = rss_fetcher.parse_feed("https://feed.example/rss", body_hash="not-the-hash")
        assert changed.entries


# -- sanitiser ------------------------------------------------------------------

def test_stripped_block_tags_leave_a_newline_between_words():
    from aggregator.html_safety import sanitize_html
    out = sanitize_html("<div>One</div><div>Two</div><section>Three</section>")
    assert re.sub(r"<[^>]+>", "", out).split() == ["One", "Two", "Three"]
    assert "<div" not in out and "<section" not in out


def test_inline_cleaner_keeps_a_little_markup():
    from aggregator.html_safety import clean_inline
    assert clean_inline("5 < 6 & <b>bold</b> <script>x</script>") == "5 &lt; 6 &amp; <b>bold</b> x"
    assert "javascript:" not in clean_inline('<a href="javascript:alert(1)">x</a>')


# -- scrape retry cache -----------------------------------------------------------

def test_retry_cache_is_written_in_batches(monkeypatch, app_context):
    writes = []
    monkeypatch.setattr(scraper, "_write_retry_cache_setting", lambda cache: writes.append(cache) or True)
    monkeypatch.setattr(scraper, "_read_retry_cache_setting", lambda: {"domains": {}, "urls": {}})
    scraper._retry_state.update(cache=None, loaded_at=0.0, saved_at=time.monotonic(), dirty=False)
    result = scraper.ScrapeResult(content=None, status=scraper.SCRAPE_STATUS_FAILED, method="bs4",
                                  failure_reason="http_500", http_status=500)
    for n in range(20):
        scraper.update_retry_cache(f"https://example.com/story/{n}", result)
    assert writes == []  # nothing yet: the flush interval has not passed
    scope, entry = scraper.get_retry_deferral("https://example.com/story/3")
    assert scope == "url" and entry["failure_count"] == 1
    scraper.flush_retry_cache()
    assert len(writes) == 1 and len(writes[0]["urls"]) == 20
    scraper.flush_retry_cache()
    assert len(writes) == 1  # unchanged since
    scraper._retry_state.update(cache=None, dirty=False)


@pytest.fixture
def app_context():
    from flask import Flask
    app = Flask(__name__)
    with app.app_context():
        yield
