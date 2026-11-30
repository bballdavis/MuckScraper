# news_fetcher/rss_fetcher.py

import feedparser
import hashlib
import logging
import requests
from collections import Counter
from datetime import datetime
from datetime import timedelta
from aggregator.article_signals import bias_bucket_for_score
from news_fetcher import google_news, wire_carriers
from news_fetcher.bylines import feed_entry_author
from news_fetcher.fetch_and_store_articles import merge_count_maps, normalize_source_name
from news_fetcher.story_grouper import normalize_title_tokens, titles_are_near_duplicates

logger = logging.getLogger(__name__)

RIGHT_ENRICHMENT_TOPIC = "Targeted Right RSS Enrichment"
LEFT_ENRICHMENT_TOPIC = "Targeted Left RSS Enrichment"


# Seconds to connect, then between bytes. feedparser's own fetch has no
# timeout: on 2026-10-27 one stalled feed held the scheduler's startup run,
# and the Breaking News poller waiting behind it, for hours.
FEED_TIMEOUT = (10, 30)
FEED_ACCEPT = "application/atom+xml,application/rdf+xml,application/rss+xml,application/xml;q=0.9,text/xml;q=0.8,*/*;q=0.1"


def parse_feed(feed_url, etag=None, modified=None, session=None, body_hash=None):
    """feedparser.parse(feed_url), fetched with a timeout. Like feedparser, a
    request that fails comes back as an empty bozo result (so fallbacks
    apply), and a 304 to a conditional GET as status 304 with no entries.

    `session` reuses connections (the Breaking poller reads ~100 feeds every
    few minutes). `body_hash` is the `body_hash` an earlier read of this feed
    returned: a feed that doesn't honour conditional GETs but sends the same
    bytes again comes back as status 304, without being parsed again."""
    headers = {"User-Agent": feedparser.USER_AGENT, "Accept": FEED_ACCEPT}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    try:
        response = (session or requests).get(feed_url, headers=headers, timeout=FEED_TIMEOUT)
    except requests.RequestException as e:
        return feedparser.FeedParserDict(bozo=1, bozo_exception=e, entries=[], feed=feedparser.FeedParserDict())
    if response.status_code == 304:
        return feedparser.FeedParserDict(status=304, bozo=0, entries=[], feed=feedparser.FeedParserDict())
    digest = hashlib.sha1(response.content).hexdigest()
    if body_hash and digest == body_hash and response.status_code == 200:
        return feedparser.FeedParserDict(status=304, bozo=0, entries=[], feed=feedparser.FeedParserDict(),
                                         body_hash=digest)
    # feedparser looks headers up in lower case.
    feed = feedparser.parse(response.content,
                            response_headers={k.lower(): v for k, v in response.headers.items()})
    feed["status"] = response.status_code
    feed["href"] = response.url
    feed["etag"] = response.headers.get("ETag")
    feed["modified"] = response.headers.get("Last-Modified")
    feed["body_hash"] = digest
    return feed


def _active_feed_urls(bucket):
    """Enabled RssFeed URLs for a bucket (general / right_enrichment / left_enrichment / op_ed),
    in the scan order set on Settings › RSS feeds (aggregator/feed_order.py)."""
    from aggregator.feed_order import sort_feeds
    from aggregator.models import RssFeed
    return [f.url for f in sort_feeds(RssFeed.query.filter_by(bucket=bucket, enabled=True).all())]


def _remember_feed_outlet(feed_url, articles):
    """Keep the outlet a feed's articles came in under on its RssFeed rows, so
    an unlabelled feed can be ordered by reporting grade. Its own connection,
    like the scheduler's status rows, so it never commits a run's work."""
    from collections import Counter
    from aggregator import db
    from news_fetcher.fetch_and_store_articles.outlets import normalize_source_name
    names = Counter(normalize_source_name(a.get("source_name")) for a in articles if a.get("source_name"))
    if not names:
        return
    name = names.most_common(1)[0][0]
    try:
        with db.engine.begin() as conn:
            conn.execute(db.text(
                "UPDATE rss_feeds SET source_name = :name "
                "WHERE url = :url AND source_name IS DISTINCT FROM :name"
            ), {"name": name, "url": feed_url})
    except Exception as e:
        logger.warning(f"  [RSS] Couldn't record the outlet for {feed_url[:60]}: {e}")


