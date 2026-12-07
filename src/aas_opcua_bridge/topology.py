"""Central-Module topology parsing and dynamic module discovery."""

from __future__ import annotations

from typing import Any

from .errors import AasModelError
from .models import (
    DiscoveredModule,
    DiscoverySnapshot,
    StationAssignment,
)
from .operational_interface import has_semantic_id, model_type
from .repository import BasyxRepository


class StationsParser:
    """Parse only the Central Module's Stations Submodel."""

    def parse(self, submodel: dict[str, Any]) -> tuple[StationAssignment, ...]:
        assignments: list[StationAssignment] = []
        elements = submodel.get("submodelElements")
        if not isinstance(elements, list):
            raise AasModelError("Stations Submodel has invalid submodelElements")
        for element in elements:
            if not isinstance(element, dict):
                continue
            if model_type(element) != "SubmodelElementCollection":
                continue
            assignment = self._parse_station(element)
            assignments.append(assignment)
        assignments.sort(key=lambda item: item.station_number)
        return tuple(assignments)

    @staticmethod
    def _parse_station(element: dict[str, Any]) -> StationAssignment:
        station_id_short = str(element.get("idShort") or "")
        values = element.get("value")
        if not station_id_short or not isinstance(values, list):
            raise AasModelError("Invalid station collection")
        properties = {
            item.get("idShort"): item.get("value")
            for item in values
            if isinstance(item, dict) and item.get("idShort")
        }
        try:
            station_number = int(properties["StationNumber"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AasModelError(
                f"Station {station_id_short!r} has no valid StationNumber"
            ) from exc

        def optional(name: str) -> str | None:
            value = properties.get(name)
            if value is None or not str(value).strip():
                return None
            return str(value).strip()

        return StationAssignment(
            station_id_short=station_id_short,
            station_number=station_number,
            module_name=optional("ModuleName"),
            module_aas_id=optional("ModuleAasId"),
        )


class OpcUaEndpointResolver:
    def __init__(self, repository: BasyxRepository, semantic_id: str) -> None:
        self.repository = repository
        self.semantic_id = semantic_id

    async def resolve(self, aas_id: str) -> str:
        for submodel_id in await self.repository.referenced_submodel_ids(aas_id):
            submodel = await self.repository.get_submodel(submodel_id)
            endpoint = self._find_endpoint(submodel)
            if endpoint is not None:
                if not endpoint.startswith("opc.tcp://"):
                    raise AasModelError(
                        f"AAS {aas_id!r} contains invalid OPC UA endpoint {endpoint!r}"
                    )
                return endpoint
        raise AasModelError(
            f"AAS {aas_id!r} contains no OPC UA EndpointUri with semanticId "
            f"{self.semantic_id!r}"
        )

    def _find_endpoint(self, element: dict[str, Any]) -> str | None:
        if model_type(element) == "Property" and has_semantic_id(
            element,
            self.semantic_id,
        ):
            value = element.get("value")
            if not isinstance(value, str) or not value.strip():
                raise AasModelError("OPC UA EndpointUri has no string value")
            return value.strip()
        children: list[dict[str, Any]] = []
        for key in ("submodelElements", "value"):
            value = element.get(key)
            if isinstance(value, list):
                children.extend(item for item in value if isinstance(item, dict))
        for child in children:
            result = self._find_endpoint(child)
            if result is not None:
                return result
        return None


class CentralTopologyProvider:
    """Discover module AAS identifiers without coupling bridge instances to Central."""

    def __init__(
        self,
        *,
        repository: BasyxRepository,
        central_aas_id: str,
        stations_semantic_id: str,
        endpoint_resolver: OpcUaEndpointResolver,
        include_central_module: bool = True,
    ) -> None:
        self.repository = repository
        self.central_aas_id = central_aas_id
        self.stations_semantic_id = stations_semantic_id
        self.endpoint_resolver = endpoint_resolver
        self.include_central_module = include_central_module
        self.parser = StationsParser()

    async def discover(self) -> DiscoverySnapshot:
        assignments = await self._read_assignments()
        assignment_by_aas = {
            assignment.module_aas_id: assignment
            for assignment in assignments
            if assignment.module_aas_id
        }
        aas_ids: list[str] = []
        if self.include_central_module:
            aas_ids.append(self.central_aas_id)
        for assignment in assignments:
            if assignment.module_aas_id and assignment.module_aas_id not in aas_ids:
                aas_ids.append(assignment.module_aas_id)

        modules: list[DiscoveredModule] = []
        warnings: list[str] = []
        for aas_id in aas_ids:
            try:
                endpoint = await self.endpoint_resolver.resolve(aas_id)
            except Exception as exc:
                warnings.append(
                    f"Could not resolve OPC UA endpoint for AAS {aas_id!r}: {exc}"
                )
                continue
            assignment = assignment_by_aas.get(aas_id)
            modules.append(
                DiscoveredModule(
                    aas_id=aas_id,
                    aas_name=aas_id.rstrip("/").split("/")[-1],
                    opcua_endpoint=endpoint,
                    station_number=(assignment.station_number if assignment else None),
                    station_id_short=(
                        assignment.station_id_short if assignment else None
                    ),
                    module_name=(assignment.module_name if assignment else None),
                )
            )
        return DiscoverySnapshot(tuple(modules), tuple(warnings))

    async def _read_assignments(self) -> tuple[StationAssignment, ...]:
        for submodel_id in await self.repository.referenced_submodel_ids(
            self.central_aas_id
        ):
            submodel = await self.repository.get_submodel(submodel_id)
            if has_semantic_id(submodel, self.stations_semantic_id):
                return self.parser.parse(submodel)
        raise AasModelError(
            f"Central AAS has no Stations Submodel with semanticId "
            f"{self.stations_semantic_id!r}"
        )
