"""Headlines' three views: Trending, Latest and Controversial. Read live
from the database rather than from the twice-daily edition, which still
drives automatic summaries and stays under Past editions.

- Trending: 3+ outlets with an article in the last 24 hours, ranked by
  story_rank's headline score (outlets, both-sides bonus, recent outlets,
  12-hour half-life). A story from an outlet the reader boosts
  (aggregator/source_priority.py) qualifies with one outlet and gets
  PRIORITY_BONUS.
- Latest: every story with an article in the last 24 hours, single-source
  included, boosted outlets' stories first, then newest article first.
- Controversial: 2+ left- and 2+ right-leaning outlets in the last 48 hours,
  ranked by how differently the two sides write it up (the distance between
  the mean embeddings of their articles, the framing gap) plus linked op-eds,
  with a bonus when columns come from both sides.

Outlets are counted without copies (aggregator/article_copies.py), and lean
is the article's score, else its outlet's, like story_rank.

Each section (topic) has the same three views of its own stories:
build(topic_id=) keeps the stories tagged with that topic.
"""
import threading
import time
from collections import namedtuple
from datetime import datetime, timedelta

import numpy as np
from sqlalchemy.orm import selectinload

from aggregator import db
from aggregator.article_copies import original_articles
from aggregator.article_signals import bias_bucket_for_score
from aggregator.models import Article, OpinionPiece, Story
from aggregator.opinion import leaning
from aggregator.sections import in_section
from aggregator.source_priority import PRIORITY_BONUS, boosted_story_ids
from aggregator.story_rank import _signal_rows, score_signals

VIEWS = ("trending", "latest", "controversial")
DEFAULT_VIEW = "trending"

LABELS = {
    "trending": ("Trending", "3+ outlets in the last 24h"),
    "latest": ("Latest", "Everything, newest first"),
    "controversial": ("Controversial", "Both sides, told differently"),
}

WINDOW_HOURS = 24
CONTROVERSIAL_WINDOW_HOURS = 48
TRENDING_MIN_OUTLETS = 3
CONTROVERSIAL_MIN_PER_SIDE = 2
LATEST_LIMIT = 150
# Same floor as the edition dedupe: blocked or paywalled articles have
# near-empty content and degenerate embeddings.
EMBEDDING_CONTENT_FLOOR = 500
# Controversy = GAP_WEIGHT x framing gap + OPED_WEIGHT x op-eds (at most
# OPED_CAP) + BOTH_SIDES_OPED_BONUS, halved every CONTROVERSY_HALF_LIFE_HOURS.
GAP_WEIGHT = 20.0
OPED_WEIGHT = 0.5
OPED_CAP = 10
BOTH_SIDES_OPED_BONUS = 1.0
CONTROVERSY_HALF_LIFE_HOURS = 24.0

# One listed story: the signals row, plus the controversy inputs when known.
Entry = namedtuple("Entry", "story_id signals score gap opeds")


def _side(score):
    bucket = bias_bucket_for_score(score)
    if bucket in ("left", "lean_left"):
        return "left"
    if bucket in ("right", "lean_right"):
        return "right"
    return None


def _unit_mean(vectors):
    if not vectors:
        return None
    mean = np.mean(vectors, axis=0)
    norm = np.linalg.norm(mean)
    return mean / norm if norm else None


def framing_gaps(story_ids):
    """{story_id: 1 - cosine(left centroid, right centroid)} for stories whose
    readable articles have embeddings on both sides."""
    if not story_ids:
        return {}
    stories = (Story.query.filter(Story.id.in_(list(story_ids)))
               .options(selectinload(Story.articles).selectinload(Article.outlet)).all())
    gaps = {}
    for story in stories:
        sides = {"left": [], "right": []}
        for article in original_articles(story.articles):
            if article.embedding is None or len(article.content or "") < EMBEDDING_CONTENT_FLOOR:
                continue
            score = article.bias_score
            if score is None and article.outlet:
                score = article.outlet.bias_score
            side = _side(score)
            if side:
                sides[side].append(np.asarray(article.embedding, dtype=float))
        left, right = _unit_mean(sides["left"]), _unit_mean(sides["right"])
        if left is not None and right is not None:
            gaps[story.id] = max(0.0, 1.0 - float(left @ right))
    return gaps


# Each story's framing gap, kept for GAP_KEEP_SECONDS while its coverage looks
# the same (outlets per side and newest article). It is most of what a
# ranking costs: every article's embedding of every both-sided story is read
# and averaged, and it moves only as articles arrive. Per worker process.
GAP_KEEP_SECONDS = 15 * 60
_gap_keep = {}
_GAP_KEEP_LIMIT = 4000