def _feed_fallback_url(feed_url):
    """The fallback_url set on any RssFeed row for this URL, or None."""
    from aggregator.models import RssFeed
    row = (RssFeed.query.filter(RssFeed.url == feed_url, RssFeed.fallback_url.isnot(None))
           .with_entities(RssFeed.fallback_url).first())
    return row[0] if row and row[0] else None


def _fetch_with_fallback(feed_url, **kwargs):
    """fetch_feed() with the feed's fallback_url, if one is set. Each article
    carries the feed's own URL (not the fallback's) as `feed_url`, which is
    what its sections are keyed on (aggregator/sources.py), and the read is
    recorded for Settings › Sources (aggregator/feed_health.py) unless the
    Breaking poller reads it, which also knows when the fallback was used."""
    from aggregator import feed_health
    from aggregator.models import RssFeed
    source_name, articles = fetch_feed(feed_url, fallback_url=_feed_fallback_url(feed_url), **kwargs)
    for article in articles:
        article["feed_url"] = feed_url
    if articles:
        _remember_feed_outlet(feed_url, articles)
    if RssFeed.query.filter_by(url=feed_url, bucket="general", enabled=True).first() is not None:
        return source_name, articles
    if source_name is None and not articles:
        feed_health.record_feed_read(feed_url, feed_health.STATUS_ERROR, items=0, error="Could not be read")
    else:
        status = feed_health.STATUS_OK if articles else feed_health.STATUS_EMPTY
        feed_health.record_feed_read(feed_url, status, items=len(articles))
    return source_name, articles


def _feed_failed(feed):
    """True when feedparser got an HTTP error, or nothing it could parse."""
    status = feed.get("status")
    if status is not None and status >= 400:
        return True
    return not feed.entries and bool(feed.get("bozo"))


def _parse_published(entry):
    """Convert feedparser's published_parsed struct_time to datetime."""
    try:
        if entry.get("published_parsed"):
            return datetime(*entry.published_parsed[:6])
        if entry.get("updated_parsed"):
            return datetime(*entry.updated_parsed[:6])
    except Exception:
        pass
    return datetime.utcnow()


def _extract_image(entry):
    """Try to pull an image URL from various RSS media fields."""
    media = entry.get("media_content", [])
    if media and isinstance(media, list):
        url = media[0].get("url")
        if url:
            return url
    enclosures = entry.get("enclosures", [])
    if enclosures:
        url = enclosures[0].get("url") or enclosures[0].get("href")
        if url:
            return url
    thumbnail = entry.get("media_thumbnail", [])
    if thumbnail and isinstance(thumbnail, list):
        url = thumbnail[0].get("url")
        if url:
            return url
    return None


def _same_outlet(name_a, name_b):
    return bool(name_a and name_b) and normalize_source_name(name_a) == normalize_source_name(name_b)


def _title_already_stored(title, source_name, days=4):
    """True when this headline is already in articles or opinion_pieces.

    Lets a Google News entry we already have skip its lookup. Matching on
    the title alone is deliberate: the outlet name on an article is the
    normalized one, which can differ from Google's spelling.
    """
    from aggregator.models import Article, OpinionPiece
    cutoff = datetime.utcnow() - timedelta(days=days)
    for model in (Article, OpinionPiece):
        if model.query.filter(model.title == title, model.fetched_at >= cutoff).first() is not None:
            return True
    return False


