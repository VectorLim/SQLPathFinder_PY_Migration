import pandas as pd
import pylog

logger = pylog.icmpcslog()


def execute_parmi_ipm_raw(mars_data, aries_data) -> pd.DataFrame:
    logger.info("Step 03 [parmi_ipm_raw]: starting...")
    if mars_data.empty or aries_data.empty:
        return mars_data.drop_duplicates()
    df = pd.merge(
        mars_data,
        aries_data,
        left_on=["lot_1", "operation_1"],
        right_on=["lot", "operation"],
        how="left",
    )
    df = df.drop_duplicates()
    logger.info(f"Step 03 [parmi_ipm_raw]: completed ({len(df)} rows)")
    return df
