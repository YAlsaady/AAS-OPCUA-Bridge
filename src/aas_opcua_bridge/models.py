"""Domain models shared by discovery, mapping, and runtime services."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class OperationArgument:
    name: str
    value_type: str | None


@dataclass(frozen=True)
class PropertyMapping:
    name: str
    aas_id_short_path: str
    value_type: str | None
    opcua_node: str
    aas_element_type: str = "Property"


@dataclass(frozen=True)
class OperationMapping:
    name: str
    aas_id_short_path: str
    opcua_object_node: str
    opcua_method_node: str
    input_arguments: tuple[OperationArgument, ...] = ()
    output_arguments: tuple[OperationArgument, ...] = ()


@dataclass(frozen=True)
class OperationalInterface:
    submodel_id: str
    submodel_id_short: str
    properties: tuple[PropertyMapping, ...] = ()
    operations: tuple[OperationMapping, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def fingerprint(self) -> str:
        """Return a stable mapping hash that excludes mutable runtime URLs."""

        relevant = {
            "submodel_id": self.submodel_id,
            "properties": [asdict(item) for item in self.properties],
            "operations": [asdict(item) for item in self.operations],
        }
        encoded = json.dumps(
            relevant,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def operation(self, path: str) -> OperationMapping:
        for operation in self.operations:
            if operation.aas_id_short_path == path:
                return operation
        raise KeyError(path)


@dataclass(frozen=True)
class StationAssignment:
    station_id_short: str
    station_number: int
    module_name: str | None
    module_aas_id: str | None


@dataclass(frozen=True)
class DiscoveredModule:
    aas_id: str
    aas_name: str
    opcua_endpoint: str
    station_number: int | None = None
    station_id_short: str | None = None
    module_name: str | None = None


@dataclass(frozen=True)
class DiscoverySnapshot:
    modules: tuple[DiscoveredModule, ...]
    warnings: tuple[str, ...] = ()

    def by_aas_id(self) -> dict[str, DiscoveredModule]:
        return {module.aas_id: module for module in self.modules}


@dataclass
class ModuleStatus:
    aas_id: str
    aas_name: str
    opcua_endpoint: str
    station_number: int | None
    mapping_fingerprint: str | None
    opcua_connected: bool
    last_connection_error: str | None
    last_reload_error: str | None
    last_sync_error: str | None
    mapping_warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
