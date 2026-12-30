#!/usr/bin/env python3
"""Box-side wrapper: copy this file together with the pipeline/ folder."""

import sys

from pipeline.media import master_audio_main

if __name__ == "__main__":
    sys.exit(master_audio_main())
