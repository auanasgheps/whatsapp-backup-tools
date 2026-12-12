import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wab_sweeper.main import main

if __name__ == "__main__":
    raise SystemExit(main())
