"""Allow running the package via ``python -m chiller_optimizer``."""

import sys

from chiller_optimizer.cli import main

if __name__ == "__main__":
    sys.exit(main())