def _title_stored_with_text(title, source_name, days=4):
    """_title_already_stored for a wire carrier's feed: a Reuters headline
    stored without its text (reuters.com is headline-only) doesn't count,
    so the carrier's copy can fill it in (news_fetcher/wire_carriers.py)."""
    from aggregator.models import Article
    cutoff = datetime.utcnow() - timedelta(days=days)
    for article in Article.query.filter(Article.title == title, Article.fetched_at >= cutoff):
        if len(article.content or "") >= wire_carriers.MIN_TEXT_CHARS:
            return True
    return False


def _entries_from_feed(feed, feed_url, max_entries):
    """(source_name, normalized article dicts) from a parsed feed. Google
    News links are left unresolved."""
    source_name = (
        feed.feed.get("title", feed_url.split("/")[2])
        if feed.feed else feed_url.split("/")[2]
    )

    google_feed = google_news.is_google_news_feed(feed_url)
    articles = []
    for entry in feed.entries[:max_entries]:
        title = entry.get("title", "").strip()
        url = entry.get("link", "").strip()
        entry_source = source_name
        if google_feed:
            # A Google News search feed mixes outlets in principle and
            # titles every entry "<headline> - <Outlet>"; the outlet is
            # the entry's <source>, not the feed's own title.
            entry_source = (entry.get("source") or {}).get("title") or ""
            # Twice: some publisher titles already end "- AP News", and
            # Google adds its own on top.
            for _ in range(2):
                title = google_news.strip_source_suffix(title, entry_source, same_outlet=_same_outlet)
            if not entry_source:
                continue
        if not title or not url:
            continue

        # Pass description as fallback content — scraper will attempt full text first
        content = entry.get("summary", "") or entry.get("description", "") or ""
        if google_feed:
            # Google's description is only a link back to news.google.com
            # and the outlet name. Kept, it became the "fallback" text of
            # every article the publisher blocks (AP 403, Reuters 401) and
            # was summarized as if it were the article (2026-10-17).
            content = ""

        articles.append({
            "title":        title,
            "content":      content,
            "url":          url,
            "source_name":  entry_source,
            "published_at": _parse_published(entry),
            "image_url":    _extract_image(entry),
            "author":       feed_entry_author(entry),
        })
    return source_name, articles


def fetch_feed(feed_url, max_entries=30, fallback_url=None):
    """
    Fetch a single RSS feed.
    Returns (source_name, list of normalized article dicts).

    When the feed answers with an HTTP error or can't be read and a
    `fallback_url` is given (a Google News search feed for the same outlet),
    that is fetched instead. Washington Post's feeds started answering 502 on
    2026-10-14 and took its op-eds out of the Op/Ed mix.
    """
    try:
        feed = parse_feed(feed_url)
        if fallback_url and _feed_failed(feed):
            logger.warning(
                f"  [RSS] {feed_url[:60]} failed (HTTP {feed.get('status', '-')}); "
                f"using fallback {fallback_url[:80]}"
            )
            return fetch_feed(fallback_url, max_entries=max_entries)
        source_name, articles = _entries_from_feed(feed, feed_url, max_entries)

        carrier_feed = wire_carriers.is_carrier_feed(feed_url)
        if google_news.is_google_news_feed(feed_url):
            already_stored = _title_stored_with_text if carrier_feed else _title_already_stored
            articles, stats = google_news.resolve_entries(articles, already_stored=already_stored)
            source_name = articles[0]["source_name"] if articles else source_name
            logger.info(
                f"  [RSS] Google News {feed_url[:80]}: {stats['entries']} entries, "
                f"{stats['too_old']} too old, "
                f"{stats['already_stored']} already stored, {stats['resolved']} resolved, "
                f"{stats['failed']} unresolved"
            )
        if carrier_feed:
            # Stored only as Reuters copy; ingestion drops the rest.
            articles = [{**article, "wire_only": True} for article in articles]
        logger.info(f"  [RSS] Got {len(articles)} articles from {feed_url[:60]}")
        return source_name, articles

    except Exception as e:
        logger.warning(f"  [RSS] Failed to fetch {feed_url[:60]}: {e}")
        if fallback_url:
            logger.warning(f"  [RSS] Using fallback {fallback_url[:80]}")
            return fetch_feed(fallback_url, max_entries=max_entries)
        return None, []


