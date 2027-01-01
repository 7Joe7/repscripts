#!/bin/bash
# Build an entry point through the sandbox wrapper: ./build.sh [entry] [output]
ROOT=/Users/jerneker/.study-review/blood_toolkit
exec "$ROOT/run_sandboxed.sh" "$ROOT/toolkit" "build_${1:-btk.demo.main}" -- \
    /Users/jerneker/.blood/bin/blood --db "$ROOT/cache/blood_db" build "${1:-btk.demo.main}" --opt 3 -o "${2:-$ROOT/toolkit/demo_bin}"
