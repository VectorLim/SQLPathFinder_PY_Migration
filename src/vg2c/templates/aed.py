"""SOIMS configuration and AED access. Test mode also contacts live services."""

import os
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache

from pylog import icmpcslog

_allowed = ContextVar("aed_enabled", default=False)
logger = icmpcslog()


def production():
    mode = os.getenv("ENV_MODE", "production").lower()
    if mode not in ("production", "test"):
        raise ValueError("ENV_MODE must be production or test")
    return mode == "production"


@cache
def _helper(site):
    from function import Function_import

    return Function_import(facility=site)


def load_site_var(name: str):
    if production():
        import config

        return getattr(config, name)
    return _helper(os.environ["SITE"]).import_remote_variable("config", name)


@contextmanager
def actions(cfg):
    token = _allowed.set(cfg.get("dATTB") == "Y")
    try:
        yield
    finally:
        _allowed.reset(token)


def _call(method, *args, enabled=True):
    if method not in {"lot_status", "lot_get_attr", "get_tester_traced_lots"} and not (
        enabled and _allowed.get()
    ):
        logger.info(f"Skipped AED {method}")
        return {}
    site = os.environ["SITE"]
    if production():
        from utils.aed_api import AEDAPIClient

        facility = load_site_var("MARS")[site].split("_", 1)[0]
        return getattr(AEDAPIClient(facility=facility), method)(*args)
    return _helper(site).import_remote_method("utils.aed_api", "AEDAPIClient", method)(*args)


def lot_status(lot):
    return _call("lot_status", lot)


def lot_get_attr(lot, attr_id):
    return _call("lot_get_attr", lot, attr_id)


def get_tester_traced_lots(lot, tester_id, tiu_id, thermal_id, fwd_offset, bwd_offset):
    return _call(
        "get_tester_traced_lots", lot, tester_id, tiu_id, thermal_id, fwd_offset, bwd_offset
    )


def lot_set_attr(lot, attr_id, value, *, enabled: bool = True):
    return _call("lot_set_attr", lot, attr_id, value, enabled=enabled)


def lot_hold(lot, operation, holdcode, comment, *, enabled: bool = True):
    return _call("lot_hold", lot, operation, holdcode, comment, enabled=enabled)


def lot_release(lot, operation, comment, *, enabled: bool = True):
    return _call("lot_release", lot, operation, comment, enabled=enabled)


def lot_move_in(lot, operation, *, enabled: bool = True):
    return _call("lot_move_in", lot, operation, enabled=enabled)


def lot_move_out(lot, operation, quantity, *, enabled: bool = True):
    return _call("lot_move_out", lot, operation, quantity, enabled=enabled)


def lot_contain(lot, operation, reference_number, *, enabled: bool = True):
    return _call("lot_contain", lot, operation, reference_number, enabled=enabled)


def lot_uncontain(lot, operation, reference_number, comment, *, enabled: bool = True):
    return _call("lot_uncontain", lot, operation, reference_number, comment, enabled=enabled)


def contain_lots(
    lots,
    reference_number,
    disposition,
    operations,
    emails,
    start_operation,
    *,
    enabled: bool = True,
):
    return _call(
        "contain_lots",
        lots,
        reference_number,
        disposition,
        operations,
        emails,
        start_operation,
        enabled=enabled,
    )


def entity_down(entity, module, component_id, description, *, enabled: bool = True):
    return _call("entity_down", entity, module, component_id, description, enabled=enabled)
