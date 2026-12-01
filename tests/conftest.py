import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)
for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "TYPESAFE_API_KEY",
          "JEV_API_KEY"):
    os.environ.pop(k, None)
# Tests must not depend on the developer's shell: drop model/gate/config overrides.
for k in list(os.environ):
    if k.endswith(("_MODEL", "_REVIEWER", "_FALLBACKS")) or k.startswith("DE_TEAM_") or k in (
            "QUALITY_GATE", "GATE_MIN_PASS", "JEV_MIN_PASS", "GEMINI_DECISION_PRICE_PER_M", "GATE_FALLBACK_MODEL",
            "GEMINI_FREE_TIER"):
        os.environ.pop(k, None)
