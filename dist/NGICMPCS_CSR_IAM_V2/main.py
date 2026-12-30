from __future__ import annotations

import csv
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ops
import pandas as pd
import pylog
from datasyncx import email_on_exception
from dotenv import load_dotenv
from query.q01_mars_data import query_mars_data
from query.q02_aries_data import query_aries_data
from query.q03_parmi_ipm_raw import query_parmi_ipm_raw
from query.q04_ipm_data import query_ipm_data
from query.q05_lot_for_csr import query_lot_for_csr

load_dotenv()
logger = pylog.icmpcslog()
script_name = "NGICMPCS_CSR_IAM_V2"
# Only the ICMPCS mount is active. MAOATM mirroring is disabled.
ACTION_SWITCHES = ("dCSR", "dMWF", "dATTB")
ICMPCS_MOUNT = "/mnt"
CONFIG_TXT_DEFAULT = """Parameter,Value,Remarks
dCSR,N,Submit CSR signals
dMWF,N,Submit MMS workflow
dATTB,N,Enable AED actions
"""


def get_base_path(site: str, env_mode: str) -> Path:
    """Resolve the production mount or the configured host path for local testing."""
    if env_mode == "production":
        return Path(ICMPCS_MOUNT)
    paths = ops.load_site_var("ICMPCS_PATH")
    if site not in paths:
        raise RuntimeError(f"No ICMPCS_PATH entry for site {site}")
    return Path(paths[site]["host"])


def setup_folders(site: str, env_mode: str) -> Path:
    """Create missing site folders and files while preserving recipients and history."""
    site_dir = get_base_path(site, env_mode) / script_name / site
    for filename in ("CONFIG/email_list.txt", "HIST/HIST.txt"):
        path = site_dir / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.touch()
    return site_dir


def get_site_tz(site: str) -> timezone:
    """Convert the configured signed site offset into a fixed time zone."""
    offsets = ops.load_site_var("TZONE")
    if site not in offsets:
        raise RuntimeError(f"No TZONE entry for site {site}")
    offset = offsets[site]
    hours, minutes = map(int, offset.lstrip("+-").split(":"))
    sign = -1 if offset.startswith("-") else 1
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def read_config_values(site_dir: Path) -> dict[str, str]:
    """Read the site CSV and default absent action switches to disabled."""
    path = site_dir / "CONFIG/config.txt"
    if not path.exists():
        with path.open("x", encoding="utf-8") as stream:
            stream.write(CONFIG_TXT_DEFAULT)
    with path.open(newline="", encoding="utf-8-sig") as stream:
        cfg = {
            r["Parameter"].strip(): r["Value"].strip()
            for r in csv.DictReader(stream)
            if r.get("Parameter")
        }
    for name in ACTION_SWITCHES:
        cfg[name] = cfg.get(name, "N").upper()
    return cfg


def append_run_log(
    site: str, site_dir: Path, start_time: datetime, end_time: datetime, config: dict[str, str]
) -> None:
    """Append site-local run times and action switches to VF_CE.txt."""
    switches = [config.get(name, "") for name in ACTION_SWITCHES]
    with (site_dir / "VF_CE.txt").open("a", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerow([start_time, end_time, site, *switches])


@email_on_exception(extra_title=f"[icmpcs-soims]{script_name}")
def handle(
    job_id: str | None = None,
    context: str | None = None,
    header: str | None = None,
    body: str | None = None,
) -> tuple[bool, str, str]:
    """Initialize the site and record one run log entry even if the workflow fails."""
    print("SOIMS_HANDLER_INVOKED", flush=True)
    site = os.getenv("SITE", "").strip()
    if not site:
        raise RuntimeError("Environment variable SITE is not set")
    env_mode = ops.get_env_mode()
    pylog.site_tz = get_site_tz(site)
    site_dir = setup_folders(site, env_mode)
    start_time = datetime.now(pylog.site_tz)
    config: dict[str, str] = {}
    try:
        config = read_config_values(site_dir)
        switches = {k: config[k] for k in ACTION_SWITCHES}
        logger.info(f"Starting {script_name} site={site}, ENV_MODE={env_mode}, switches={switches}")
        return _handle(job_id, context, header, body, site=site, site_dir=site_dir, cfg=config)
    finally:
        append_run_log(site, site_dir, start_time, datetime.now(pylog.site_tz), config)


def _handle(
    job_id: str | None,
    context: str | None,
    header: str | None,
    body: str | None,
    *,
    site: str,
    site_dir: Path,
    cfg: dict[str, str],
) -> tuple[bool, str, str]:
    """Run the translated workflow in source order and return the SOIMS result."""
    recipients = ops.load_recipients(site_dir)

    lot_for_csr_df = pd.DataFrame()
    ipm_data_df = pd.DataFrame()

    hist_path = site_dir / "HIST/HIST.txt"
    history_df = ops.read_history(hist_path)

    mars_data_df = query_mars_data(site)
    aries_data_df = query_aries_data(mars_data_df, site)
    parmi_ipm_raw_df = query_parmi_ipm_raw(mars_data_df, aries_data_df)
    if not parmi_ipm_raw_df.empty:
        ipm_data_df = query_ipm_data(parmi_ipm_raw_df)
        lot_for_csr_df = query_lot_for_csr(ipm_data_df, history_df)
    if not lot_for_csr_df.empty:
        if cfg["dCSR"] == "Y":
            ops.process_csr(site, lot_for_csr_df, ipm_data_df, cfg)
        ops.send_csr_report(ipm_data_df, recipients, cfg)
        history_df = ops.update_history(hist_path, history_df, lot_for_csr_df)
    if not lot_for_csr_df.empty:
        if cfg["dMWF"] == "Y":
            ops.process_mms(site, ipm_data_df, recipients, cfg)

    logger.info(f"Completed {script_name} for site={site} (candidates={len(lot_for_csr_df)})")
    return True, "Workflow completed", f"candidates={len(lot_for_csr_df)}"


if __name__ == "__main__":
    handle()