def read_feed_headlines(feed_url, max_entries=30, fallback_url=None, etag=None, modified=None):
    """Headlines only, for the Breaking poller (news_fetcher/breaking_feed.py):
    no Google link lookups, nothing stored or scraped. `etag`/`modified`
    make it a conditional GET. Returns (articles, feed_url_read, etag,
    modified); articles is None when the feed answered 304 Not Modified."""
    articles, feed_url, etag, modified, _ = read_feed_headlines_ex(
        feed_url, max_entries, fallback_url, etag, modified)
    return articles, feed_url, etag, modified


def read_feed_headlines_ex(feed_url, max_entries=30, fallback_url=None, etag=None, modified=None,
                           session=None, body_hash=None):
    """read_feed_headlines, plus a connection `session` and the `body_hash`
    of the last read (articles is None, too, when the body is the same).
    Returns (articles, feed_url_read, etag, modified, body_hash)."""
    extra = {}
    if session is not None:
        extra["session"] = session
    if body_hash:
        extra["body_hash"] = body_hash
    feed = parse_feed(feed_url, etag=etag, modified=modified, **extra)
    if feed.get("status") == 304:
        return None, feed_url, etag, modified, feed.get("body_hash") or body_hash
    if fallback_url and _feed_failed(feed):
        feed_url = fallback_url
        feed = parse_feed(feed_url)
    _, articles = _entries_from_feed(feed, feed_url, max_entries)
    return articles, feed_url, feed.get("etag"), feed.get("modified"), feed.get("body_hash")


RSS_MAX_ENTRIES_PER_FEED_GROQ = 10


def oped_feed_metrics(feed_url):
    """Fetch one `op_ed` feed into the Op/Ed table (opinion_pieces). Its
    metrics, for oped_rss_metrics()."""
    from news_fetcher.fetch_and_store_articles import store_opinion_feed

    source_name, articles = _fetch_with_fallback(feed_url)
    feed_metrics = store_opinion_feed(articles) if articles else {"input_articles": 0, "saved": 0}
    return {
        "feed_url": feed_url,
        "source_name": source_name,
        "input_articles": feed_metrics.get("input_articles", 0),
        "saved": feed_metrics.get("saved", 0),
        "skipped": feed_metrics.get("skipped") or {},
    }


def oped_rss_metrics(per_feed):
    """The Op/Ed run metrics from each feed's oped_feed_metrics()."""
    metrics = {"status": "ok", "feeds_attempted": len(per_feed), "input_articles": 0,
               "saved": 0, "skipped": {}, "per_feed": []}
    for feed in per_feed:
        metrics["input_articles"] += feed.get("input_articles", 0)
        metrics["saved"] += feed.get("saved", 0)
        merge_count_maps(metrics["skipped"], feed.get("skipped"))
        metrics["per_feed"].append({k: feed.get(k) for k in ("feed_url", "source_name", "input_articles", "saved")})
    logger.info(f"=== Op/Ed RSS: saved {metrics['saved']} of {metrics['input_articles']} from {len(per_feed)} feeds ===")
    return metrics


def fetch_and_store_oped_rss():
    """Fetch the `op_ed` feeds into the Op/Ed table (opinion_pieces).

    No scraping, embedding or LLM call, so the Groq cap below doesn't apply.
    Must be called within a Flask app context.
    """
    return oped_rss_metrics([oped_feed_metrics(feed_url) for feed_url in _active_feed_urls("op_ed")])


def active_feed_urls(bucket):
    """Enabled feed URLs for a bucket ("general" news or "op_ed")."""
    return _active_feed_urls(bucket)


