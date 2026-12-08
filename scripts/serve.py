#!/usr/bin/env python3
"""Start the pinned oMLX CLI with this harness's Qwen4 cache fix."""
import sys

from omlx.cli import main
from omlx_compat import apply


if __name__ == "__main__":
    apply()
    print("Qwen4 harness: oMLX 0.8.5 pooled-indexer cache fix enabled", file=sys.stderr, flush=True)
    main()
