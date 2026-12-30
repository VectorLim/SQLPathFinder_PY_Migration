# NGICMPCS_CSR_IAM_V2

SOIMS v1.5 runs one SITE per deployment. Review the following steps in execution order.

- [`query_mars_data`](query/q01_mars_data.py) — MARS

- [`query_aries_data`](query/q02_aries_data.py) — ARIES

- [`query_parmi_ipm_raw`](query/q03_parmi_ipm_raw.py) — SQLite

- [`query_ipm_data`](query/q04_ipm_data.py) — SQLite

- [`query_lot_for_csr`](query/q05_lot_for_csr.py) — SQLite


## Configuration

Set SITE and ENV_MODE. Production mounts /mnt and uses the base image's config and AED client.
Local test mode uses Docker and **contacts real systems**. Supply username and password through
the environment, plus API_KEY and API_CONFIG for AED. Never commit a populated .env.
Populate technical owners in datasyncx.yaml. Operational recipients come from CONFIG/email_list.txt
with the YAML list as fallback. Review CONFIG/config.txt before enabling dCSR, dMWF or dATTB.
The VF entry point uses only the ICMPCS mount. MAOATM mirroring is disabled.
Each site retains HIST/HIST.txt and one VF_CE.txt run log. Workflow failures propagate through
the DataSyncX exception notifier after the run log is written.

## Review before running

JMP and JSL steps are ignored. Supply any files they would have produced before running dependent steps.
Verify SQL filters, actual column names, recipients and external paths. Review all writes and actions.
Review source-specific facility and date literals in the SQL. These filters are retained verbatim.
Where SOIMS replaces the legacy site bootstrap, its default configuration and exception notifier
do not reproduce legacy missing-config, row-count or share-access emails. Confirm any required
preflight checks and recipient routing with the deployment owner.

Confirm how AED reports failed actions before enabling dATTB. A returned status is logged.
If the call returns normally, the workflow continues to reporting and history updates.

Verify that the site's MIPPATH resolves to the mounted MMS submission folder before enabling dMWF.

- Verify lot_contain at the candidate IPM operation and supply '<<<dCCB>>>' before enabling AED.