def rss_max_entries():
    """Entries read per news feed.

    While Groq serves the fast tier, entries per feed are capped well below the
    normal 30 — every stored article costs at least one classify_article()
    call, and Groq's free-tier TPM budget can't keep up with the full
    wire-service volume.

    Keyed on the *fast* provider, not the global one: classification is a
    fast-tier call, so under split routing (LLM_PROVIDER=openrouter +
    LLM_FAST_PROVIDER=groq) the global provider says nothing about whether
    this budget applies.
    """
    from news_fetcher import llm_client
    fast_provider = llm_client.provider_for_tier(llm_client.TIER_FAST)
    return RSS_MAX_ENTRIES_PER_FEED_GROQ if fast_provider == "groq" else 30


def rss_feed_metrics(feed_url, max_entries=None):
    """Fetch one news feed and store its articles via the normal ingestion
    pipeline (store_articles). Its metrics, for rss_metrics()."""
    from news_fetcher.fetch_and_store_articles import store_articles

    source_name, articles = _fetch_with_fallback(feed_url, max_entries=max_entries or rss_max_entries())
    feed_metrics = store_articles(articles, "Global News", provider="rss") if articles else {}
    return {
        "feed_url": feed_url,
        "source_name": source_name,
        "has_articles": bool(articles),
        **{key: feed_metrics.get(key, 0) for key in ("input_articles", "stored", "new_outlets", "stories_touched")},
        **{key: feed_metrics.get(key) or {} for key in ("skipped", "scrape_statuses", "bias_buckets", "bias_sources")},
    }


def rss_metrics(per_feed):
    """The RSS run metrics from each feed's rss_feed_metrics()."""
    metrics = {
        "provider": "rss",
        "status": "ok",
        "feeds_attempted": len(per_feed),
        "feeds_with_articles": 0,
        "input_articles": 0,
        "stored": 0,
        "new_outlets": 0,
        "stories_touched": 0,
        "skipped": {},
        "scrape_statuses": {},
        "bias_buckets": {},
        "bias_sources": {},
        "per_feed": [],
    }
    for feed in per_feed:
        if feed.get("has_articles"):
            metrics["feeds_with_articles"] += 1
        for key in ("input_articles", "stored", "new_outlets", "stories_touched"):
            metrics[key] += feed.get(key, 0)
        for key in ("skipped", "scrape_statuses", "bias_buckets", "bias_sources"):
            merge_count_maps(metrics[key], feed.get(key))
        metrics["per_feed"].append({k: feed.get(k) for k in ("feed_url", "source_name", "input_articles", "stored")})
    logger.info(f"=== RSS fetch complete. Processed {metrics['input_articles']} articles. ===")
    return metrics


def fetch_and_store_rss():
    """
    Fetch all RSS feeds and store articles via the normal ingestion pipeline,
    one feed after another. Each article goes through the same dedup,
    scraping, embedding, topic classification, and story grouping as
    NewsAPI/GNews articles. The scheduler instead runs each feed as its own
    job, several at once (news_fetcher/pipeline_run.py).
    Must be called within a Flask app context.
    """
    logger.info("=== RSS fetch starting ===")
    max_entries = rss_max_entries()
    return rss_metrics([rss_feed_metrics(url, max_entries) for url in _active_feed_urls("general")])


def _story_bias_counts(story):
    counts = Counter()
    for article in story.articles:
        score = article.bias_score
        if score is None and article.outlet:
            score = article.outlet.bias_score
        counts[bias_bucket_for_score(score)] += 1
    return counts


def _story_reference_titles(story, max_titles=6):
    titles = []
    headline = getattr(story, "display_headline", None) or getattr(story, "headline", None)
    if headline:
        titles.append(headline)
    if story.title and story.title not in titles:
        titles.append(story.title)
    for article in story.articles[:max_titles]:
        if article.title and article.title not in titles:
            titles.append(article.title)
    return titles


