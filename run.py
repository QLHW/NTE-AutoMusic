"""源码运行入口：python run.py"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from nte_music.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
