import pandas as pd

from query import log_query


@log_query("Step 05 [lot_for_csr]")
def query_lot_for_csr(ipm_data, history) -> pd.DataFrame:
    hist_lots = history.iloc[:, 0] if not history.empty else []
    df = ipm_data.loc[~ipm_data["lot"].isin(hist_lots), ["lot"]].rename(
        columns={"lot": "Lot_NCORisk"}
    )
    return df.drop_duplicates()
