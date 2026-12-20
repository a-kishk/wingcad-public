import sys

from .cli import main

if __name__ == "__main__":  # worker processes (wingcad check on STEP) import this without running it
    sys.exit(main())
