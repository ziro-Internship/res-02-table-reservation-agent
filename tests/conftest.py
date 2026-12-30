import os
import sys
import tempfile
from pathlib import Path

# Make "import app" work when running pytest from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Keep automated pytest runs offline and deterministic even when .env has live keys.
os.environ["LLM_MODEL"] = ""
os.environ["EMBEDDING_MODEL"] = ""
os.environ["LANGFUSE_PUBLIC_KEY"] = ""
os.environ["LANGFUSE_SECRET_KEY"] = ""
os.environ["DATABASE_URL"] = ""

# Provide a deterministic baseline client config for legacy Day 1-16 tests;
# Day 17 Swap Tests (tests/test_swap.py) explicitly switch between client.yaml and client_b.yaml.
_LEGACY_BASELINE_CFG = Path(tempfile.gettempdir()) / "res02_pytest_baseline_client.yaml"
_LEGACY_BASELINE_CFG.write_text(
    """restaurant:
  name: "Demo Client"
  timezone: "Asia/Kolkata"
  manager_contact:
    phone: "+919000000000"
    email: "manager@example.com"
booking_rules:
  slot_duration_minutes: 90
  buffer_minutes: 0
  large_party_threshold: 10
  sections:
    - indoor
    - outdoor
    - AC
    - family
    - private_dining
opening_hours:
  monday: {open: "11:00", close: "23:00"}
  tuesday: {open: "11:00", close: "23:00"}
  wednesday: {open: "11:00", close: "23:00"}
  thursday: {open: "11:00", close: "23:00"}
  friday: {open: "11:00", close: "23:00"}
  saturday: {open: "11:00", close: "23:00"}
  sunday: {open: "11:00", close: "23:00"}
data:
  tables_csv: "data/tables.csv"
  reservations_csv: "data/reservations.csv"
""",
    encoding="utf-8",
)
os.environ["CLIENT_CONFIG_PATH"] = str(_LEGACY_BASELINE_CFG)
