"""Run inference from a project checkout with Reelvolve installed."""

import sys

from reelvolve.cli import main

if __name__ == "__main__":
    sys.exit(main(["infer", *sys.argv[1:]]))
