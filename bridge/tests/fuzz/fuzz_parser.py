#!/usr/bin/env python3
"""Atheris (libFuzzer) coverage-guided harness for the protocol parser.

The deeper companion to the Hypothesis property tests in
``tests/test_parser_fuzz.py``. It is NOT run in CI by default — Atheris needs a
libFuzzer/clang toolchain — but is kept here so it can run locally or on a
dedicated, isolated fuzzing runner (Priority 3 of the engineering standard).

Install:  pip install atheris
Run:      python bridge/tests/fuzz/fuzz_parser.py -atheris_runs=1000000
          python bridge/tests/fuzz/fuzz_parser.py corpus/   # replay a corpus

A crash writes a reproducer; add the offending input to
``tests/test_parser_fuzz.py`` as a regression, per §5.4 of the standard.
"""

from __future__ import annotations

import sys

import atheris  # fuzz-only dependency; not installed in CI

with atheris.instrument_imports():
    from biscuit_bridge.parser import ParseResult, parse_line


def test_one_input(data: bytes) -> None:
    fdp = atheris.FuzzedDataProvider(data)
    line = fdp.ConsumeUnicodeNoSurrogates(fdp.remaining_bytes())
    result = parse_line(line)
    # The security invariant: the parser never raises and always classifies.
    assert isinstance(result, ParseResult)


def main() -> None:
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
