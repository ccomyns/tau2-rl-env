"""Dashboard package and checkout-local benchmark import path."""
import sys
from pathlib import Path

# Prefer the benchmark snapshot shipped with this dashboard. On some macOS
# setups Python skips editable-install .pth files carrying the hidden flag.
_source = str(Path(__file__).resolve().parents[1] / 'tau2-bench' / 'src')
if _source not in sys.path:
    sys.path.insert(0, _source)
