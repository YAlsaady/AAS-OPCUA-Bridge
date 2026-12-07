# AAS–OPC UA Bridge

Runtime bridge between the Asset Administration Shells (AAS) and the OPC UA
servers of the **Digital Factory** at the University of Applied Sciences
Emden/Leer, a modular Industry 4.0 research and teaching demonstrator.

The bridge connects the AAS of every factory module, stored in an Eclipse
BaSyx AAS repository, to the module's OPC UA server. It forwards AAS
Operation invocations to OPC UA Methods and mirrors OPC UA Variables into AAS
Properties. Which modules exist and how they are mapped is read from the AAS
models; the bridge code contains no module addresses or NodeIds.

## Features

- **Discovery** of the modules from the Central Module's `Stations` Submodel,
  repeated periodically
- **One isolated bridge instance per AAS**, each with its own OPC UA
  connection: a failing module does not affect the others
- **Explicit mapping** through `NODE_OPCUA` / `NODE_OPCUA_OBJECT` qualifiers
  in the module's `OperationalInterface` Submodel
- **Operation invocation:** the bridge sets each Operation's
  `invocationDelegation` qualifier to its own HTTP endpoint and calls the
  mapped OPC UA Method
- **State mirroring:** subscribed OPC UA Variables are written into the
  mapped AAS Properties
- **Hot reload:** a changed mapping is validated against the OPC UA server and
  activated without a restart; an invalid mapping leaves the active one in
  place
- **Health API** per module and a **read-only configuration check**
- **Docker and Compose** configuration

## Architecture

```text
Command:  OES ─► BaSyx AAS Operation ─► invocationDelegation ─► bridge HTTP API ─► OPC UA Method ─► module
State:    module ─► OPC UA Variable ─► bridge subscription ─► AAS Property (BaSyx)
```

```text
                  ┌──────────────────────────────────────────────┐
                  │              aas-opcua-bridge                │
 BaSyx AAS and    │  CentralTopologyProvider ─► BridgeSupervisor │
 Submodel  ◄─────►│                                │             │
 repositories     │        ModuleBridgeInstance (one per AAS)    │
                  │        mapping loader · OPC UA runtime       │
                  │                    HTTP API (FastAPI)        │
                  └────────────────────────┬─────────────────────┘
                                           │ OPC UA
                        ┌──────────────────┼──────────────────┐
                        ▼                  ▼                  ▼
                 Central Module     Laser, Delta Robot,   further modules
                 OPC UA server      3D printing servers
```

### Discovery

`CentralTopologyProvider` reads only the Central AAS's `Stations` Submodel
(selected by `STATIONS_SEMANTIC_ID`). Each `SubmodelElementCollection` in it
is a station with the Properties `StationNumber`, `ModuleName` and
`ModuleAasId`. The bridge serves the Central AAS itself and every AAS named
in a `ModuleAasId`.

For each AAS, the OPC UA endpoint is the first Property with the semanticId
`OPCUA_ENDPOINT_SEMANTIC_ID` (the `EndpointUri` of the UA Server Datasheet) in
any of its Submodels; it must start with `opc.tcp://`. The module's name in
the HTTP API is the last path segment of its AAS identifier.

`BridgeSupervisor` repeats the discovery every `DISCOVERY_INTERVAL_SECONDS`.
Adding, removing or moving a module, or changing its endpoint, starts, stops
or replaces only that module's instance.

### Mapping

The `OperationalInterface` Submodel (selected by
`OPERATIONAL_INTERFACE_SEMANTIC_ID`) declares every mapping. The bridge does
not infer anything from the OPC UA information model.

| AAS element | Qualifiers | Mapped to |
| --- | --- | --- |
| `Property` | `NODE_OPCUA` | OPC UA Variable, subscribed |
| `SubmodelElementList` of Properties | `NODE_OPCUA` | OPC UA array Variable, subscribed |
| `Operation` | `NODE_OPCUA_OBJECT`, `NODE_OPCUA` | OPC UA Object and Method |
| `SubmodelElementCollection` | — | Searched recursively |

