"""Independent OPC UA connection, subscription, and invocation per AAS."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from asyncua import Client, Node, ua

from .errors import MappingError, OpcUaRuntimeError
from .models import OperationalInterface, OperationArgument, PropertyMapping


logger = logging.getLogger(__name__)

PropertyUpdateCallback = Callable[
    [OperationalInterface, PropertyMapping, Any],
    Awaitable[None],
]


class PropertySubscriptionHandler:
    def __init__(
        self,
        interface: OperationalInterface,
        properties_by_node: dict[str, tuple[PropertyMapping, ...]],
        update_callback: PropertyUpdateCallback,
    ) -> None:
        self.interface = interface
        self.properties_by_node = properties_by_node
        self.update_callback = update_callback

    async def datachange_notification(
        self,
        node: Node,
        value: Any,
        data: Any,
    ) -> None:
        for mapping in self.properties_by_node.get(
            node.nodeid.to_string(),
            (),
        ):
            try:
                await self.update_callback(self.interface, mapping, value)
            except Exception:
                logger.exception(
                    "Could not mirror OPC UA node %s to AAS Property %s",
                    node.nodeid,
                    mapping.aas_id_short_path,
                )


class OpcUaRuntime:
    def __init__(
        self,
        *,
        endpoint: str,
        update_callback: PropertyUpdateCallback,
        reconnect_interval_seconds: float = 5.0,
        health_check_interval_seconds: float = 2.0,
        request_timeout_seconds: float = 4.0,
        subscription_interval_ms: float = 250.0,
        sampling_interval_ms: float = 100.0,
    ) -> None:
        self.endpoint = endpoint
        self.update_callback = update_callback
        self.reconnect_interval_seconds = reconnect_interval_seconds
        self.health_check_interval_seconds = health_check_interval_seconds
        self.request_timeout_seconds = request_timeout_seconds
        self.subscription_interval_ms = subscription_interval_ms
        self.sampling_interval_ms = sampling_interval_ms

        self._interface: OperationalInterface | None = None
        self._client: Client | None = None
        self._subscription: Any = None
        self._connection_task: asyncio.Task[None] | None = None
        self._connected_event = asyncio.Event()
        self._reconnect_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._state_lock = asyncio.Lock()
        self.last_connection_error: str | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected_event.is_set()

    @property
    def interface(self) -> OperationalInterface | None:
        return self._interface

    async def start(self, interface: OperationalInterface) -> None:
        if self._connection_task is not None:
            return
        self._validate_node_ids(interface)
        self._interface = interface
        self._stop_event.clear()
        self._reconnect_event.clear()
        self._connection_task = asyncio.create_task(
            self._connection_loop(),
            name=f"opcua-{self.endpoint}",
        )

    async def stop(self) -> None:
        self._stop_event.set()
        self._reconnect_event.set()
        self._connected_event.clear()
        if self._connection_task is not None:
            self._connection_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._connection_task
            self._connection_task = None
        async with self._state_lock:
            subscription = self._subscription
            client = self._client
            self._subscription = None
            self._client = None
        await self._delete_subscription(subscription)
        await self._disconnect(client)

    async def activate_interface(self, interface: OperationalInterface) -> None:
        """Validate and atomically replace a mapping while keeping the old one on failure."""

        self._validate_node_ids(interface)
        async with self._state_lock:
            client = self._client
            if client is None:
                raise OpcUaRuntimeError(
                    "Cannot live-validate a changed OperationalInterface while "
                    "the OPC UA server is disconnected"
                )
            new_subscription = await self._prepare_mapping(client, interface)
            old_subscription = self._subscription
            self._interface = interface
            self._subscription = new_subscription
        await self._delete_subscription(old_subscription)

    async def invoke(
        self,
        operation_path: str,
        input_values: dict[str, Any],
        *,
        connection_timeout_seconds: float = 10.0,
    ) -> tuple[Any, OperationalInterface]:
        try:
            await asyncio.wait_for(
                self._connected_event.wait(),
                timeout=connection_timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise OpcUaRuntimeError(
                f"OPC UA endpoint {self.endpoint!r} is not connected"
            ) from exc

        async with self._state_lock:
            interface = self._interface
            client = self._client
            if interface is None or client is None:
                raise OpcUaRuntimeError(
                    f"OPC UA endpoint {self.endpoint!r} became unavailable"
                )
            try:
                operation = interface.operation(operation_path)
            except KeyError as exc:
                raise MappingError(
                    f"Operation {operation_path!r} is not in the active mapping"
                ) from exc
            arguments = self._prepare_arguments(
                operation.input_arguments,
                input_values,
            )
            object_node = client.get_node(operation.opcua_object_node)
            try:
                result = await object_node.call_method(
                    ua.NodeId.from_string(operation.opcua_method_node),
                    *arguments,
                )
            except Exception as exc:
                self.last_connection_error = str(exc)
                self._connected_event.clear()
                self._reconnect_event.set()
                raise OpcUaRuntimeError(
                    f"Could not invoke {operation_path!r}: {exc}"
                ) from exc
            return result, interface

    async def _connection_loop(self) -> None:
        while not self._stop_event.is_set():
            client = Client(
                self.endpoint,
                timeout=self.request_timeout_seconds,
            )
            subscription = None
            try:
                logger.info("Connecting to OPC UA endpoint %s", self.endpoint)
                await client.connect()
                async with self._state_lock:
                    if self._interface is None:
                        raise MappingError("No active OperationalInterface")
                    subscription = await self._prepare_mapping(
                        client,
                        self._interface,
                    )
                    self._client = client
                    self._subscription = subscription
                self.last_connection_error = None
                self._reconnect_event.clear()
                self._connected_event.set()
                logger.info("Connected to OPC UA endpoint %s", self.endpoint)
                await self._monitor_connection(client)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_connection_error = str(exc)
                logger.warning(
                    "OPC UA endpoint %s is unavailable: %s",
                    self.endpoint,
                    exc,
                )
            finally:
                self._connected_event.clear()
                async with self._state_lock:
                    active_subscription = subscription
                    if self._client is client:
                        active_subscription = self._subscription
                        self._client = None
                        self._subscription = None
                await self._delete_subscription(active_subscription)
                await self._disconnect(client)

            if self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.reconnect_interval_seconds,
                )
            except asyncio.TimeoutError:
                pass

    async def _monitor_connection(self, client: Client) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._reconnect_event.wait(),
                    timeout=self.health_check_interval_seconds,
                )
                if self._reconnect_event.is_set():
                    raise ConnectionError("OPC UA reconnect requested")
            except asyncio.TimeoutError:
                await client.check_connection()

    async def _prepare_mapping(
        self,
        client: Client,
        interface: OperationalInterface,
    ) -> Any:
        await self._validate_remote_nodes(client, interface)
        if not interface.properties:
            return None
        grouped: dict[str, list[PropertyMapping]] = {}
        for mapping in interface.properties:
            node_id = ua.NodeId.from_string(mapping.opcua_node).to_string()
            grouped.setdefault(node_id, []).append(mapping)
        handler = PropertySubscriptionHandler(
            interface,
            {key: tuple(value) for key, value in grouped.items()},
            self.update_callback,
        )
        subscription = await client.create_subscription(
            self.subscription_interval_ms,
            handler,
        )
        nodes = [client.get_node(node_id) for node_id in grouped]
        try:
            results = await subscription.subscribe_data_change(
                nodes,
                queuesize=1,
                sampling_interval=self.sampling_interval_ms,
            )
        except Exception:
            await self._delete_subscription(subscription)
            raise
        if not isinstance(results, list):
            results = [results]
        failures = [
            f"{node_id}: {result}"
            for node_id, result in zip(grouped, results)
            if isinstance(result, ua.StatusCode) and not result.is_good()
        ]
        if failures:
            await self._delete_subscription(subscription)
            raise MappingError(
                "Could not subscribe mapped OPC UA nodes: " + "; ".join(failures)
            )
        return subscription

    @staticmethod
    async def _validate_remote_nodes(
        client: Client,
        interface: OperationalInterface,
    ) -> None:
        for mapping in interface.properties:
            node_class = await client.get_node(mapping.opcua_node).read_node_class()
            if node_class != ua.NodeClass.Variable:
                raise MappingError(
                    f"{mapping.opcua_node!r} for {mapping.aas_id_short_path!r} "
                    f"is {node_class.name}, expected Variable"
                )
        for operation in interface.operations:
            object_class = await client.get_node(
                operation.opcua_object_node
            ).read_node_class()
            method_class = await client.get_node(
                operation.opcua_method_node
            ).read_node_class()
            if object_class != ua.NodeClass.Object:
                raise MappingError(
                    f"{operation.opcua_object_node!r} is not an OPC UA Object"
                )
            if method_class != ua.NodeClass.Method:
                raise MappingError(
                    f"{operation.opcua_method_node!r} is not an OPC UA Method"
                )

    @staticmethod
    def _validate_node_ids(interface: OperationalInterface) -> None:
        values = [mapping.opcua_node for mapping in interface.properties]
        for operation in interface.operations:
            values.extend(
                [operation.opcua_object_node, operation.opcua_method_node]
            )
        for value in values:
            try:
                ua.NodeId.from_string(value)
            except Exception as exc:
                raise MappingError(f"Invalid OPC UA NodeId {value!r}") from exc

    @classmethod
    def _prepare_arguments(
        cls,
        definitions: tuple[OperationArgument, ...],
        input_values: dict[str, Any],
    ) -> list[Any]:
        expected = {argument.name for argument in definitions}
        missing = [arg.name for arg in definitions if arg.name not in input_values]
        unexpected = [name for name in input_values if name not in expected]
        if missing:
            raise OpcUaRuntimeError(
                "Missing input arguments: " + ", ".join(missing)
            )
        if unexpected:
            raise OpcUaRuntimeError(
                "Unexpected input arguments: " + ", ".join(unexpected)
            )
        return [
            cls._convert_argument(argument, input_values[argument.name])
            for argument in definitions
        ]

    @staticmethod
    def _convert_argument(argument: OperationArgument, value: Any) -> Any:
        value_type = argument.value_type
        if value_type == "xs:boolean":
            if isinstance(value, bool):
                return value
            if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
                return value.strip().lower() == "true"
            raise OpcUaRuntimeError(f"{argument.name!r} requires a boolean")
        if value_type in {
            "xs:byte", "xs:short", "xs:int", "xs:integer", "xs:long",
            "xs:unsignedByte", "xs:unsignedShort", "xs:unsignedInt",
            "xs:unsignedLong",
        }:
            try:
                return int(value)
            except (TypeError, ValueError) as exc:
                raise OpcUaRuntimeError(
                    f"{argument.name!r} requires an integer"
                ) from exc
        if value_type in {"xs:float", "xs:double", "xs:decimal"}:
            try:
                return float(value)
            except (TypeError, ValueError) as exc:
                raise OpcUaRuntimeError(
                    f"{argument.name!r} requires a number"
                ) from exc
        if value_type == "xs:string":
            return str(value)
        return value

    @staticmethod
    async def _delete_subscription(subscription: Any) -> None:
        if subscription is not None:
            with suppress(Exception):
                await subscription.delete()

    @staticmethod
    async def _disconnect(client: Client | None) -> None:
        if client is not None:
            with suppress(Exception):
                await client.disconnect()
