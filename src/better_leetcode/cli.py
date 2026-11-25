"""Entry point: `uv run leetcode [daily | <number> | <slug>]`."""

from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="leetcode",
        description="Practice LeetCode problems in a terminal IDE with a Claude Haiku tutor.",
    )
    parser.add_argument(
        "problem", nargs="?",
        help="'daily', a problem number (e.g. 1) or a slug (e.g. two-sum). Omit for the start screen.",
    )
    args = parser.parse_args()

    # .env in the current directory first, then the project root. Real environment
    # variables always win over values from .env.
    load_dotenv(Path.cwd() / ".env")
    load_dotenv(PROJECT_ROOT / ".env")

    from .app import LeetCodeApp

    LeetCodeApp(args.problem).run()


if __name__ == "__main__":
    main()
