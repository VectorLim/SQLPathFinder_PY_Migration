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
_formatter = ecs_logging.StructlogFormatter()


def _format_event(logger: object, name: str, event: EventDict) -> str:
    """Render a site-local event using the ECS formatter with a private dictionary."""
    event["@timestamp"] = datetime.now(site_tz).isoformat(timespec="seconds")
    event["site"] = os.getenv("SITE")
    return _formatter(logger, name, dict(event))


logging.basicConfig(level=level, format="%(message)s")
logging.getLogger("datasyncx").setLevel(level)
structlog.configure(
    processors=[_format_event],
    wrapper_class=structlog.stdlib.BoundLogger,
    logger_factory=structlog.stdlib.LoggerFactory(),
)


def icmpcslog() -> structlog.stdlib.BoundLogger:
    """Return the shared SOIMS console logger."""
    return structlog.stdlib.get_logger("soims")
