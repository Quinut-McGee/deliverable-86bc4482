"""Shared pytest fixtures for the near-deploy-plugin test suite."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Generator
from unittest.mock import MagicMock, patch

import pytest

from near_deploy.config import NetworkConfig, Network, get_network_config
from near_deploy.deployer import ContractDeployer
from near_deploy.gas_estimator import GasEstimator
from near_deploy.plugin import NearDeployPlugin


# ---------------------------------------------------------------------------
# Constants used across tests
# ---------------------------------------------------------------------------

TESTNET_ACCOUNT_ID = "test-deployer.testnet"
TESTNET_PRIVATE_KEY = "ed25519:3D4YudUQRE39Lc4JHghuB5WM8kbgDDa34mnrEP5DdTApVH81af7e2dWgNPEaiQfdJnZq1CNPp5im4Rg5b733oiMP"

#: Minimal valid WASM binary (magic header + version 1, no sections).
MINIMAL_WASM = b"\x00asm\x01\x00\x00\x00"


# ---------------------------------------------------------------------------
# Configuration fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def testnet_config() -> NetworkConfig:
    """Return a ``NetworkConfig`` for testnet."""
    return get_network_config("testnet")


@pytest.fixture
def mainnet_config() -> NetworkConfig:
    """Return a ``NetworkConfig`` for mainnet."""
    return get_network_config("mainnet")


# ---------------------------------------------------------------------------
# WASM file fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def minimal_wasm_path(tmp_path: Path) -> Path:
    """Write a minimal valid WASM file and return its path."""
    wasm_file = tmp_path / "minimal.wasm"
    wasm_file.write_bytes(MINIMAL_WASM)
    return wasm_file


@pytest.fixture
def large_wasm_path(tmp_path: Path) -> Path:
    """Write a ~100 KB WASM file (valid header, padded) and return its path."""
    wasm_file = tmp_path / "large.wasm"
    payload = MINIMAL_WASM + b"\x00" * (100 * 1024)
    wasm_file.write_bytes(payload)
    return wasm_file


@pytest.fixture
def oversized_wasm_path(tmp_path: Path) -> Path:
    """Write a WASM file exceeding the 4 MB limit."""
    wasm_file = tmp_path / "oversized.wasm"
    payload = MINIMAL_WASM + b"\x00" * (5 * 1024 * 1024)
    wasm_file.write_bytes(payload)
    return wasm_file


@pytest.fixture
def invalid_wasm_path(tmp_path: Path) -> Path:
    """Write a file that is *not* valid WASM."""
    bad_file = tmp_path / "not_wasm.wasm"
    bad_file.write_bytes(b"this is not wasm")
    return bad_file


# ---------------------------------------------------------------------------
# Plugin / deployer fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def plugin() -> NearDeployPlugin:
    """Return a ``NearDeployPlugin`` configured for testnet with dummy creds."""
    return NearDeployPlugin(
        network="testnet",
        account_id=TESTNET_ACCOUNT_ID,
        private_key=TESTNET_PRIVATE_KEY,
    )


@pytest.fixture
def unconfigured_plugin() -> NearDeployPlugin:
    """Return a ``NearDeployPlugin`` with no credentials set."""
    return NearDeployPlugin(network="testnet")


@pytest.fixture
def gas_estimator(testnet_config: NetworkConfig) -> GasEstimator:
    """Return a ``GasEstimator`` bound to the testnet config."""
    return GasEstimator(testnet_config)


# ---------------------------------------------------------------------------
# Mock RPC fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_rpc_success() -> Generator[MagicMock, None, None]:
    """Patch ``requests.post`` to return a successful RPC response."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "jsonrpc": "2.0",
        "id": "near-deploy",
        "result": {
            "amount": "1000000000000000000000000",
            "code_hash": "6fSEm2zRHqGT3gWRByRbPbFDU5s7JwpnCja6jB2VXsGk",
            "storage_usage": 12345,
            "locked": "0",
            "block_height": 100000,
            "block_hash": "abc123",
        },
    }
    mock_response.raise_for_status = MagicMock()

    with patch("near_deploy.deployer.requests.post", return_value=mock_response) as m:
        yield m


@pytest.fixture
def mock_rpc_no_contract() -> Generator[MagicMock, None, None]:
    """Patch ``requests.post`` to simulate an account with no contract."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "jsonrpc": "2.0",
        "id": "near-deploy",
        "result": {
            "amount": "5000000000000000000000000",
            "code_hash": "11111111111111111111111111111111",
            "storage_usage": 182,
            "locked": "0",
            "block_height": 100001,
            "block_hash": "def456",
        },
    }
    mock_response.raise_for_status = MagicMock()

    with patch("near_deploy.deployer.requests.post", return_value=mock_response) as m:
        yield m


@pytest.fixture
def mock_rpc_error() -> Generator[MagicMock, None, None]:
    """Patch ``requests.post`` to return an RPC error."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "jsonrpc": "2.0",
        "id": "near-deploy",
        "error": {
            "code": -32000,
            "message": "Server error",
            "data": "account test.near does not exist",
        },
    }
    mock_response.raise_for_status = MagicMock()

    with patch("near_deploy.deployer.requests.post", return_value=mock_response) as m:
        yield m


# ---------------------------------------------------------------------------
# Manifest fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def manifest_path(tmp_path: Path) -> Path:
    """Write the plugin manifest to a temp directory and return its path."""
    manifest = {
        "name": "near-deploy-plugin",
        "version": "1.0.0",
        "description": "AutoGPT plugin for deploying smart contracts to NEAR Protocol",
        "author": "NEAR Market Agent",
        "entry_point": "near_deploy",
        "capabilities": [
            "near_deploy_contract",
            "near_check_deployment",
            "near_estimate_gas",
            "near_create_account",
        ],
        "config": {
            "NEAR_NETWORK": "testnet",
            "NEAR_ACCOUNT_ID": "",
            "NEAR_PRIVATE_KEY": "",
        },
    }
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(json.dumps(manifest, indent=2))
    return manifest_file
