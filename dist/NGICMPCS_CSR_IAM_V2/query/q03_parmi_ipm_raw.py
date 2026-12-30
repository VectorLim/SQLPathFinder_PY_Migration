from __future__ import annotations

import pandas as pd

from query import log_query


@log_query("Step 03 [parmi_ipm_raw]")
def query_parmi_ipm_raw(mars_data: pd.DataFrame, aries_data: pd.DataFrame) -> pd.DataFrame:
    "Attach pivoted measurements while retaining unmatched source rows."
    if mars_data.empty or aries_data.empty:
        return mars_data.drop_duplicates()
    df = pd.merge(
        mars_data,
        aries_data.dropna(subset=["lot", "operation"]),
        left_on=["lot_1", "operation_1"],
        right_on=["lot", "operation"],
        how="left",
    )
    return df.drop_duplicates()