def _kept_framing_gaps(rows):
    """framing_gaps for the signal `rows`' stories, working out only the ones
    not kept."""
    clock = time.monotonic()
    gaps, missing = {}, []
    with _built_lock:
        for r in rows:
            kept = _gap_keep.get(r.story_id)
            sign = (r.outlets, r.left, r.right, r.newest)
            if kept and kept[1] == sign and clock - kept[0] < GAP_KEEP_SECONDS:
                if kept[2] is not None:
                    gaps[r.story_id] = kept[2]
            else:
                missing.append(r)
    if missing:
        fresh = framing_gaps([r.story_id for r in missing])
        gaps.update(fresh)
        with _built_lock:
            if len(_gap_keep) >= _GAP_KEEP_LIMIT:
                for sid in [k for k, v in _gap_keep.items() if clock - v[0] >= GAP_KEEP_SECONDS]:
                    del _gap_keep[sid]
                if len(_gap_keep) >= _GAP_KEEP_LIMIT:
                    _gap_keep.clear()
            for r in missing:
                _gap_keep[r.story_id] = (clock, (r.outlets, r.left, r.right, r.newest), fresh.get(r.story_id))
    return gaps


def opinion_counts(story_ids):
    """{story_id: (columns, from both sides)} for linked op-eds."""
    if not story_ids:
        return {}
    rows = (db.session.query(OpinionPiece.story_id, OpinionPiece.bias_score)
            .filter(OpinionPiece.story_id.in_(list(story_ids))).all())
    counts = {}
    for story_id, score in rows:
        total, sides = counts.get(story_id, (0, set()))
        side = _side(score)
        counts[story_id] = (total + 1, sides | ({side} if side else set()))
    return {sid: (total, sides == {"left", "right"}) for sid, (total, sides) in counts.items()}


def controversy_score(row, gap, opeds, now):
    columns, both_sides = opeds
    base = GAP_WEIGHT * (gap or 0.0) + OPED_WEIGHT * min(columns, OPED_CAP)
    if both_sides:
        base += BOTH_SIDES_OPED_BONUS
    # Coverage from both sides alone keeps a story listed, below any with a
    # measured gap or columns.
    base += 0.1 * min(row.left, row.right)
    newest = min(row.newest or now, now)
    age_hours = max(0.0, (now - newest).total_seconds() / 3600)
    return base * 0.5 ** (age_hours / CONTROVERSY_HALF_LIFE_HOURS)


# Built rankings kept for `max_age` seconds, by (topic, reader). Building
# one scans two days of articles and compares both sides' embeddings, and an
# app opening fetches Headlines and a section or two at once; the ranking
# only moves as articles arrive, a few times an hour. Per worker process.
_built = {}
_built_lock = threading.Lock()
_BUILT_LIMIT = 64


def build(now=None, hidden_ids=frozenset(), topic_id=None, user_id=None, max_age=0):
    """{view: [Entry]} for all three views, in display order, leaving out
    `hidden_ids` (stories the reader marked read). With topic_id, only that
    section's stories. user_id picks whose boosted outlets count (None: the
    admin's list). With max_age (seconds), a ranking built that recently for
    the same topic and reader is returned as it was, and a fresh one is kept;
    it needs `hidden_ids` empty, since those differ by reader's request."""
    if not max_age or hidden_ids or now is not None:
        return _build(now, hidden_ids, topic_id, user_id)
    key = (topic_id, user_id)
    clock = time.monotonic()
    with _built_lock:
        hit = _built.get(key)
        if hit and clock - hit[0] < max_age:
            return hit[1]
    result = _build(None, hidden_ids, topic_id, user_id)
    with _built_lock:
        if len(_built) >= _BUILT_LIMIT:
            for stale in [k for k, (at, _) in _built.items() if clock - at >= max_age]:
                del _built[stale]
            if len(_built) >= _BUILT_LIMIT:
                _built.clear()
        _built[key] = (clock, result)
    return result


def clear_built():
    """Forgets every kept ranking (tests; a change that must show at once)."""
    with _built_lock:
        _built.clear()
        _gap_keep.clear()


