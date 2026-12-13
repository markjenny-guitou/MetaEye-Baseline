"""Common state directory for the local web server and capture process."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.environ.get("METAEYE_WEB_STATE", ROOT / "runs/metaeye_web")).resolve()
