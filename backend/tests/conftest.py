import sys
from pathlib import Path

# Make `services.*` importable when running `pytest` from the repo root or backend/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