def _story_keyword_tokens(story, max_tokens=8):
    token_counts = Counter()
    for title in _story_reference_titles(story):
        for token in normalize_title_tokens(title):
            token_counts[token] += 1
    return {token for token, _ in token_counts.most_common(max_tokens)}


def _story_needs_right_enrichment(story):
    if len(story.articles) < 2:
        return False

    counts = _story_bias_counts(story)
    if counts["lean_right"] or counts["right"]:
        return False

    rated_total = sum(counts[bucket] for bucket in ("left", "lean_left", "center", "lean_right", "right"))
    if rated_total < 2:
        return False

    leftish_total = counts["left"] + counts["lean_left"]
    if leftish_total >= 2:
        return True

    return leftish_total >= 1 and counts["center"] >= 2


def _story_needs_left_enrichment(story):
    if len(story.articles) < 2:
        return False

    counts = _story_bias_counts(story)
    if counts["left"] or counts["lean_left"]:
        return False

    rated_total = sum(counts[bucket] for bucket in ("left", "lean_left", "center", "lean_right", "right"))
    if rated_total < 2:
        return False

    rightish_total = counts["right"] + counts["lean_right"]
    if rightish_total >= 2:
        return True

    return rightish_total >= 1 and counts["center"] >= 2


def get_skewed_story_ids_for_right_enrichment(max_stories=5, candidate_pool=30, story_age_days=3):
    """
    Select top-ranked story IDs that still look skewed away from right coverage.
    Intended for a post-rerank, targeted second enrichment pass.
    """
    from aggregator.models import Story

    story_cutoff = datetime.utcnow() - timedelta(days=story_age_days)
    story_candidates = (
        Story.query
        .filter(
            Story.headline_score > 0,
            Story.created_at >= story_cutoff,
        )
        .order_by(Story.headline_score.desc())
        .limit(candidate_pool)
        .all()
    )

    selected = []
    for story in story_candidates:
        if not _story_needs_right_enrichment(story):
            continue
        selected.append(story.id)
        if len(selected) >= max_stories:
            break
    return selected


def get_skewed_story_ids_for_left_enrichment(max_stories=5, candidate_pool=30, story_age_days=3):
    """
    Select top-ranked story IDs that still look skewed away from left coverage.
    Intended for a post-rerank, targeted second enrichment pass.
    """
    from aggregator.models import Story

    story_cutoff = datetime.utcnow() - timedelta(days=story_age_days)
    story_candidates = (
        Story.query
        .filter(
            Story.headline_score > 0,
            Story.created_at >= story_cutoff,
        )
        .order_by(Story.headline_score.desc())
        .limit(candidate_pool)
        .all()
    )

    selected = []
    for story in story_candidates:
        if not _story_needs_left_enrichment(story):
            continue
        selected.append(story.id)
        if len(selected) >= max_stories:
            break
    return selected


def _feed_article_matches_story(article_data, story):
    article_title = (article_data.get("title") or "").strip()
    if not article_title:
        return False

    article_tokens = normalize_title_tokens(article_title)
    if not article_tokens:
        return False

    story_tokens = _story_keyword_tokens(story)
    if len(article_tokens & story_tokens) >= 3:
        return True

    for reference_title in _story_reference_titles(story):
        if titles_are_near_duplicates(article_title, reference_title):
            return True
        if len(article_tokens & normalize_title_tokens(reference_title)) >= 3:
            return True

    return False