Qualifier values are OPC UA NodeId strings, for example `ns=2;s=IsBusy`. The
input and output variables of an Operation define the argument names, their
order and their types (`xs:boolean`, integer types, `xs:float` /
`xs:double` / `xs:decimal`, `xs:string`). Elements without the required
qualifiers are ignored and listed as mapping warnings.

Every `OPERATIONAL_INTERFACE_CHECK_INTERVAL_SECONDS` each instance reads its
`OperationalInterface` again. A changed mapping is parsed, its NodeIds and the
remote NodeClasses are validated, and a new subscription is prepared before
it replaces the active one. If validation fails, the active mapping stays and
the error is reported in the health API. Missing or edited
`invocationDelegation` URLs are repaired in the same check.

## Repository layout

| Path | Contents |
| --- | --- |
| [`src/aas_opcua_bridge/topology.py`](src/aas_opcua_bridge/topology.py) | `Stations` parsing, endpoint resolution, `CentralTopologyProvider` |
| [`src/aas_opcua_bridge/supervisor.py`](src/aas_opcua_bridge/supervisor.py) | `BridgeSupervisor`: one instance per discovered AAS |
| [`src/aas_opcua_bridge/instance.py`](src/aas_opcua_bridge/instance.py) | `ModuleBridgeInstance`: mapping reload, invocation, Property updates |
| [`src/aas_opcua_bridge/operational_interface.py`](src/aas_opcua_bridge/operational_interface.py) | `OperationalInterface` parser, `invocationDelegation` updates |
| [`src/aas_opcua_bridge/opcua_runtime.py`](src/aas_opcua_bridge/opcua_runtime.py) | OPC UA connection, subscriptions, Method calls |
| [`src/aas_opcua_bridge/repository.py`](src/aas_opcua_bridge/repository.py) | BaSyx AAS and Submodel repository client |
| [`src/aas_opcua_bridge/api.py`](src/aas_opcua_bridge/api.py) | HTTP API (FastAPI) |
| [`src/aas_opcua_bridge/diagnostics.py`](src/aas_opcua_bridge/diagnostics.py) | Read-only configuration check |
| [`src/aas_opcua_bridge/config.py`](src/aas_opcua_bridge/config.py) | Configuration from environment variables |
| [`Dockerfile`](Dockerfile), [`compose.yaml`](compose.yaml), [`compose.dev.yaml`](compose.dev.yaml) | Container build and Compose files |
| [`.env.example`](.env.example) | Configuration template |

## Installation

Python 3.11 or later is required:

```bash
python -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e .
```

The bridge requires `asyncua>=2.1,<3`.

## Configuration

The bridge reads environment variables; `--env-file` loads them from a file
(variables already set in the environment take precedence). Copy
[`.env.example`](.env.example) to `.env` and adapt it. The example contains
the addresses of the laboratory network; check them against the current
deployment.

| Variable | Default | Purpose |
| --- | --- | --- |
| `BASYX_BASE_URL` | required | Base URL of the BaSyx AAS environment |
| `AAS_REPOSITORY_URL` | `BASYX_BASE_URL` | AAS repository, if separate |
| `SUBMODEL_REPOSITORY_URL` | `BASYX_BASE_URL` | Submodel repository, if separate |
| `BRIDGE_PUBLIC_URL` | required | URL at which BaSyx reaches the bridge; written into `invocationDelegation` |
| `CENTRAL_AAS_ID` | required | Identifier of the Central Module's AAS |
| `OPERATIONAL_INTERFACE_SEMANTIC_ID` | `https://digfab.hs-emden-leer.de/digitalfactory/semantic/submodels/OperationalInterface/1/0` | semanticId of the mapping Submodel |
| `STATIONS_SEMANTIC_ID` | `https://digfab.hs-emden-leer.de/digitalfactory/semantic/submodels/Stations/1/0` | semanticId of the `Stations` Submodel |
| `OPCUA_ENDPOINT_SEMANTIC_ID` | `https://admin-shell.io/idta/UAServerDatasheet/1/0/EndpointUri` | semanticId of the endpoint Property |
| `DISCOVERY_INTERVAL_SECONDS` | `30` | Interval of the module discovery |
| `OPERATIONAL_INTERFACE_CHECK_INTERVAL_SECONDS` | `10` | Interval of the mapping check |
| `OPCUA_RECONNECT_INTERVAL_SECONDS` | `5` | Delay before an OPC UA reconnect |
| `LOG_LEVEL` | `INFO` | Log level |

