# Title
Run the startup fetch as a scheduler job

## Body
`news_fetcher/scheduler.py` runs the catch-up fetch on startup before `scheduler.start()`. A run takes an hour or more, so for that long no other job runs. That includes the 15-second backfill request check, so a backfill requested from the admin page after a restart sits unnoticed until the run ends.

The startup run is now a one-time `date` job, so the scheduler starts at once. Pipeline runs still never overlap: a new helper, `one_run_at_a_time()`, wraps the pipeline run and skips a call that arrives while another is going (the same outcome as before for a scheduled hour that came during a long run). The backfill already stops itself when a run is active (`stop_reason` / `run_is_active`), so a backfill requested during the startup run starts, notices the run and stops with the usual reason.

Tests for the helper are in `tests/test_scheduler_startup.py`: a call during a run is skipped, the next one goes ahead, and a failed run does not block the next. The scheduler suites pass. I did not run the scheduler process end to end against a live pipeline.

CHANGELOG has an entry under Fixed.
