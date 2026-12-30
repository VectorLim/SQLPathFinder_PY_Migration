"""SOIMS structured console logging."""

import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import ecs_logging
import structlog
import yaml
from structlog.typing import EventDict

site_tz = timezone.utc
settings = yaml.safe_load(Path(__file__).with_name("datasyncx.yaml").read_text(encoding="utf-8"))
level = settings.get("log_level", "INFO")


def _site_context(_: object, __: str, event: EventDict) -> EventDict:
    event["@timestamp"] = datetime.now(site_tz).isoformat(timespec="seconds")
    event["site"] = os.getenv("SITE")
    return event


logging.basicConfig(level=level, format="%(message)s")
logging.getLogger("datasyncx").setLevel(level)
structlog.configure(
    processors=[_site_context, ecs_logging.StructlogFormatter()],
    wrapper_class=structlog.stdlib.BoundLogger,
    logger_factory=structlog.stdlib.LoggerFactory(),
)


def icmpcslog() -> structlog.stdlib.BoundLogger:
    return structlog.stdlib.get_logger("soims")
