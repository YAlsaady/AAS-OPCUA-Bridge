"""Minimal asynchronous client for the BaSyx AAS repositories."""

from __future__ import annotations

import base64
from typing import Any
from urllib.parse import quote

import httpx

from .errors import RepositoryError


class BasyxRepository:
    def __init__(
        self,
        *,
        aas_repository_url: str,
        submodel_repository_url: str,
        request_timeout_seconds: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.aas_repository_url = aas_repository_url.rstrip("/")
        self.submodel_repository_url = submodel_repository_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=request_timeout_seconds)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def get_shell(self, aas_id: str) -> dict[str, Any]:
        return await self._get_json(
            f"{self.aas_repository_url}/shells/{self.encode_identifier(aas_id)}"
        )

    async def get_submodel(self, submodel_id: str) -> dict[str, Any]:
        return await self._get_json(
            f"{self.submodel_repository_url}/submodels/"
            f"{self.encode_identifier(submodel_id)}"
        )

    async def get_submodel_element(
        self,
        submodel_id: str,
        id_short_path: str,
    ) -> dict[str, Any]:
        return await self._get_json(
            self._element_url(submodel_id, id_short_path)
        )

    async def put_submodel_element(
        self,
        submodel_id: str,
        id_short_path: str,
        payload: dict[str, Any],
    ) -> None:
        await self._request(
            "PUT",
            self._element_url(submodel_id, id_short_path),
            json=payload,
        )

    async def patch_property_value(
        self,
        submodel_id: str,
        id_short_path: str,
        value: Any,
    ) -> None:
        aas_value = self._serialize_aas_value(value)
        await self._request(
            "PATCH",
            f"{self._element_url(submodel_id, id_short_path)}/$value",
            json=aas_value,
        )

    @classmethod
    def _serialize_aas_value(cls, value: Any) -> Any:
        """Convert scalar or list values to BaSyx value-only JSON."""

        if isinstance(value, (list, tuple)):
            return [cls._serialize_aas_value(item) for item in value]
        if value is True:
            return "true"
        if value is False:
            return "false"
        if value is None:
            return ""
        return str(value)

    async def referenced_submodel_ids(self, aas_id: str) -> list[str]:
        shell = await self.get_shell(aas_id)
        result: list[str] = []
        for reference in shell.get("submodels") or []:
            if not isinstance(reference, dict):
                continue
            for key in reference.get("keys") or []:
                if not isinstance(key, dict) or key.get("type") != "Submodel":
                    continue
                value = key.get("value")
                if isinstance(value, str) and value.strip():
                    result.append(value.strip())
                    break
        return result

    def _element_url(self, submodel_id: str, id_short_path: str) -> str:
        encoded_path = quote(id_short_path, safe=".")
        return (
            f"{self.submodel_repository_url}/submodels/"
            f"{self.encode_identifier(submodel_id)}/submodel-elements/"
            f"{encoded_path}"
        )

    async def _get_json(self, url: str) -> dict[str, Any]:
        response = await self._request("GET", url)
        try:
            payload = response.json()
        except ValueError as exc:
            raise RepositoryError(f"BaSyx returned invalid JSON from {url}") from exc
        if not isinstance(payload, dict):
            raise RepositoryError(f"Expected a JSON object from {url}")
        return payload

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._client.request(method, url, **kwargs)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            raise RepositoryError(
                f"BaSyx returned HTTP {exc.response.status_code} for {method} {url}: "
                f"{exc.response.text}"
            ) from exc
        except httpx.RequestError as exc:
            raise RepositoryError(f"Could not reach BaSyx at {url}: {exc}") from exc

    @staticmethod
    def encode_identifier(value: str) -> str:
        return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")
