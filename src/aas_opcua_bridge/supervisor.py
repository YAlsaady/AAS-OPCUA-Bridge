"""Supervisor that reconciles one bridge instance per discovered AAS."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress

from .errors import ModuleNotFoundError
from .instance import ModuleBridgeInstance
from .models import DiscoveredModule, DiscoverySnapshot
from .topology import CentralTopologyProvider


logger = logging.getLogger(__name__)

InstanceFactory = Callable[[DiscoveredModule], ModuleBridgeInstance]


class BridgeSupervisor:
    def __init__(
        self,
        *,
        topology_provider: CentralTopologyProvider,
        instance_factory: InstanceFactory,
        discovery_interval_seconds: float,
    ) -> None:
        self.topology_provider = topology_provider
        self.instance_factory = instance_factory
        self.discovery_interval_seconds = discovery_interval_seconds
        self._instances: dict[str, ModuleBridgeInstance] = {}
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._lock = asyncio.Lock()
        self.discovery_warnings: list[str] = []
        self.last_discovery_error: str | None = None
        self.instance_start_errors: dict[str, str] = {}

    async def start(self) -> None:
        await self.discover_now()
        self._stop_event.clear()
        self._task = asyncio.create_task(
            self._discovery_loop(),
            name="module-discovery",
        )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        async with self._lock:
            instances = list(self._instances.values())
            self._instances.clear()
        await asyncio.gather(
            *(instance.stop() for instance in instances),
            return_exceptions=True,
        )

    async def discover_now(self) -> None:
        try:
            snapshot = await self.topology_provider.discover()
        except Exception as exc:
            self.last_discovery_error = str(exc)
            logger.exception("Module discovery failed")
            return
        self.last_discovery_error = None
        self.discovery_warnings = list(snapshot.warnings)
        await self._reconcile(snapshot)

    async def reload_module(self, aas_name: str, *, force: bool = True) -> bool:
        instance = self.get(aas_name)
        return await instance.reload(force=force)

    def get(self, aas_name: str) -> ModuleBridgeInstance:
        for instance in self._instances.values():
            if instance.module.aas_name == aas_name:
                return instance
        raise ModuleNotFoundError(f"Unknown AAS module {aas_name!r}")

    def instances(self) -> list[ModuleBridgeInstance]:
        return list(self._instances.values())

    async def _reconcile(self, snapshot: DiscoverySnapshot) -> None:
        desired = snapshot.by_aas_id()
        async with self._lock:
            existing_ids = set(self._instances)
            desired_ids = set(desired)

            for aas_id in existing_ids - desired_ids:
                instance = self._instances.pop(aas_id)
                await instance.stop()
                self.instance_start_errors.pop(aas_id, None)

            for aas_id in existing_ids & desired_ids:
                instance = self._instances[aas_id]
                if instance.module != desired[aas_id]:
                    await instance.stop()
                    replacement = self.instance_factory(desired[aas_id])
                    if await self._start_instance(replacement):
                        self._instances[aas_id] = replacement
                    else:
                        self._instances.pop(aas_id, None)

            for aas_id in desired_ids - existing_ids:
                instance = self.instance_factory(desired[aas_id])
                if await self._start_instance(instance):
                    self._instances[aas_id] = instance

    async def _start_instance(self, instance: ModuleBridgeInstance) -> bool:
        try:
            await instance.start()
            self.instance_start_errors.pop(instance.module.aas_id, None)
            return True
        except Exception as exc:
            self.instance_start_errors[instance.module.aas_id] = str(exc)
            logger.exception(
                "Could not start bridge instance for %s",
                instance.module.aas_id,
            )
            with suppress(Exception):
                await instance.stop()
            return False

    async def _discovery_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.discovery_interval_seconds,
                )
            except asyncio.TimeoutError:
                await self.discover_now()
