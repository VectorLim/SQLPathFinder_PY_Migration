from __future__ import annotations

import pandas as pd

from query import log_query


@log_query("Step 05 [lot_for_csr]")
def query_lot_for_csr(ipm_data: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    "Return candidates whose identifiers are absent from site history."
    hist_lots = history.iloc[:, 0] if not history.empty else pd.Series(dtype=str)
    df = ipm_data.loc[~ipm_data["lot"].isin(hist_lots), ["lot"]].rename(
        columns={"lot": "Lot_NCORisk"}
    )
    return df.drop_duplicates()
