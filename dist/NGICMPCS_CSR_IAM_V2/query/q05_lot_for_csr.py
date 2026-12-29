import pandas as pd
import pylog

logger = pylog.icmpcslog()


def execute_lot_for_csr(ipm_data, history) -> pd.DataFrame:
    logger.info("Step 05 [lot_for_csr]: starting...")
    hist_lots = history.iloc[:, 0] if not history.empty else []
    df = ipm_data.loc[~ipm_data["lot"].isin(hist_lots), ["lot"]].rename(
        columns={"lot": "Lot_NCORisk"}
    )
    df = df.drop_duplicates()
    logger.info(f"Step 05 [lot_for_csr]: completed ({len(df)} rows)")
    return df
