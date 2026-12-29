import pandas as pd
import pylog
from datasyncx import AriesReader

from query import creds, pivot, sql_in_list

logger = pylog.icmpcslog()

SQL = """
SELECT
    bams0.facility, bams0.operation, bams0.module_name, bams0.tool_entity, bams0.primary_entity
    ,To_Char(bams0.processing_start_time,'yyyy-mm-dd hh24:mi:ss') AS processing_start_date
    ,To_Char(bams0.processing_end_time,'yyyy-mm-dd hh24:mi:ss') AS processing_end_date
    , bams0.lot, ml.product, mp.prodgroup3
    ,mp.product_description AS product_desc
    , ml.owner, bams2.visual_id, bams2.ws_loss_code, bams2.media_in_x, bams2.media_in_y,
    bams3.parameter
    ,Max(bams3.numeric_value) AS numeric_value
FROM
ARIES_Views.AV_BAMS_SESSION bams0
LEFT JOIN A_MARS_Lot ml ON bams0.lot=ml.lot
LEFT JOIN A_MARS_Product mp ON ml.product = mp.product
        AND ml.mars_schema=mp.mars_schema
        AND mp.facility=bams0.facility
INNER JOIN ARIES_Views.AV_BAMS_MEDIA_TESTING bams1 ON bams1.lao_start_ww = bams0.lao_start_ww
        AND bams1.obj_s_id = bams0.obj_s_id
INNER JOIN ARIES_Views.AV_BAMS_UNIT_TESTING bams2 ON bams2.lao_start_ww = bams1.lao_start_ww
        AND bams2.obj_s_id = bams1.obj_s_id
        AND bams2.obj_mt_id = bams1.obj_mt_id
LEFT JOIN ARIES_Views.AV_BAMS_DEVICE_RESULTS bams3 ON bams3.lao_start_ww = bams2.lao_start_ww
        AND bams3.obj_s_id = bams2.obj_s_id
        AND bams3.obj_mt_id = bams2.obj_mt_id
        AND bams3.obj_ut_id = bams2.obj_ut_id
WHERE
              (bams0.lot In
{values_0})
 AND      bams0.operation = '2303'
GROUP BY
    bams0.facility
    , bams0.operation, bams0.module_name, bams0.tool_entity, bams0.primary_entity,
    bams0.processing_start_time, bams0.processing_end_time, bams0.lot, ml.product,
    mp.prodgroup3, mp.product_description, ml.owner, bams2.visual_id, bams2.ws_loss_code,
    bams2.media_in_x, bams2.media_in_y, bams3.parameter
"""


def execute_aries_data(mars_data, site) -> pd.DataFrame:
    logger.info("Step 02 [aries_data]: starting...")
    if mars_data.empty:
        return pd.DataFrame()
    sql = SQL
    sql = sql.replace("{values_0}", sql_in_list(mars_data["lot_1"], "bams0.lot In"))
    df = AriesReader(**creds()).read(site=site, query=sql)
    logger.info(f"Step 02 [aries_data]: ARIES returned ({len(df)} rows)")
    if df.empty:
        return df
    df = pivot(df, "parameter", "numeric_value", agg="max")
    logger.info(f"Step 02 [aries_data]: completed ({len(df)} rows)")
    return df
