# Title
Filter prediction-market and gambling filler as low-value

## Body
`BETTING_TITLE_PATTERNS` covers sports-betting tipster content. Prediction-market pieces ("Kalshi odds for the Fed", "Polymarket traders give...") and casino or sportsbook affiliate pages get through, and they read as news in headlines and stories.

This adds `GAMBLING_TITLE_PATTERNS` and includes it in `is_betting_article()`, so `low_value_article_reason()` returns "betting" for them. The patterns match phrases, never a bare brand, so reporting about the companies still passes: "Kalshi sues Nevada regulators", "CFTC approves Polymarket's return", "State senate passes online casino bill", "DraftKings stock falls after earnings".

Covered: prediction-market odds and trader phrasing, "odds on / according to <market>", sportsbook and market promos, referral and sign-up bonus wording, sweepstakes casinos, "best/top casinos, sportsbooks, betting sites", no-deposit bonus, free spins, casino bonus/promo/review.

I have not run the patterns over a real article corpus. If they turn out too narrow or too broad on yours, the ingestion blocks page can add a bare title block, or the list can be tuned.

Tests are in `tests/test_betting_promo_filter.py` (titles that must be dropped and titles that must stay). CHANGELOG has an entry under Changed.
