"""Upstream claude-video `watch` scripts, vendored unmodified.

The modules import each other by bare name (``from runtime import ...``), so this
package puts its own directory on sys.path before anything imports them.
"""
import sys
from pathlib import Path

_HERE = str(Path(__file__).parent.resolve())
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