def _enrich_stories_with_feed_set(
    target_stories,
    feed_urls,
    provider,
    topic_name,
    max_articles_per_story=3,
    lookback_hours=72,
):
    from news_fetcher.fetch_and_store_articles import store_articles

    metrics = {
        "provider": provider,
        "status": "ok",
        "stories_considered": len(target_stories),
        "stories_targeted": [],
        "feeds_attempted": len(feed_urls),
        "feeds_with_articles": 0,
        "feed_articles_scanned": 0,
        "input_articles": 0,
        "matched_articles": 0,
        "stored": 0,
        "new_outlets": 0,
        "stories_touched": 0,
        "skipped": {},
        "scrape_statuses": {},
        "bias_buckets": {},
        "bias_sources": {},
        "per_feed": [],
    }

    if not target_stories:
        metrics["status"] = "skipped_no_target_stories"
        return metrics

    recent_cutoff = datetime.utcnow() - timedelta(hours=lookback_hours)
    feed_articles = []
    for feed_url in feed_urls:
        source_name, articles = _fetch_with_fallback(feed_url)
        recent_articles = [article for article in articles if article.get("published_at") and article["published_at"] >= recent_cutoff]
        if recent_articles:
            metrics["feeds_with_articles"] += 1
        metrics["per_feed"].append({
            "feed_url": feed_url,
            "source_name": source_name,
            "input_articles": len(recent_articles),
        })
        feed_articles.extend(recent_articles)

    if not feed_articles:
        metrics["status"] = "skipped_no_recent_feed_articles"
        return metrics

    matched_articles = []
    matched_urls = set()
    for story in target_stories:
        story_matches = []
        for article_data in feed_articles:
            article_url = article_data.get("url")
            if not article_url or article_url in matched_urls:
                continue
            if _feed_article_matches_story(article_data, story):
                story_matches.append(article_data)

        story_matches = story_matches[:max_articles_per_story]
        for article_data in story_matches:
            matched_urls.add(article_data["url"])
            matched_articles.append(article_data)

        metrics["stories_targeted"].append({
            "story_id": story.id,
            "title": story.display_headline,
            "existing_bias": dict(_story_bias_counts(story)),
            "matched_articles": len(story_matches),
            "keywords": sorted(_story_keyword_tokens(story)),
        })

    metrics["feed_articles_scanned"] = len(feed_articles)
    metrics["matched_articles"] = len(matched_articles)
    metrics["input_articles"] = len(matched_articles)

    if not matched_articles:
        metrics["status"] = "skipped_no_story_matches"
        return metrics

    store_metrics = store_articles(matched_articles, topic_name, provider=provider)
    metrics["stored"] = store_metrics.get("stored", 0)
    metrics["new_outlets"] = store_metrics.get("new_outlets", 0)
    metrics["stories_touched"] = store_metrics.get("stories_touched", 0)
    merge_count_maps(metrics["skipped"], store_metrics.get("skipped"))
    merge_count_maps(metrics["scrape_statuses"], store_metrics.get("scrape_statuses"))
    merge_count_maps(metrics["bias_buckets"], store_metrics.get("bias_buckets"))
    merge_count_maps(metrics["bias_sources"], store_metrics.get("bias_sources"))
    return metrics


def enrich_skewed_stories_with_right_feeds(
    max_stories=8,
    max_articles_per_story=3,
    story_age_days=3,
    lookback_hours=72,
    candidate_story_ids=None,
):
    """
    For top-ranked stories that are missing center-right/right coverage,
    search a small RSS-only center-right/right feed set and ingest matches.
    """
    from aggregator.models import Story

    right_feed_urls = _active_feed_urls("right_enrichment")
    metrics = {
        "provider": "rss_enrichment_right",
        "status": "ok",
        "stories_considered": 0,
        "stories_targeted": [],
        "feeds_attempted": len(right_feed_urls),
        "feeds_with_articles": 0,
        "feed_articles_scanned": 0,
        "input_articles": 0,
        "matched_articles": 0,
        "stored": 0,
        "new_outlets": 0,
        "stories_touched": 0,
        "skipped": {},
        "scrape_statuses": {},
        "bias_buckets": {},
        "bias_sources": {},
        "per_feed": [],
    }

    story_cutoff = datetime.utcnow() - timedelta(days=story_age_days)
    story_query = Story.query.filter(
        Story.headline_score > 0,
        Story.created_at >= story_cutoff,
    )
    if candidate_story_ids:
        story_query = story_query.filter(Story.id.in_(candidate_story_ids))
    story_candidates = (
        story_query
        .order_by(Story.headline_score.desc())
        .limit(max_stories * 4 if not candidate_story_ids else max(len(candidate_story_ids), max_stories))
        .all()
    )
    metrics["stories_considered"] = len(story_candidates)

    target_stories = []
    for story in story_candidates:
        if not _story_needs_right_enrichment(story):
            continue
        target_stories.append(story)
        if len(target_stories) >= max_stories:
            break

    metrics = _enrich_stories_with_feed_set(
        target_stories,
        right_feed_urls,
        provider="rss_enrichment_right",
        topic_name=RIGHT_ENRICHMENT_TOPIC,
        max_articles_per_story=max_articles_per_story,
        lookback_hours=lookback_hours,
    )
    metrics["stories_considered"] = len(story_candidates)
    return metrics


