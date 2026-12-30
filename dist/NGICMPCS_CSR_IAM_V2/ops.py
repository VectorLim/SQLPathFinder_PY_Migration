from __future__ import annotations

import os
from datetime import datetime
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import pandas as pd
import pylog
import yaml
from datasyncx.utils.send_mail import send_msg

logger = pylog.icmpcslog()


def get_env_mode() -> str:
    """Validate the environment before selecting a SOIMS client."""
    mode = os.getenv("ENV_MODE", "production").strip().lower()
    if mode not in ("production", "test"):
        raise ValueError("ENV_MODE must be production or test")
    return mode


def load_site_var(name: str) -> dict[str, Any]:
    """Read site mappings directly in production or through the local helper."""
    if get_env_mode() == "production":
        import config

        values: dict[str, Any] = getattr(config, name)
        return values
    from function import Function_import

    helper = Function_import(facility=os.environ["SITE"].strip())
    return helper.import_remote_variable("config", name)


def load_recipients(site_dir: Path) -> list[str]:
    """Read operational recipients and fall back to the configured email list."""
    addresses = (site_dir / "CONFIG/email_list.txt").read_text(encoding="utf-8-sig")
    recipients = addresses.replace(",", " ").replace(";", " ").split()
    if recipients:
        return recipients
    settings = Path(__file__).with_name("datasyncx.yaml").read_text(encoding="utf-8")
    fallback: list[str] = yaml.safe_load(settings)["email_receivers"]
    return fallback


def read_history(hist_path: Path) -> pd.DataFrame:
    """Load prior lots as strings, treating missing or blank history as a first run."""
    try:
        history = pd.read_csv(hist_path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    except (FileNotFoundError, pd.errors.EmptyDataError):
        history = pd.DataFrame()
    logger.info(f"Loaded {len(history)} historical records from {hist_path}")
    return history


def update_history(
    hist_path: Path, history_df: pd.DataFrame, new_lots_df: pd.DataFrame
) -> pd.DataFrame:
    """Merge unique lots and atomically replace the site history file."""
    if len(history_df.columns):
        new_lots_df = new_lots_df.rename(columns={new_lots_df.columns[0]: history_df.columns[0]})
    previous = history_df.drop_duplicates()
    combined = pd.concat([previous, new_lots_df], ignore_index=True).drop_duplicates()
    hist_path.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(
        mode="w", dir=hist_path.parent, encoding="utf-8", newline="", delete=False
    )
    try:
        with temp:
            combined.to_csv(temp, index=False)
        os.replace(temp.name, hist_path)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    added = len(combined) - len(previous)
    logger.info(f"HIST.txt: appended {added} new lots; total={len(combined)}")
    return combined


def process_csr(
    site: str, lots_df: pd.DataFrame, ipm_df: pd.DataFrame, cfg: dict[str, str]
) -> None:
    """Validate one operation per lot and invoke AED only when both switches allow it."""
    if cfg.get("dCSR") == "Y" and cfg.get("dATTB") == "Y":
        lots = lots_df["Lot_NCORisk"].drop_duplicates()
        logger.info(f"AED lot_contain enabled for {len(lots)} candidates")
        operations = ipm_df[["lot", "operation"]].drop_duplicates().set_index("lot")["operation"]
        selected = operations.loc[lots]
        if not selected.index.is_unique or selected.isna().any() or selected.eq("").any():
            raise ValueError("Expected one operation per candidate lot")
        if get_env_mode() == "production":
            from config import MARS
            from utils.aed_api import AEDAPIClient

            facility = MARS[site].split("_", 1)[0]
            action = AEDAPIClient(facility=facility).lot_contain
        else:
            from function import Function_import

            fn = Function_import(facility=site)
            action = fn.import_remote_method("utils.aed_api", "AEDAPIClient", "lot_contain")
        for lot, operation in selected.items():
            response = action(str(lot), str(operation), cfg["dCCB"])
            status = response.get("status", response.get("Status", "returned"))
            logger.info(f"AED lot_contain lot={lot}, status={status}")
    else:
        logger.info("AED action disabled: dCSR and dATTB must both be Y")


def send_csr_report(ipm_df: pd.DataFrame, recipients: list[str], cfg: dict[str, str]) -> None:
    """Email the selected screening results and applied configuration as HTML."""
    title = "CWF_MLINCO_LOTHOLD"
    intro = "Lot on hold due to suspected MLI NCO. Lot will need to go through 100% XRAY (2846)"
    report = ipm_df.rename(columns=str.lower)

    columns = (
        "facility,operation,tool_entity,primary_entity,processing_end_date,"
        "lot,prodgroup3,product,visual_id,ws_loss_code,"
        "media_in_x,media_in_y,height,patch_lift_roi1,patch_lift_roi2,"
        "patch_lift_roi3,patch_lift_roi4,patch_lift_roi5,patch_lift_roi6,patch_lift_roi7,"
        "patch_lift_roi8,patch_lift_roi_max,lot_1,patch_sli,interposer_sli,"
        "nco_risk"
    )
    report = report[columns.split(",")]

    summary = "<br>".join(
        f"{escape(k)}: {escape(cfg[k])}" for k in ("dCSR", "dMWF", "dATTB", "dMST") if k in cfg
    )
    content = (
        f"<h2>{escape(title)}</h2><p>{escape(intro)}</p>"
        f"{report.to_html(index=False)}<p><strong>Configurations applied</strong><br>{summary}</p>"
    )
    send_msg(mail_title=title, mail_content=content, receiver=recipients, format_="html")
    logger.info(f"CSR HTML report sent to {len(recipients)} recipients")


def process_mms(
    site: str, source: pd.DataFrame, recipients: list[str], cfg: dict[str, str]
) -> None:
    """Write the mapped workflow file to the site submission folder when enabled."""
    if cfg.get("dMWF") != "Y":
        logger.info("dMWF=N: skipping MMS workflow submission")
        return
    logger.info("dMWF=Y: MMS workflow submission enabled")
    now = datetime.now(pylog.site_tz)
    source = source.rename(columns=str.lower)
    output = pd.DataFrame(
        {
            "DATE": now.strftime("%Y-%m-%d %H:%M:%S.000000"),
            "EMAIL": ";".join(recipients),
            "MODULE": "BA",
            "SIGNALTYPE": "ICMPCS",
            "COMPONENT_ID": "",
            "HOLD_LOT": "Y",
            "AUTO_CONTAIN": "N",
            "SHOULD_EMAIL": "Y",
            "MMS": "Y",
            "ALARMTYPE": "IAM_CWF_NCO",
            "SUB_ENTITY_1": "",
            "SUB_ENTITY_2": "",
            "SUB_ENTITY_3": "",
            "FACILITY": "",
            "PRODGROUP3": source["prodgroup3"],
            "ENTITY": source["primary_entity"],
            "DEFECT_SIDE": "",
            "DEFECT_MODE": "",
            "LOT_OWNR": "",
            "IMPACT_LOT_VI": source["lot"],
            "IMPACT_VIDS": "",
        },
        index=source.index,
    ).drop_duplicates()
    destination = Path(load_site_var("MIPPATH")[site])
    destination.mkdir(parents=True, exist_ok=True)
    username = os.environ["username"].split("\\")[-1]
    path = destination / f"{now:%Y%m%d%H%M%S}_{username}_output.pickle.csv"
    output.to_csv(path, index=False)
    logger.info(f"MMS wrote {path} ({len(output)} rows)")
