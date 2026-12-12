"""Run the bench's unit tests in parallel.

    python3 run_tests.py                  # every test_*.py, on all cores
    python3 run_tests.py test_atm test_dmt
    python3 run_tests.py --quick          # skip tests that took over 10 s last time
    python3 run_tests.py --durations 15   # also list the slowest tests

Tests run in separate worker processes. A class with setUpClass, or a
module with setUpModule, runs as one unit so its shared fixture is built
once; other tests run one by one. Units start slowest first, using the
times recorded in .test-durations.json by the previous run. Exits nonzero
if any test fails, errors or is not run.
"""
import argparse
import concurrent.futures as futures
import glob
import io
import json
import os
import sys
import time
import unittest

CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".test-durations.json")
QUICK_LIMIT = 10.0      # Seconds.


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def units(names):
    """Test ids grouped into the units that must share one process."""
    loader = unittest.TestLoader()
    groups = {}
    for test in flatten(loader.loadTestsFromNames(names)):
        if isinstance(test, unittest.loader._FailedTest):
            raise SystemExit(f"cannot load {test.id()}: {test._exception}")
        cls = type(test)
        module = sys.modules[cls.__module__]
        shared = ("setUpClass" in vars(cls) or "tearDownClass" in vars(cls)
                  or hasattr(module, "setUpModule"))
        key = f"{cls.__module__}.{cls.__qualname__}" if shared else test.id()
        groups.setdefault(key, []).append(test.id())
    return groups


class TimedResult(unittest.TextTestResult):
    def startTest(self, test):
        self._started = time.perf_counter()
        super().startTest(test)

    def stopTest(self, test):
        self.times[test.id()] = time.perf_counter() - self._started
        super().stopTest(test)


def run_unit(ids):
    """Worker: run one unit and return a picklable summary."""
    stream = io.StringIO()
    runner = unittest.TextTestRunner(stream=stream, verbosity=0, resultclass=TimedResult)
    TimedResult.times = {}
    result = runner.run(unittest.TestLoader().loadTestsFromNames(ids))
    problems = [(test.id(), text) for test, text in result.failures + result.errors]
    problems += [(test.id(), "unexpected success") for test in result.unexpectedSuccesses]
    return dict(run=result.testsRun, skipped=len(result.skipped), problems=problems,
                times=dict(TimedResult.times))


def load_cache():
    try:
        with open(CACHE) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("names", nargs="*", help="test modules, classes or methods")
    parser.add_argument("--quick", action="store_true",
                        help=f"skip tests that took over {QUICK_LIMIT:g} s in the last run")
    parser.add_argument("--durations", type=int, default=0, metavar="N",
                        help="list the N slowest tests")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count(), help="worker processes")
    args = parser.parse_args(argv)
    names = args.names or sorted(os.path.basename(p)[:-3] for p in glob.glob(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_*.py")))
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    groups = units(names)
    cache = load_cache()
    cost = {key: sum(cache.get(i, 1.0) for i in ids) for key, ids in groups.items()}
    skipped_slow = 0
    if args.quick:
        quick = {}
        for key, ids in groups.items():
            kept = [i for i in ids if cache.get(i, 0.0) <= QUICK_LIMIT]
            skipped_slow += len(ids) - len(kept)
            if kept:
                quick[key] = kept           # A shared fixture still runs once for the rest.
        groups = quick
    order = sorted(groups, key=lambda k: -cost[k])
    started = time.perf_counter()
    total = skipped = 0
    problems, times = [], {}
    with futures.ProcessPoolExecutor(max_workers=args.jobs) as pool:
        jobs = {pool.submit(run_unit, groups[key]): key for key in order}
        for job in futures.as_completed(jobs):
            out = job.result()
            total += out["run"]
            skipped += out["skipped"]
            problems += out["problems"]
            times.update(out["times"])
            print("F" if out["problems"] else ".", end="", flush=True)
    wall = time.perf_counter() - started
    print()
    for test_id, text in problems:
        print("=" * 70, f"FAIL: {test_id}", "-" * 70, text, sep="\n")
    if args.durations:
        print(f"\nSlowest {args.durations} tests:")
        for test_id, seconds in sorted(times.items(), key=lambda t: -t[1])[:args.durations]:
            print(f"  {seconds:7.1f} s  {test_id}")
    cache.update(times)
    with open(CACHE, "w") as fh:
        json.dump(dict(sorted(cache.items())), fh, indent=0)
    expected = sum(len(ids) for ids in groups.values())
    note = f", {skipped_slow} slow tests left out (--quick)" if skipped_slow else ""
    print(f"Ran {total} tests in {wall:.1f} s on {args.jobs} workers"
          f" ({skipped} skipped{note})")
    if problems or total != expected:
        print(f"FAILED ({len(problems)} problems, {expected - total} not run)")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
