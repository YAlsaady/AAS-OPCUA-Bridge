"""Environment-based configuration shared by direct and container execution."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .errors import ConfigurationError


DEFAULT_OPERATIONAL_INTERFACE_SEMANTIC_ID = (
    "https://digfab.hs-emden-leer.de/digitalfactory/semantic/"
    "submodels/OperationalInterface/1/0"
)
DEFAULT_STATIONS_SEMANTIC_ID = (
    "https://digfab.hs-emden-leer.de/digitalfactory/semantic/"
    "submodels/Stations/1/0"
)
DEFAULT_OPCUA_ENDPOINT_SEMANTIC_ID = (
    "https://admin-shell.io/idta/UAServerDatasheet/1/0/EndpointUri"
)


def load_env_file(path: str | Path, *, override: bool = False) -> None:
    """Load a small KEY=VALUE environment file without adding a dependency."""

    env_path = Path(path)
    if not env_path.is_file():
        raise ConfigurationError(f"Environment file does not exist: {env_path}")

    for line_number, raw_line in enumerate(
        env_path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigurationError(
                f"Invalid line {line_number} in {env_path}: expected KEY=VALUE"
            )
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name:
            raise ConfigurationError(
                f"Invalid line {line_number} in {env_path}: empty variable name"
            )
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if override or name not in os.environ:
            os.environ[name] = value


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigurationError(f"Required environment variable {name} is not set")
    return value


def _positive_float(name: str, default: float) -> float:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number") from exc
    if value <= 0:
        raise ConfigurationError(f"{name} must be greater than zero")
    return value


def _url(name: str, value: str, schemes: set[str]) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in schemes or not parsed.netloc:
        expected = ", ".join(sorted(schemes))
        raise ConfigurationError(f"{name} must use one of {expected}: {value!r}")
    return value.rstrip("/")


@dataclass(frozen=True)
class BridgeConfig:
    aas_repository_url: str
    submodel_repository_url: str
    bridge_public_url: str
    central_aas_id: str
    operational_interface_semantic_id: str
    stations_semantic_id: str
    opcua_endpoint_semantic_id: str
    discovery_interval_seconds: float = 30.0
    operational_interface_check_interval_seconds: float = 10.0
    opcua_reconnect_interval_seconds: float = 5.0

    @classmethod
    def from_environment(cls) -> "BridgeConfig":
        basyx_base_url = _url(
            "BASYX_BASE_URL",
            _required("BASYX_BASE_URL"),
            {"http", "https"},
        )
        aas_repository_url = _url(
            "AAS_REPOSITORY_URL",
            os.getenv("AAS_REPOSITORY_URL", basyx_base_url),
            {"http", "https"},
        )
        submodel_repository_url = _url(
            "SUBMODEL_REPOSITORY_URL",
            os.getenv("SUBMODEL_REPOSITORY_URL", basyx_base_url),
            {"http", "https"},
        )
        bridge_public_url = _url(
            "BRIDGE_PUBLIC_URL",
            _required("BRIDGE_PUBLIC_URL"),
            {"http", "https"},
        )

        return cls(
            aas_repository_url=aas_repository_url,
            submodel_repository_url=submodel_repository_url,
            bridge_public_url=bridge_public_url,
            central_aas_id=_required("CENTRAL_AAS_ID"),
            operational_interface_semantic_id=os.getenv(
                "OPERATIONAL_INTERFACE_SEMANTIC_ID",
                DEFAULT_OPERATIONAL_INTERFACE_SEMANTIC_ID,
            ).strip(),
            stations_semantic_id=os.getenv(
                "STATIONS_SEMANTIC_ID",
                DEFAULT_STATIONS_SEMANTIC_ID,
            ).strip(),
            opcua_endpoint_semantic_id=os.getenv(
                "OPCUA_ENDPOINT_SEMANTIC_ID",
                DEFAULT_OPCUA_ENDPOINT_SEMANTIC_ID,
            ).strip(),
            discovery_interval_seconds=_positive_float(
                "DISCOVERY_INTERVAL_SECONDS",
                30.0,
            ),
            operational_interface_check_interval_seconds=_positive_float(
                "OPERATIONAL_INTERFACE_CHECK_INTERVAL_SECONDS",
                10.0,
            ),
            opcua_reconnect_interval_seconds=_positive_float(
                "OPCUA_RECONNECT_INTERVAL_SECONDS",
                5.0,
            ),
        )
