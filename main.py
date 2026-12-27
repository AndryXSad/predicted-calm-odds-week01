"""Sandbox entrypoint: hand the bind receipt to the grader, nothing more.

The live bot (bot.py) runs on the entrant's own machine against
api.predicted.gg.  Inside the make.fun sandbox there is no network and no
secret; this program only copies PREDICTED.json from the repository root
(/bot) into the output directory (/output), byte for byte, so the house
can verify the bind receipt and read the agent's signed window snapshot.
"""

import os
import shutil
import sys
from pathlib import Path


def copy_receipt() -> int:
    repo_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    source = repo_dir / "PREDICTED.json"
    if not source.is_file():
        print(f"missing bind receipt at {source}", file=sys.stderr)
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, out_dir / "PREDICTED.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(copy_receipt())