def _build(now, hidden_ids, topic_id, user_id):
    now = now or datetime.utcnow()
    rows = [r for r in _signal_rows(active_since=now - timedelta(hours=CONTROVERSIAL_WINDOW_HOURS), now=now)
            if r.story_id not in hidden_ids]
    if topic_id is not None:
        in_topic = _topic_story_ids(topic_id, [r.story_id for r in rows])
        rows = [r for r in rows if r.story_id in in_topic]
    day = now - timedelta(hours=WINDOW_HOURS)
    recent = [r for r in rows if r.newest and r.newest >= day]

    priority = boosted_story_ids([r.story_id for r in recent], user_id=user_id)
    trending = []
    for r in recent:
        boosted = r.story_id in priority
        if r.outlets >= TRENDING_MIN_OUTLETS or boosted:
            score = score_signals(r, now, PRIORITY_BONUS if boosted else 0.0)
            trending.append(Entry(r.story_id, r, score, None, None))
    trending.sort(key=lambda e: e.score, reverse=True)

    latest = [Entry(r.story_id, r, None, None, None) for r in recent]
    latest.sort(key=lambda e: (e.story_id in priority, e.signals.newest), reverse=True)

    both = [r for r in rows if r.left >= CONTROVERSIAL_MIN_PER_SIDE and r.right >= CONTROVERSIAL_MIN_PER_SIDE]
    ids = [r.story_id for r in both]
    gaps, opeds = _kept_framing_gaps(both), opinion_counts(ids)
    controversial = []
    for r in both:
        gap, columns = gaps.get(r.story_id), opeds.get(r.story_id, (0, False))
        controversial.append(Entry(r.story_id, r, controversy_score(r, gap, columns, now), gap, columns))
    controversial.sort(key=lambda e: e.score, reverse=True)

    return {"trending": trending, "latest": latest[:LATEST_LIMIT], "controversial": controversial}


def _topic_story_ids(topic_id, story_ids):
    """The ones of `story_ids` in the topic's section (aggregator/sections.py):
    every big story carries nearly every topic, so filtering on its topics
    alone made each section's Trending the same as Headlines'."""
    if not story_ids:
        return set()
    return {sid for (sid,) in db.session.query(Story.id)
            .filter(Story.id.in_(story_ids), in_section(topic_id))}


def load_stories(entries):
    """The Story objects for `entries`, in order, with .rank_entry set."""
    ids = [e.story_id for e in entries]
    if not ids:
        return []
    stories = {s.id: s for s in Story.query.filter(Story.id.in_(ids))
               .options(selectinload(Story.articles).selectinload(Article.outlet)).all()}
    out = []
    for entry in entries:
        story = stories.get(entry.story_id)
        if story is not None:
            story.rank_entry = entry
            out.append(story)
    return out


def gap_level(gap):
    if gap is None:
        return None
    return "high" if gap >= 0.15 else "moderate" if gap >= 0.07 else "low"


def short_why(view, entry):
    """Why a card is in the view, short enough to sit beside the L/C/R pill
    on a phone row or in a web card's meta row: "4 outlets in 6h",
    "High gap · 2 op-eds", "Both sides". The web's longer pills ("N
    reporting in the last 6h", "Framing gap: high · 6 op-eds") gave way to
    these. Trending's count shows beside the Breaking
    chip, not in place of it."""
    if view == "trending":
        return recent_why(entry.signals.recent)
    if view == "controversial":
        parts = []
        level = gap_level(entry.gap)
        if level:
            parts.append(f"{level.capitalize()} gap")
        columns = entry.opeds[0] if entry.opeds else 0
        if columns:
            parts.append(f"{columns} op-ed{'s' if columns != 1 else ''}")
        return " · ".join(parts) or "Both sides"
    return None


def recent_why(recent):
    """Trending's "4 outlets in 6h"; None when no outlet reported it lately."""
    if not recent:
        return None
    return f"{recent} outlet{'s' if recent != 1 else ''} in 6h"


ARRIVALS_HOURS = 12


def arrivals(story, now=None):
    """Trending's tap-for-detail chart on the phone: one entry per article the
    story picked up in the last ARRIVALS_HOURS, oldest first, by when we
    fetched it, with `first` set on the article that brought its outlet into
    the story. Copies of another article in the story
    are left out, as in the outlet counts."""
    now = now or datetime.utcnow()
    since = now - timedelta(hours=ARRIVALS_HOURS)
    articles = sorted((a for a in original_articles(story.articles) if a.fetched_at),
                      key=lambda a: (a.fetched_at, a.id or 0))
    seen, out = set(), []
    for article in articles:
        name = (article.outlet.name if article.outlet else None) or (article.source or "").strip()
        if not name:
            continue
        key = name.lower()
        first = key not in seen
        seen.add(key)
        if since <= article.fetched_at <= now:
            out.append({"name": name, "leaning": _arrival_leaning(article), "at": article.fetched_at,
                        "first": first})
    return out


def _arrival_leaning(article):
    score = article.bias_score
    if score is None and article.outlet:
        score = article.outlet.bias_score
    return leaning(score)


def recent_whys(story_ids, now=None):
    """{story_id: "N outlets in 6h"} for the section lists, the count Trending
    shows, for stories that have one."""
    if not story_ids:
        return {}
    return {r.story_id: recent_why(r.recent) for r in _signal_rows(story_ids=story_ids, now=now) if r.recent}


def hour_group(newest, now):
    """Latest's section headers."""
    if newest >= now - timedelta(hours=1):
        return "Last hour"
    if newest >= now - timedelta(hours=6):
        return "Last 6 hours"
    return "Earlier"
