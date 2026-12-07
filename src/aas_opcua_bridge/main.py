"""Command-line entry point for direct and container execution."""

from __future__ import annotations

import argparse
import logging
import os

import uvicorn

from .api import create_app
from .config import BridgeConfig, load_env_file


def create_app_from_environment():
    return create_app(BridgeConfig.from_environment())


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Digital Factory AAS OPC UA Bridge")
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8083)
    parser.add_argument("--reload", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = _arguments()
    if args.env_file:
        load_env_file(args.env_file)
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.reload:
        uvicorn.run(
            "aas_opcua_bridge.main:create_app_from_environment",
            factory=True,
            host=args.host,
            port=args.port,
            reload=True,
            reload_dirs=["src"],
        )
    else:
        uvicorn.run(
            create_app_from_environment(),
            host=args.host,
            port=args.port,
        )