def enrich_skewed_stories_with_left_feeds(
    max_stories=8,
    max_articles_per_story=3,
    story_age_days=3,
    lookback_hours=72,
    candidate_story_ids=None,
):
    """
    For top-ranked stories that are missing left/center-left coverage,
    search a small RSS-only left/center-left feed set and ingest matches.
    """
    from aggregator.models import Story

    story_cutoff = datetime.utcnow() - timedelta(days=story_age_days)
    story_query = Story.query.filter(
        Story.headline_score > 0,
        Story.created_at >= story_cutoff,
    )
    if candidate_story_ids:
        story_query = story_query.filter(Story.id.in_(candidate_story_ids))
    story_candidates = (
        story_query
        .order_by(Story.headline_score.desc())
        .limit(max_stories * 4 if not candidate_story_ids else max(len(candidate_story_ids), max_stories))
        .all()
    )

    target_stories = []
    for story in story_candidates:
        if not _story_needs_left_enrichment(story):
            continue
        target_stories.append(story)
        if len(target_stories) >= max_stories:
            break

    metrics = _enrich_stories_with_feed_set(
        target_stories,
        _active_feed_urls("left_enrichment"),
        provider="rss_enrichment_left",
        topic_name=LEFT_ENRICHMENT_TOPIC,
        max_articles_per_story=max_articles_per_story,
        lookback_hours=lookback_hours,
    )
    metrics["stories_considered"] = len(story_candidates)
    return metrics


def enrich_story_with_opposite_feeds(story, max_articles_per_story=3, lookback_hours=72):
    counts = _story_bias_counts(story)
    leftish_total = counts["left"] + counts["lean_left"]
    rightish_total = counts["right"] + counts["lean_right"]

    if leftish_total > rightish_total:
        direction = "right"
        feed_urls = _active_feed_urls("right_enrichment")
        provider = "rss_enrichment_right_manual"
        topic_name = RIGHT_ENRICHMENT_TOPIC
    elif rightish_total > leftish_total:
        direction = "left"
        feed_urls = _active_feed_urls("left_enrichment")
        provider = "rss_enrichment_left_manual"
        topic_name = LEFT_ENRICHMENT_TOPIC
    else:
        return {
            "provider": "rss_enrichment_manual",
            "status": "skipped_balanced_story",
            "direction": "none",
            "stories_considered": 1,
            "stories_targeted": [],
            "feeds_attempted": 0,
            "feeds_with_articles": 0,
            "feed_articles_scanned": 0,
            "input_articles": 0,
            "matched_articles": 0,
            "stored": 0,
            "new_outlets": 0,
            "stories_touched": 0,
            "skipped": {},
            "scrape_statuses": {},
            "bias_buckets": {},
            "bias_sources": {},
            "per_feed": [],
        }

    metrics = _enrich_stories_with_feed_set(
        [story],
        feed_urls,
        provider=provider,
        topic_name=topic_name,
        max_articles_per_story=max_articles_per_story,
        lookback_hours=lookback_hours,
    )
    metrics["direction"] = direction
    return metrics
