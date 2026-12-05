"""Entrada do Vercel: expoe o app Flask."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from painel.web import app  # noqa: E402
