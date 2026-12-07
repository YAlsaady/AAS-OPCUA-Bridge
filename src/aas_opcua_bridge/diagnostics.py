"""Read-only validation of BaSyx discovery and OperationalInterface parsing."""

from __future__ import annotations

import argparse
import asyncio
import json

from .config import BridgeConfig, load_env_file
from .errors import BridgeError
from .operational_interface import OperationalInterfaceLoader
from .repository import BasyxRepository
from .topology import CentralTopologyProvider, OpcUaEndpointResolver


async def inspect(config: BridgeConfig) -> dict[str, object]:
    repository = BasyxRepository(
        aas_repository_url=config.aas_repository_url,
        submodel_repository_url=config.submodel_repository_url,
    )
    try:
        topology = CentralTopologyProvider(
            repository=repository,
            central_aas_id=config.central_aas_id,
            stations_semantic_id=config.stations_semantic_id,
            endpoint_resolver=OpcUaEndpointResolver(
                repository,
                config.opcua_endpoint_semantic_id,
            ),
        )
        loader = OperationalInterfaceLoader(
            repository,
            config.operational_interface_semantic_id,
        )
        snapshot = await topology.discover()
        modules: list[dict[str, object]] = []
        for module in snapshot.modules:
            entry: dict[str, object] = {
                "aas_id": module.aas_id,
                "aas_name": module.aas_name,
                "station_number": module.station_number,
                "opcua_endpoint": module.opcua_endpoint,
            }
            try:
                interface = await loader.load(module.aas_id)
            except Exception as exc:
                entry["mapping_error"] = str(exc)
            else:
                entry.update(
                    {
                        "property_count": len(interface.properties),
                        "operation_count": len(interface.operations),
                        "mapping_fingerprint": interface.fingerprint,
                        "mapping_warnings": list(interface.warnings),
                    }
                )
            modules.append(entry)
        return {
            "basyx_url": config.aas_repository_url,
            "central_aas_id": config.central_aas_id,
            "discovery_warnings": list(snapshot.warnings),
            "modules": modules,
        }
    finally:
        await repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only bridge configuration check")
    parser.add_argument("--env-file", default=".env")
    args = parser.parse_args()
    try:
        load_env_file(args.env_file)
        result = asyncio.run(inspect(BridgeConfig.from_environment()))
    except BridgeError as exc:
        parser.exit(status=1, message=f"error: {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
