#!/usr/bin/env python3
"""Box-side wrapper: copy this file together with the pipeline/ folder."""

import sys

from pipeline.media import check_specs_main

if __name__ == "__main__":
    sys.exit(check_specs_main())
