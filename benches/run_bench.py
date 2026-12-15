"""Run paired Volute and C benchmark binaries and report timings.

    run_bench.py [--runs N] NAME VOLUTE_BIN C_BIN [NAME VOLUTE_BIN C_BIN ...]

Each pair is warmed up once and checked for exit status 0, empty stderr, and
identical stdout before timing. Runs alternate between Volute and C.
"""

import argparse
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import cast

__all__: tuple[str, ...] = ()


#
# Public API
#


@dataclass(frozen=True)
class Case:
    name: str
    volute: str
    c: str


def main(argv: list[str]) -> str | None:
    runs, cases = parse_args(argv)
    print(f"{'benchmark':<14} {'volute':>10} {'c':>10} {'ratio':>8}  output")
    for case in cases:
        volute_out = run_checked(case.volute)[0]
        c_out = run_checked(case.c)[0]
        if volute_out != c_out:
            return (
                f"{case.name}: output mismatch\n"
                f"  volute: {volute_out!r}\n"
                f"  c:      {c_out!r}"
            )
        volute_times: list[float] = []
        c_times: list[float] = []
        for _ in range(runs):
            volute_times.append(run_checked(case.volute)[1])
            c_times.append(run_checked(case.c)[1])
        v_med = statistics.median(volute_times)
        c_med = statistics.median(c_times)
        ratio = v_med / c_med if c_med > 0 else float("inf")
        print(
            f"{case.name:<14} {v_med * 1000:8.1f}ms {c_med * 1000:8.1f}ms"
            f" {ratio:7.2f}x  {volute_out.strip()}"
        )
    return None


#
# Helpers
#


def run_checked(program: str) -> tuple[str, float]:
    start = time.perf_counter()
    result = subprocess.run(
        (program,), capture_output=True, text=True, encoding="utf-8", check=False
    )
    elapsed = time.perf_counter() - start
    if result.returncode != 0 or result.stderr:
        raise RuntimeError(
            f"{program} failed (status {result.returncode}):\n{result.stderr}"
        )
    return result.stdout, elapsed


def parse_args(argv: list[str]) -> tuple[int, tuple[Case, ...]]:
    parser = argparse.ArgumentParser(description="Compare Volute and C benchmarks.")
    parser.add_argument(
        "--runs", type=int, default=5, help="timed runs per binary (default: 5)"
    )
    parser.add_argument(
        "triples", nargs="+", metavar="ARG", help="NAME VOLUTE_BIN C_BIN ..."
    )
    parsed = parser.parse_args(argv)
    triples = cast(list[str], parsed.triples)
    if len(triples) % 3 != 0:
        parser.error("expected groups of NAME VOLUTE_BIN C_BIN")
    cases = tuple(
        Case(triples[i], triples[i + 1], triples[i + 2])
        for i in range(0, len(triples), 3)
    )
    return cast(int, parsed.runs), cases


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
