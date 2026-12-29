import csv
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ops
import pylog
from datasyncx import email_on_exception
from dotenv import load_dotenv
from ops import get_env_mode
from query.q01_mars_data import execute_mars_data
from query.q02_aries_data import execute_aries_data
from query.q03_parmi_ipm_raw import execute_parmi_ipm_raw
from query.q04_ipm_data import execute_ipm_data
from query.q05_lot_for_csr import execute_lot_for_csr

load_dotenv()
logger = pylog.icmpcslog()
script_name = "NGICMPCS_CSR_IAM_V2"
# Only the ICMPCS mount is active. MAOATM mirroring is disabled.
ICMPCS_MOUNT = "/mnt"
CONFIG_TXT_DEFAULT = """Parameter,Value,Remarks
dCSR,N,Submit CSR signals
dMWF,N,Submit MMS workflow
dATTB,N,Enable AED actions
"""


def get_site() -> str:
    site = os.getenv("SITE", "").strip()
    if not site:
        raise RuntimeError("Environment variable SITE is not set")
    return site


def get_base_path() -> Path:
    if get_env_mode() == "production":
        return Path(ICMPCS_MOUNT)
    site = get_site()
    paths = ops.load_site_var("ICMPCS_PATH")
    if site not in paths:
        raise RuntimeError(f"No ICMPCS_PATH entry for site {site}")
    return Path(paths[site]["host"])


def _create_structure(root: Path) -> Path:
    site_dir = root / script_name / get_site()
    for filename in ("CONFIG/email_list.txt", "HIST/HIST.txt"):
        path = site_dir / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.touch()
    return site_dir


def setup_folders() -> Path:
    return _create_structure(get_base_path())


def get_site_tz() -> timezone:
    site = get_site()
    offsets = ops.load_site_var("TZONE")
    if site not in offsets:
        raise RuntimeError(f"No TZONE entry for site {site}")
    offset = offsets[site]
    hours, minutes = map(int, offset.lstrip("+-").split(":"))
    sign = -1 if offset.startswith("-") else 1
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def read_config_values(site_dir: Path) -> dict[str, str]:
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
    for name in ("dCSR", "dMWF", "dATTB"):
        cfg[name] = cfg.get(name, "N").upper()
    return cfg


def append_run_log(
    site_dir: Path, start_time: datetime, end_time: datetime, config: dict[str, str]
) -> None:
    switches = [config.get(name, "") for name in ("dCSR", "dMWF", "dATTB")]
    with (site_dir / "VF_CE.txt").open("a", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerow([start_time, end_time, get_site(), *switches])


@email_on_exception(extra_title=f"[icmpcs-soims]{script_name}")
def handle(
    job_id: str | None = None,
    context: str | None = None,
    header: str | None = None,
    body: str | None = None,
) -> tuple[bool, str, str]:
    print("SOIMS_HANDLER_INVOKED", flush=True)
    site = get_site()
    env_mode = get_env_mode()
    pylog.site_tz = get_site_tz()
    site_dir = setup_folders()
    start_time = datetime.now(pylog.site_tz)
    config = {}
    try:
        config = read_config_values(site_dir)
        switches = {k: config[k] for k in ("dCSR", "dMWF", "dATTB")}
        logger.info(
            f"Starting {script_name} for site={site}, ENV_MODE={env_mode}, switches={switches}"
        )
        return _handle(job_id, context, header, body, site_dir=site_dir, cfg=config)
    finally:
        append_run_log(site_dir, start_time, datetime.now(pylog.site_tz), config)


def _handle(
    job_id, context, header, body, *, site_dir: Path, cfg: dict[str, str]
) -> tuple[bool, str, str]:
    site = get_site()
    recipients = ops.load_recipients(site_dir)

    hist_path = site_dir / "HIST/HIST.txt"
    history_df = ops.read_history(hist_path)

    mars_data_df = execute_mars_data(site)
    aries_data_df = execute_aries_data(mars_data_df, site)
    parmi_ipm_raw_df = execute_parmi_ipm_raw(mars_data_df, aries_data_df)
    if parmi_ipm_raw_df.empty:
        logger.info("No raw records returned; finishing early")
        return True, "No raw records", ""
    ipm_data_df = execute_ipm_data(parmi_ipm_raw_df)
    lot_for_csr_df = execute_lot_for_csr(ipm_data_df, history_df)
    if lot_for_csr_df.empty:
        logger.info("No new candidate lots after history deduplication")
        return True, "No new candidate lots", ""
    ops.process_csr(site, lot_for_csr_df, ipm_data_df, recipients, cfg)
    ops.update_history(hist_path, history_df, lot_for_csr_df)
    ops.process_mms(site, ipm_data_df, recipients, cfg)

    logger.info(f"Completed {script_name} for site={site} (candidates={len(lot_for_csr_df)})")
    return True, "Workflow completed", f"candidates={len(lot_for_csr_df)}"


if __name__ == "__main__":
    handle()
