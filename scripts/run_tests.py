"""Run the project tests using a temporary directory inside this workspace."""
import argparse
from pathlib import Path
import sys
import tempfile
import unittest

PROJECT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run project tests with temporary files kept inside the project.")
    parser.add_argument(
        "--pattern", default="test*.py",
        help="unittest discovery pattern; a narrower pattern splits a long full "
             "run into batches, e.g. 'test_[a-c]*.py' (default: all tests).")
    args = parser.parse_args(argv)
    temporary_root = (PROJECT / ".test-tmp").resolve()
    if not temporary_root.is_relative_to(PROJECT):
        raise ValueError("Test temporary files must stay inside the project")
    temporary_root.mkdir(exist_ok=True)
    tempfile.tempdir = str(temporary_root)
    sys.path.insert(0, str(PROJECT))
    # The local Parquet stack lives in .deps/parquet (see README). A narrow
    # --pattern run may never import a module that adds it, in which case
    # pyarrow is invisible and a test fails with a misleading "Parquet
    # verification dependency is unavailable". Make the dependency explicit.
    vendored = PROJECT / ".deps" / "parquet"
    if vendored.is_dir() and str(vendored) not in sys.path:
        sys.path.append(str(vendored))
    suite = unittest.defaultTestLoader.discover(str(PROJECT / "tests"),
                                                pattern=args.pattern)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.skipped:
        print(f"\nNOTE: {len(result.skipped)} checks were skipped because optional dependencies are missing. "
              "Install pandas and pyarrow, or restore .deps/parquet, to run them.")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
