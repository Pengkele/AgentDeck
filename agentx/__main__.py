"""Development entry point. Detached installation is only done by the Windows package."""

import argparse
import asyncio
from pathlib import Path

from . import __version__
from .service import run
from .windows_pair import PairWindow


def main():
    parser = argparse.ArgumentParser(description="Run AgentX in foreground without registering startup.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--data", type=Path, default=Path.home() / ".agentx-dev")
    args = parser.parse_args()
    args.data.mkdir(exist_ok=True, parents=True)
    (args.data / "pair.request").touch()
    try:
        asyncio.run(run(args.data, PairWindow(), lambda: print("AgentX ready"), lambda: False))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
