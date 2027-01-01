"""FSAPI client for Urbanears Connected speakers.

The protocol code lives in the `urbanears-connected` library on PyPI, shared with
its command line and MCP server, so fixes land in one place.
"""

from urbanears_connected.fsapi import (
    FsApiAuthError,
    FsApiConnectionError,
    FsApiError,
    FsValue,
    NavItem,
    UrbanearsApi,
    estimate_rssi_dbm,
    validate_local_host,
)

__all__ = [
    "FsApiAuthError",
    "FsApiConnectionError",
    "FsApiError",
    "FsValue",
    "NavItem",
    "UrbanearsApi",
    "estimate_rssi_dbm",
    "validate_local_host",
]