`BRIDGE_PUBLIC_URL` must be reachable from BaSyx; it is not the bind address.
Requests to BaSyx time out after 10 s and OPC UA requests after 4 s. An
invocation waits up to 10 s for the module's OPC UA connection.

## Usage

Check the configuration first. The check reads the topology, the endpoints
and the mappings from BaSyx and prints them. It does not connect to OPC UA
and writes nothing:

```bash
aas-opcua-bridge-check --env-file .env
```

Its output shows what is stored in BaSyx; it does not show whether the stored
endpoints and mappings match the running OPC UA servers.

Run the bridge directly (default bind address `127.0.0.1:8083`):

```bash
aas-opcua-bridge --env-file .env --host 0.0.0.0 --port 8083
aas-opcua-bridge --env-file .env --host 0.0.0.0 --port 8083 --reload   # development
```

Or run it in Docker. Compose publishes host port `8083`; the application
listens on container port `8000`:

```bash
docker compose up --build -d
docker compose logs -f bridge
```

For development, the override mounts `src/` read-only and enables reload;
rebuild only after changing `pyproject.toml` or the `Dockerfile`:

```bash
docker compose -f compose.yaml -f compose.dev.yaml up --build
```

A local BaSyx setup may also use host port 8083 (for its Submodel Registry);
choose another port if both run on the same host and adapt
`BRIDGE_PUBLIC_URL`.

**Starting the bridge writes to BaSyx.** It creates or corrects the
`invocationDelegation` qualifier of every mapped Operation and continuously
writes the subscribed OPC UA values into the mapped Properties. It calls no
OPC UA Method on its own.

## HTTP API

| Method and path | Purpose |
| --- | --- |
| `GET /health` | Overall state: `running` or `degraded`, discovery and start errors |
| `GET /health/modules` | Per module: endpoint, connection, mapping fingerprint, reload and sync errors, mapping warnings |
| `POST /admin/discovery/run` | Run the discovery now |
| `POST /admin/modules/{aas_name}/reload` | Validate and reload one module's mapping |
| `POST /aas/{aas_name}/operations/{idShortPath}/invoke` | Invoke a mapped Operation; target of `invocationDelegation` |
| `GET /docs` | OpenAPI user interface |

`/health` always answers HTTP 200; check its `status` field and use
`/health/modules` for details.

The invoke endpoint accepts the input arguments as an array of
OperationVariables or as an object with `inputArguments`, and returns the
output arguments as OperationVariables. It answers HTTP 404 for an unknown
module or Operation, 400 for an invalid request body, 503 if the mapping is
not active, the arguments do not match the mapping or the module is not
reachable, and 502 for other failures.

## Safety

Invoking an Operation calls the OPC UA Method of a real machine: it can move
the Delta Robot, start the laser, or heat and move the 3D printer. Before
invoking an Operation of a physical module, make sure its work area and
safety conditions have been checked.

The HTTP API has no authentication and no transport encryption, and the OPC
UA connections use no security policy. Run the bridge only in the isolated
laboratory network or behind an authenticated reverse proxy; never expose the
invoke or admin endpoints to an untrusted network.

## License

[MIT](LICENSE)
