"""溯稿 command runner for the Skill package: python scripts/sd.py <command> ...

Runs the bundled sourcedraft package without installing it.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sourcedraft.cli import main  # noqa: E402

raise SystemExit(main())
