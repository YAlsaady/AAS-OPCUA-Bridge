"""Loading, parsing, and updating AAS OperationalInterface Submodels."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import quote

from .errors import AasModelError, MappingError
from .models import (
    OperationalInterface,
    OperationArgument,
    OperationMapping,
    PropertyMapping,
)
from .repository import BasyxRepository


NODE_OPCUA = "NODE_OPCUA"
NODE_OPCUA_OBJECT = "NODE_OPCUA_OBJECT"
INVOCATION_DELEGATION = "invocationDelegation"


def reference_values(reference: Any) -> list[str]:
    if not isinstance(reference, dict):
        return []
    return [
        str(key["value"])
        for key in reference.get("keys") or []
        if isinstance(key, dict) and key.get("value") is not None
    ]


def has_semantic_id(element: dict[str, Any], semantic_id: str) -> bool:
    return semantic_id in reference_values(element.get("semanticId"))


def model_type(element: dict[str, Any]) -> str | None:
    value = element.get("modelType")
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and value.get("name") is not None:
        return str(value["name"])
    return None


class OperationalInterfaceParser:
    def __init__(self, submodel: dict[str, Any]) -> None:
        self.submodel = submodel
        submodel_id = submodel.get("id")
        if not isinstance(submodel_id, str) or not submodel_id:
            raise MappingError("OperationalInterface has no Submodel id")
        self.submodel_id = submodel_id
        self.submodel_id_short = str(
            submodel.get("idShort") or "OperationalInterface"
        )
        self.properties: list[PropertyMapping] = []
        self.operations: list[OperationMapping] = []
        self.warnings: list[str] = []

    def parse(self) -> OperationalInterface:
        self._walk(self.submodel.get("submodelElements") or [])
        self._validate_duplicates()
        if not self.properties and not self.operations:
            self.warnings.append(
                "OperationalInterface contains no mapped Properties or Operations"
            )
        return OperationalInterface(
            submodel_id=self.submodel_id,
            submodel_id_short=self.submodel_id_short,
            properties=tuple(self.properties),
            operations=tuple(self.operations),
            warnings=tuple(self.warnings),
        )

    def _walk(
        self,
        elements: Iterable[Any],
        parent_path: tuple[str, ...] = (),
    ) -> None:
        for element in elements:
            if not isinstance(element, dict):
                continue
            raw_id_short = element.get("idShort")
            if not raw_id_short:
                self.warnings.append(
                    f"Ignored {model_type(element) or 'element'} without idShort"
                )
                continue
            id_short = str(raw_id_short)
            current_path = (*parent_path, id_short)
            aas_path = ".".join(current_path)
            element_type = model_type(element)
            qualifiers = self._qualifiers(element, aas_path)

            if element_type == "SubmodelElementCollection":
                self._walk(element.get("value") or [], current_path)
                continue

            if element_type == "SubmodelElementList":
                opcua_node = qualifiers.get(NODE_OPCUA)
                if not opcua_node:
                    self._walk(element.get("value") or [], current_path)
                    continue
                if element.get("typeValueListElement") != "Property":
                    self.warnings.append(
                        f"Ignored SubmodelElementList {aas_path!r}: only lists "
                        "of Properties can be mapped"
                    )
                    continue
                self.properties.append(
                    PropertyMapping(
                        name=id_short,
                        aas_id_short_path=aas_path,
                        value_type=(
                            str(element["valueTypeListElement"])
                            if element.get("valueTypeListElement") is not None
                            else None
                        ),
                        opcua_node=opcua_node,
                        aas_element_type=element_type,
                    )
                )
                continue

            if element_type == "Property":
                opcua_node = qualifiers.get(NODE_OPCUA)
                if not opcua_node:
                    self.warnings.append(
                        f"Ignored Property {aas_path!r}: missing {NODE_OPCUA}"
                    )
                    continue
                self.properties.append(
                    PropertyMapping(
                        name=id_short,
                        aas_id_short_path=aas_path,
                        value_type=(
                            str(element["valueType"])
                            if element.get("valueType") is not None
                            else None
                        ),
                        opcua_node=opcua_node,
                        aas_element_type=element_type,
                    )
                )
                continue

            if element_type == "Operation":
                object_node = qualifiers.get(NODE_OPCUA_OBJECT)
                method_node = qualifiers.get(NODE_OPCUA)
                missing = [
                    name
                    for name, value in (
                        (NODE_OPCUA_OBJECT, object_node),
                        (NODE_OPCUA, method_node),
                    )
                    if not value
                ]
                if missing:
                    self.warnings.append(
                        f"Ignored Operation {aas_path!r}: missing "
                        f"{', '.join(missing)}"
                    )
                    continue
                self.operations.append(
                    OperationMapping(
                        name=id_short,
                        aas_id_short_path=aas_path,
                        opcua_object_node=str(object_node),
                        opcua_method_node=str(method_node),
                        input_arguments=self._arguments(
                            element.get("inputVariables")
                        ),
                        output_arguments=self._arguments(
                            element.get("outputVariables")
                        ),
                    )
                )

    @staticmethod
    def _qualifiers(element: dict[str, Any], path: str) -> dict[str, str]:
        result: dict[str, str] = {}
        for qualifier in element.get("qualifiers") or []:
            if not isinstance(qualifier, dict):
                continue
            qualifier_type = qualifier.get("type")
            value = qualifier.get("value")
            if not qualifier_type or value is None:
                continue
            qualifier_type = str(qualifier_type)
            if qualifier_type in result:
                raise MappingError(
                    f"Qualifier {qualifier_type!r} occurs more than once on {path!r}"
                )
            result[qualifier_type] = str(value)
        return result

    @staticmethod
    def _arguments(items: Any) -> tuple[OperationArgument, ...]:
        if not isinstance(items, list):
            return ()
        result: list[OperationArgument] = []
        for operation_variable in items:
            if not isinstance(operation_variable, dict):
                continue
            value = operation_variable.get("value")
            if not isinstance(value, dict) or not value.get("idShort"):
                continue
            result.append(
                OperationArgument(
                    name=str(value["idShort"]),
                    value_type=(
                        str(value["valueType"])
                        if value.get("valueType") is not None
                        else None
                    ),
                )
            )
        return tuple(result)

    def _validate_duplicates(self) -> None:
        property_paths = [item.aas_id_short_path for item in self.properties]
        operation_paths = [item.aas_id_short_path for item in self.operations]
        if len(property_paths) != len(set(property_paths)):
            raise MappingError("OperationalInterface contains duplicate Property paths")
        if len(operation_paths) != len(set(operation_paths)):
            raise MappingError("OperationalInterface contains duplicate Operation paths")


class OperationalInterfaceLoader:
    def __init__(
        self,
        repository: BasyxRepository,
        semantic_id: str,
    ) -> None:
        self.repository = repository
        self.semantic_id = semantic_id

    async def load(self, aas_id: str) -> OperationalInterface:
        submodel_ids = await self.repository.referenced_submodel_ids(aas_id)
        if not submodel_ids:
            raise AasModelError(f"AAS {aas_id!r} references no Submodels")
        for submodel_id in submodel_ids:
            submodel = await self.repository.get_submodel(submodel_id)
            if has_semantic_id(submodel, self.semantic_id):
                return OperationalInterfaceParser(submodel).parse()
        raise AasModelError(
            f"AAS {aas_id!r} has no OperationalInterface with semanticId "
            f"{self.semantic_id!r}"
        )


async def update_invocation_delegations(
    *,
    repository: BasyxRepository,
    interface: OperationalInterface,
    aas_name: str,
    bridge_public_url: str,
) -> None:
    encoded_name = quote(aas_name, safe="-._~")
    for operation in interface.operations:
        invocation_url = (
            f"{bridge_public_url.rstrip('/')}/aas/{encoded_name}/operations/"
            f"{quote(operation.aas_id_short_path, safe='.')}/invoke"
        )
        element = await repository.get_submodel_element(
            interface.submodel_id,
            operation.aas_id_short_path,
        )
        qualifiers = element.get("qualifiers")
        if qualifiers is None:
            qualifiers = []
            element["qualifiers"] = qualifiers
        if not isinstance(qualifiers, list):
            raise MappingError(
                f"Operation {operation.aas_id_short_path!r} has invalid qualifiers"
            )
        matching = [
            qualifier
            for qualifier in qualifiers
            if isinstance(qualifier, dict)
            and qualifier.get("type") == INVOCATION_DELEGATION
        ]
        if len(matching) > 1:
            raise MappingError(
                f"Operation {operation.aas_id_short_path!r} contains multiple "
                f"{INVOCATION_DELEGATION} qualifiers"
            )
        if matching:
            qualifier = matching[0]
            if (
                qualifier.get("value") == invocation_url
                and qualifier.get("valueType") == "xs:string"
            ):
                continue
            qualifier["value"] = invocation_url
            qualifier["valueType"] = "xs:string"
        else:
            qualifiers.append(
                {
                    "type": INVOCATION_DELEGATION,
                    "valueType": "xs:string",
                    "value": invocation_url,
                }
            )
        await repository.put_submodel_element(
            interface.submodel_id,
            operation.aas_id_short_path,
            element,
        )
