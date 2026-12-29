import pandas as pd
import pylog

from query import run_sqlite

logger = pylog.icmpcslog()

SETUP = """
DROP TABLE IF EXISTS T_L0_Init;
CREATE TABLE T_L0_Init AS
SELECT /*L0*/
    a0.[lot_1], a0.[newqty1], a0.[facility], a0.[operation], a0.[tool_entity],
    a0.[primary_entity], a0.[processing_end_date], a0.[lot], a0.[prodgroup3], a0.[product],
    a0.[visual_id], a0.[ws_loss_code], a0.[media_in_x], a0.[media_in_y], a0.[height],
    a0.[patch_lift_roi1], a0.[patch_lift_roi2], a0.[patch_lift_roi3], a0.[patch_lift_roi4],
    a0.[patch_lift_roi5], a0.[patch_lift_roi6], a0.[patch_lift_roi7], a0.[patch_lift_roi8],
    a0.[patch_lift_roi_max], a0.[patch_sli], a0.[interposer_sli]
         ,CASE
        WHEN a0.[patch_lift_roi4]  >= 2000
        AND  a0.[patch_lift_roi_max]  >= 2030 THEN '1'
        WHEN a0.[patch_lift_roi8] >= 2000
        AND  a0.[patch_lift_roi_max]  >= 2030 THEN '1' ELSE '0' END AS [NCO_Risk]
FROM
[PARMI_IPM_RAW] a0
;
DROP TABLE IF EXISTS T_L0_1_1;
CREATE TABLE T_L0_1_1 AS
SELECT COUNT(DISTINCT  visual_id) AS AF$S1
,lot_1 AS AF$PB1
FROM T_L0_Init GROUP BY
AF$PB1
;
CREATE INDEX T_L0_1_1_Idx ON T_L0_1_1 (AF$PB1);
DROP TABLE IF EXISTS T_L0_1_Result;
CREATE TABLE T_L0_1_Result AS
SELECT a0.rowid AS orig_rowid, a1.AF$S1 AS [VIDCount]
FROM T_L0_Init a0 LEFT JOIN T_L0_1_1 a1 ON
lot_1 = a1.AF$PB1
;
DROP TABLE IF EXISTS T_L0_1_1;
CREATE INDEX T_L0_1_Result_Idx ON T_L0_1_Result (orig_rowid);
DROP TABLE IF EXISTS T_L0_Result;
CREATE TABLE T_L0_Result AS
SELECT
    a0.*, [VIDCount]
FROM T_L0_Init a0
LEFT JOIN T_L0_1_Result a1 ON a0.rowid = a1.orig_rowid
;
DROP TABLE IF EXISTS T_L0_1_Result;
DROP TABLE IF EXISTS T_L0_Init;
"""

SQL = """
SELECT /*L3*/
    *
FROM
(
SELECT /*L2*/
    *
         ,CASE WHEN  [NCO_Risk]  = '1' OR  [VIDCount] < 2 THEN '1' ELSE '0' END AS [FlagLot]
FROM
(
SELECT /*L1*/
    *
FROM
(
T_L0_Result
)
WHERE
              [NCO_Risk] = '1'
) t /*L1*/
) t /*L2*/
WHERE
              [FlagLot] = '1'
;
"""


def execute_ipm_data(parmi_ipm_raw) -> pd.DataFrame:
    logger.info("Step 04 [ipm_data]: starting...")
    df = run_sqlite(SQL, setup=SETUP, parmi_ipm_raw=parmi_ipm_raw)
    logger.info(f"Step 04 [ipm_data]: completed ({len(df)} rows)")
    return df
