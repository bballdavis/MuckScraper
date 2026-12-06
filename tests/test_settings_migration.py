"""The saved-settings migration must stay on the single migration chain."""
from pathlib import Path
from alembic.script import ScriptDirectory


def test_saved_settings_migration_follows_a_real_revision_and_there_is_one_head():
    root = Path(__file__).resolve().parents[1]
    script = ScriptDirectory(str(root/'migrations'))
    assert len(script.get_heads()) == 1
    assert script.get_revision('d3b8f6a1e2c9').down_revision == 'a8d3e6f1c2b7'
