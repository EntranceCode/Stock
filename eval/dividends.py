"""Preserve the original collection command and store downloads under this project."""
from pathlib import Path

from hybrid_quant.dividends import CATALOG, REVIEW_SHA256, fetch, load_actions, reviewed_rows, verify_pdf


if __name__ == "__main__":
    fetch(Path(__file__).resolve().parents[1])
