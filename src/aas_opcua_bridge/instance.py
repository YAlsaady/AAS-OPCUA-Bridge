"""Lifecycle of one independently reloadable AAS-to-OPC-UA bridge instance."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any

from .models import (
    DiscoveredModule,
    ModuleStatus,
    OperationalInterface,
    PropertyMapping,
)
from .opcua_runtime import OpcUaRuntime
from .operational_interface import (
    OperationalInterfaceLoader,
    update_invocation_delegations,
)
from .repository import BasyxRepository


logger = logging.getLogger(__name__)


class ModuleBridgeInstance:
    def __init__(
        self,
        *,
        module: DiscoveredModule,
        repository: BasyxRepository,
        loader: OperationalInterfaceLoader,
        bridge_public_url: str,
        reload_interval_seconds: float,
        opcua_reconnect_interval_seconds: float,
        runtime_class: type[OpcUaRuntime] = OpcUaRuntime,
    ) -> None:
        self.module = module
        self.repository = repository
        self.loader = loader
        self.bridge_public_url = bridge_public_url
        self.reload_interval_seconds = reload_interval_seconds
        self.opcua_reconnect_interval_seconds = opcua_reconnect_interval_seconds
        self.runtime_class = runtime_class

        self.interface: OperationalInterface | None = None
        self.runtime: OpcUaRuntime | None = None
        self.last_reload_error: str | None = None
        self.last_sync_error: str | None = None
        self._reload_task: asyncio.Task[None] | None = None
        self._reload_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        interface = await self.loader.load(self.module.aas_id)
        await self._update_invocation_delegations(interface)
        runtime = self.runtime_class(
            endpoint=self.module.opcua_endpoint,
            update_callback=self._update_property,
            reconnect_interval_seconds=self.opcua_reconnect_interval_seconds,
        )
        await runtime.start(interface)
        self.interface = interface
        self.runtime = runtime
        self.last_reload_error = None
        self.last_sync_error = None
        self._stop_event.clear()
        self._reload_task = asyncio.create_task(
            self._reload_loop(),
            name=f"mapping-reload-{self.module.aas_name}",
        )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._reload_task is not None:
            self._reload_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._reload_task
            self._reload_task = None
        if self.runtime is not None:
            await self.runtime.stop()
            self.runtime = None

    async def reload(self, *, force: bool = False) -> bool:
        """Load and atomically activate a changed OperationalInterface."""

        async with self._reload_lock:
            activated = False
            try:
                candidate = await self.loader.load(self.module.aas_id)
                if (
                    not force
                    and self.interface is not None
                    and candidate.fingerprint == self.interface.fingerprint
                ):
                    await self._update_invocation_delegations(candidate)
                    self.last_reload_error = None
                    return False
                if self.runtime is None:
                    raise RuntimeError("OPC UA runtime is not initialized")
                await self.runtime.activate_interface(candidate)
                self.interface = candidate
                activated = True
                await self._update_invocation_delegations(candidate)
                self.last_reload_error = None
                logger.info(
                    "Activated OperationalInterface %s for %s",
                    candidate.fingerprint[:12],
                    self.module.aas_name,
                )
                return True
            except Exception as exc:
                self.last_reload_error = str(exc)
                logger.warning(
                    "OperationalInterface reload failed for %s: %s",
                    self.module.aas_name,
                    exc,
                )
                return activated

    async def invoke(
        self,
        operation_path: str,
        input_values: dict[str, Any],
    ) -> tuple[Any, OperationalInterface]:
        runtime = self.runtime
        if runtime is None or self.interface is None:
            raise RuntimeError("Module bridge is not initialized")
        return await runtime.invoke(operation_path, input_values)

    def status(self) -> ModuleStatus:
        runtime = self.runtime
        interface = self.interface
        return ModuleStatus(
            aas_id=self.module.aas_id,
            aas_name=self.module.aas_name,
            opcua_endpoint=self.module.opcua_endpoint,
            station_number=self.module.station_number,
            mapping_fingerprint=(interface.fingerprint if interface else None),
            opcua_connected=(runtime.is_connected if runtime else False),
            last_connection_error=(
                runtime.last_connection_error if runtime else None
            ),
            last_reload_error=self.last_reload_error,
            last_sync_error=self.last_sync_error,
            mapping_warnings=list(interface.warnings if interface else ()),
        )

    async def _update_property(
        self,
        interface: OperationalInterface,
        mapping: PropertyMapping,
        value: Any,
    ) -> None:
        try:
            await self.repository.patch_property_value(
                interface.submodel_id,
                mapping.aas_id_short_path,
                value,
            )
        except Exception as exc:
            self.last_sync_error = str(exc)
            raise
        else:
            self.last_sync_error = None

    async def _update_invocation_delegations(
        self,
        interface: OperationalInterface,
    ) -> None:
        await update_invocation_delegations(
            repository=self.repository,
            interface=interface,
            aas_name=self.module.aas_name,
            bridge_public_url=self.bridge_public_url,
        )

    async def _reload_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.reload_interval_seconds,
                )
            except asyncio.TimeoutError:
                await self.reload()
