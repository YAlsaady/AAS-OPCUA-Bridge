"""Dynamic AAS to OPC UA bridge for the Digital Factory."""

from .config import BridgeConfig


def create_app(*args, **kwargs):
    """Import the optional web layer only when an application is requested."""

    from .api import create_app as _create_app

    return _create_app(*args, **kwargs)


__all__ = ["BridgeConfig", "create_app"]
