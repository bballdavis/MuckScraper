"""Recompute story topics from their articles, once, for stories made before
topics followed the articles (2026-11-17).

    python -m news_fetcher.refresh_story_topics --dry-run
    python -m news_fetcher.refresh_story_topics --days 60

A story's topics are the ones at least a quarter of its classified articles
carry (news_fetcher/fetch_and_store_articles/story_topics.py). New stories
get that as articles join; this catches up the ones that already piled up
topics, so section pages need no help from the read-time check in
aggregator/sections.py. Safe to run again: it changes only stories whose
topics differ.
"""
import argparse


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--days", type=int, default=60,
                        help="stories created in the last N days (default 60)")
    parser.add_argument("--all", action="store_true", help="every story, whatever its age")
    parser.add_argument("--dry-run", action="store_true", help="count what would change; save nothing")
    args = parser.parse_args()

    from aggregator.app import app
    from news_fetcher.fetch_and_store_articles.story_topics import refresh_recent_story_topics

    with app.app_context():
        looked_at, changed = refresh_recent_story_topics(
            days=None if args.all else args.days, dry_run=args.dry_run)
    verb = "would change" if args.dry_run else "changed"
    print(f"Looked at {looked_at} stories; {verb} the topics of {changed}.")


if __name__ == "__main__":
    main()
