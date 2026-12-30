"""Statistical aggregates used by exported SQLite screening queries."""

from __future__ import annotations

import sqlite3
from statistics import stdev, variance

import pandas as pd


class Sample:
    """Collect the non-null numeric observations for one SQLite group."""

    def __init__(self) -> None:
        """Start a new group."""
        self.values: list[float] = []

    def step(self, value: float | None) -> None:
        """Skip SQL nulls while accumulating observations."""
        if value is not None:
            self.values.append(float(value))

    def finalize(self) -> float | None:
        """Return the sample deviation when there are enough observations."""
        return stdev(self.values) if len(self.values) > 1 else None


class Variance(Sample):
    """Calculate sample variance over the non-null values."""

    def finalize(self) -> float | None:
        """Return null for fewer than two observations."""
        return variance(self.values) if len(self.values) > 1 else None


def percentile(fraction: float) -> type[Sample]:
    """Bind a percentile to its SQLite aggregate class."""

    class Percentile(Sample):
        """Compute a linearly interpolated percentile for one group."""

        def finalize(self) -> float | None:
            """Return null for a group with no measurements."""
            if not self.values:
                return None
            return float(pd.Series(self.values).quantile(fraction))

    return Percentile


def register_statistics(conn: sqlite3.Connection) -> None:
    """Install statistical functions on this query's private connection."""
    aggregates = {"STDEV": Sample, "VAR": Variance}
    for n in (1, 5, 10, 25, 50, 65, 75, 80, 90, 95, 99):
        aggregates[f"P{n:02}"] = percentile(n / 100)
    for name, aggregate in aggregates.items():
        # Typeshed restricts finalize to int. SQLite also accepts REAL and NULL.
        conn.create_aggregate(name, 1, aggregate)  # type: ignore[arg-type]
