"""Preserve the original collection command and store downloads under this project."""
from pathlib import Path

from hybrid_quant.etf_data import CODES, END, START, TERMS, TICK, checked_rows, fetch, load_panel, sources


if __name__ == "__main__":
    fetch(Path(__file__).resolve().parents[1])
