"""Run the evaluate command from an installed Reelvolve environment."""

import sys

from reelvolve.cli import main

if __name__ == "__main__":
    sys.exit(main(["evaluate", *sys.argv[1:]]))
