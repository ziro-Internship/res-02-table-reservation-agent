import os
import sys
from pathlib import Path

# Make "import app" work when running pytest from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Keep automated pytest runs offline and deterministic even when .env has live keys.
os.environ["LLM_MODEL"] = ""
os.environ["EMBEDDING_MODEL"] = ""
os.environ["LANGFUSE_PUBLIC_KEY"] = ""
os.environ["LANGFUSE_SECRET_KEY"] = ""
os.environ["DATABASE_URL"] = ""
