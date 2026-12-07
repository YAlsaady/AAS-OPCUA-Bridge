"""FastAPI application and AAS Operation invocation endpoints."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Body, FastAPI, HTTPException

from .config import BridgeConfig
from .errors import MappingError, ModuleNotFoundError, OpcUaRuntimeError
from .instance import ModuleBridgeInstance
from .models import OperationMapping
from .operational_interface import OperationalInterfaceLoader
from .repository import BasyxRepository
from .supervisor import BridgeSupervisor
from .topology import (
    CentralTopologyProvider,
    OpcUaEndpointResolver,
)


def parse_input_arguments(payload: Any) -> dict[str, Any]:
    if payload is None:
        variables: Any = []
    elif isinstance(payload, list):
        variables = payload
    elif isinstance(payload, dict):
        variables = payload.get("inputArguments", [])
    else:
        raise ValueError(
            "Invocation body must be an OperationVariable array or an object "
            "containing inputArguments"
        )
    if not isinstance(variables, list):
        raise ValueError("inputArguments must be an array")
    result: dict[str, Any] = {}
    for variable in variables:
        if not isinstance(variable, dict) or not isinstance(variable.get("value"), dict):
            raise ValueError(
                "Each input argument must be an OperationVariable with a value object"
            )
        value_element = variable["value"]
        name = value_element.get("idShort")
        if not name:
            raise ValueError("Input argument has no idShort")
        name = str(name)
        if name in result:
            raise ValueError(f"Input argument {name!r} occurs more than once")
        result[name] = value_element.get("value")
    return result


def _aas_value(value: Any) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return ""
    return str(value)


def build_output_arguments(
    operation: OperationMapping,
    result: Any,
) -> list[dict[str, Any]]:
    expected = len(operation.output_arguments)
    if expected == 0:
        values: list[Any] = []
    elif expected == 1:
        values = [result]
    elif isinstance(result, (list, tuple)) and len(result) == expected:
        values = list(result)
    else:
        raise ValueError(
            f"Operation {operation.aas_id_short_path!r} expects {expected} "
            "output values"
        )
    return [
        {
            "value": {
                "idShort": definition.name,
                "modelType": "Property",
                "valueType": definition.value_type or "xs:string",
                "value": _aas_value(value),
            }
        }
        for definition, value in zip(operation.output_arguments, values)
    ]


def create_app(
    config: BridgeConfig | None = None,
    *,
    repository: BasyxRepository | None = None,
    topology_provider: CentralTopologyProvider | None = None,
) -> FastAPI:
    config = config or BridgeConfig.from_environment()
    owns_repository = repository is None
    repository = repository or BasyxRepository(
        aas_repository_url=config.aas_repository_url,
        submodel_repository_url=config.submodel_repository_url,
    )
    loader = OperationalInterfaceLoader(
        repository,
        config.operational_interface_semantic_id,
    )
    topology_provider = topology_provider or CentralTopologyProvider(
        repository=repository,
        central_aas_id=config.central_aas_id,
        stations_semantic_id=config.stations_semantic_id,
        endpoint_resolver=OpcUaEndpointResolver(
            repository,
            config.opcua_endpoint_semantic_id,
        ),
    )

    def instance_factory(module) -> ModuleBridgeInstance:
        return ModuleBridgeInstance(
            module=module,
            repository=repository,
            loader=loader,
            bridge_public_url=config.bridge_public_url,
            reload_interval_seconds=(
                config.operational_interface_check_interval_seconds
            ),
            opcua_reconnect_interval_seconds=(
                config.opcua_reconnect_interval_seconds
            ),
        )

    supervisor = BridgeSupervisor(
        topology_provider=topology_provider,
        instance_factory=instance_factory,
        discovery_interval_seconds=config.discovery_interval_seconds,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await supervisor.start()
        try:
            yield
        finally:
            await supervisor.stop()
            if owns_repository:
                await repository.close()

    app = FastAPI(
        title="Digital Factory AAS OPC UA Bridge",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.supervisor = supervisor
    app.state.repository = repository
    app.state.config = config

    @app.get("/health")
    async def health() -> dict[str, Any]:
        statuses = [instance.status() for instance in supervisor.instances()]
        degraded = (
            bool(supervisor.last_discovery_error)
            or bool(supervisor.instance_start_errors)
            or any(
                not status.opcua_connected
                or status.last_reload_error
                or status.last_sync_error
                for status in statuses
            )
        )
        return {
            "status": "degraded" if degraded else "running",
            "module_count": len(statuses),
            "last_discovery_error": supervisor.last_discovery_error,
            "discovery_warnings": supervisor.discovery_warnings,
            "instance_start_errors": supervisor.instance_start_errors,
        }

    @app.get("/health/modules")
    async def module_health() -> list[dict[str, Any]]:
        return [
            instance.status().to_dict()
            for instance in supervisor.instances()
        ]

    @app.post("/admin/discovery/run")
    async def run_discovery() -> dict[str, Any]:
        await supervisor.discover_now()
        return await health()

    @app.post("/admin/modules/{aas_name}/reload")
    async def reload_module(aas_name: str) -> dict[str, Any]:
        try:
            activated = await supervisor.reload_module(aas_name)
            status = supervisor.get(aas_name).status()
        except ModuleNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "activated": activated,
            "module": status.to_dict(),
        }

    @app.post("/aas/{aas_name}/operations/{operation_path:path}/invoke")
    async def invoke_operation(
        aas_name: str,
        operation_path: str,
        payload: Any = Body(default=None),
    ) -> list[dict[str, Any]]:
        try:
            instance = supervisor.get(aas_name)
        except ModuleNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        interface = instance.interface
        if interface is None:
            raise HTTPException(status_code=503, detail="Mapping is not active")
        try:
            operation = interface.operation(operation_path)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown Operation {operation_path!r}",
            ) from exc
        try:
            input_values = parse_input_arguments(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            result, active_interface = await instance.invoke(
                operation_path,
                input_values,
            )
            active_operation = active_interface.operation(operation_path)
            return build_output_arguments(active_operation, result)
        except (MappingError, OpcUaRuntimeError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Operation {operation_path!r} failed: {exc}",
            ) from exc

    return app
