from pathlib import Path

PROPERTY_DATA_DIR = Path(__file__).resolve().parent
PROPERTY_DB_PATH = PROPERTY_DATA_DIR / "db.json"
PROPERTY_POLICY_PATH = PROPERTY_DATA_DIR / "policy.md"
PROPERTY_TASK_SET_PATH = PROPERTY_DATA_DIR / "tasks.json"

# Fixed "now" for the whole domain. Must match the date in policy.md.
CURRENT_DATE = "2026-01-12"
CURRENT_TIME = "2026-01-12T10:00"
