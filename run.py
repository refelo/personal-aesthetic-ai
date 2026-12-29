"""Run directly from a reviewed checkout, even with python -I."""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from personal_aesthetic_ai.cli import main

    raise SystemExit(main())
