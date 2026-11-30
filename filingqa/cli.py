import argparse
import sys
from pathlib import Path

from filingqa import canonical, store


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="filingqa")
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("load")
    load.add_argument("--extractions", type=Path, required=True)
    load.add_argument("--out", type=Path, required=True)
    load.add_argument("--allow", nargs="+", required=True)
    args = parser.parse_args(argv)

    try:
        report = store.load(args.extractions, args.out, args.allow)
    except store.LoadRefused as exc:
        print(exc.reason, file=sys.stderr)
        return 1

    print(canonical(report).decode("utf-8"))
    return 0
