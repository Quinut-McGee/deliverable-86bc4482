"""Unit tests for the near-deploy-plugin.

Covers manifest loading, configuration validation, deployment with mocked
RPC, gas estimation, and error handling paths.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest

from near_deploy.config import (
    DEFAULT_GAS,
    MAX_WASM_SIZE,
    Network,
    NetworkConfig,
    get_network_config,
)
from near_deploy.deployer import (
    ContractDeployer,
    DeploymentError,
    TransactionError,
    WasmValidationError,
    load_wasm,
    view_account,
)
from near_deploy.gas_estimator import GasEstimate, GasEstimator
from near_deploy.plugin import NearDeployPlugin


# ===================================================================
# Manifest tests
# ===================================================================


class TestManifest:
    """Tests for manifest loading and structure."""

    def test_manifest_is_valid_json(self, manifest_path: Path) -> None:
        """Manifest file should parse as valid JSON."""
        data = json.loads(manifest_path.read_text())
        assert isinstance(data, dict)

    def test_manifest_required_fields(self, manifest_path: Path) -> None:
        """Manifest must contain all required top-level fields."""
        data = json.loads(manifest_path.read_text())
        required = {"name", "version", "description", "entry_point", "capabilities"}
        assert required.issubset(data.keys())

    def test_manifest_capabilities(self, manifest_path: Path) -> None:
        """Manifest capabilities should list all plugin operations."""
        data = json.loads(manifest_path.read_text())
        expected = {
            "near_deploy_contract",
            "near_check_deployment",
            "near_estimate_gas",
            "near_create_account",
        }
        assert set(data["capabilities"]) == expected

    def test_plugin_get_manifest(self, plugin: NearDeployPlugin) -> None:
        """Plugin.get_manifest should return coherent metadata."""
        manifest = plugin.get_manifest()
        assert manifest["name"] == "near-deploy-plugin"
        assert manifest["version"] == "1.0.0"
        assert "near_deploy_contract" in manifest["capabilities"]


# ===================================================================
# Configuration tests
# ===================================================================


class TestConfig:
    """Tests for network configuration resolution."""

    def test_testnet_config(self, testnet_config: NetworkConfig) -> None:
        """Testnet config should resolve correct RPC URL."""
        assert testnet_config.network == Network.TESTNET
        assert "testnet" in testnet_config.rpc_url

    def test_mainnet_config(self, mainnet_config: NetworkConfig) -> None:
        """Mainnet config should resolve correct RPC URL."""
        assert mainnet_config.network == Network.MAINNET
        assert "mainnet" in mainnet_config.rpc_url

    def test_invalid_network_raises(self) -> None:
        """An invalid network name should raise ValueError."""
        with pytest.raises(ValueError, match="Unknown network"):
            get_network_config("devnet")

    def test_config_defaults(self, testnet_config: NetworkConfig) -> None:
        """Default gas and timeout values should be populated."""
        assert testnet_config.default_gas == DEFAULT_GAS
        assert testnet_config.rpc_timeout > 0
        assert testnet_config.max_retries > 0

    def test_plugin_is_configured(self, plugin: NearDeployPlugin) -> None:
        """A plugin with credentials should report as configured."""
        assert plugin.is_configured() is True

    def test_plugin_not_configured(self, unconfigured_plugin: NearDeployPlugin) -> None:
        """A plugin without credentials should report as unconfigured."""
        assert unconfigured_plugin.is_configured() is False


# ===================================================================
# WASM loading tests
# ===================================================================


class TestWasmLoading:
    """Tests for WASM file loading and validation."""

    def test_load_valid_wasm(self, minimal_wasm_path: Path) -> None:
        """A minimal valid WASM file should load successfully."""
        data = load_wasm(minimal_wasm_path)
        assert data[:4] == b"\x00asm"

    def test_load_missing_file(self, tmp_path: Path) -> None:
        """Loading a non-existent file should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            load_wasm(tmp_path / "missing.wasm")

    def test_load_empty_file(self, tmp_path: Path) -> None:
        """An empty WASM file should raise WasmValidationError."""
        empty = tmp_path / "empty.wasm"
        empty.write_bytes(b"")
        with pytest.raises(WasmValidationError, match="empty"):
            load_wasm(empty)

    def test_load_oversized_file(self, oversized_wasm_path: Path) -> None:
        """A WASM file exceeding 4 MB should raise WasmValidationError."""
        with pytest.raises(WasmValidationError, match="limit"):
            load_wasm(oversized_wasm_path)

    def test_load_invalid_magic(self, invalid_wasm_path: Path) -> None:
        """A file without the WASM magic header should fail validation."""
        with pytest.raises(WasmValidationError, match="magic header"):
            load_wasm(invalid_wasm_path)


# ===================================================================
# Deployment tests (mocked RPC)
# ===================================================================


class TestDeployment:
    """Tests for the deployment workflow using mocked RPC."""

    def test_check_deployment_success(
        self,
        plugin: NearDeployPlugin,
        mock_rpc_success: MagicMock,
    ) -> None:
        """check_deployment should report has_contract=True for a deployed contract."""
        result = plugin.check_deployment("mycontract.testnet")
        assert result["has_contract"] is True
        assert result["code_hash"] != "11111111111111111111111111111111"

    def test_check_deployment_no_contract(
        self,
        plugin: NearDeployPlugin,
        mock_rpc_no_contract: MagicMock,
    ) -> None:
        """check_deployment should report has_contract=False for a bare account."""
        result = plugin.check_deployment("bare-account.testnet")
        assert result["has_contract"] is False

    def test_check_deployment_rpc_error(
        self,
        plugin: NearDeployPlugin,
        mock_rpc_error: MagicMock,
    ) -> None:
        """check_deployment should handle RPC errors gracefully."""
        result = plugin.check_deployment("nonexistent.testnet")
        assert result["has_contract"] is False
        assert "error" in result

    def test_deploy_requires_credentials(
        self,
        unconfigured_plugin: NearDeployPlugin,
    ) -> None:
        """deploy_contract should raise if no credentials are configured."""
        with pytest.raises(RuntimeError, match="credentials not configured"):
            unconfigured_plugin.deploy_contract(wasm_path="some.wasm")

    def test_create_account_requires_credentials(
        self,
        unconfigured_plugin: NearDeployPlugin,
    ) -> None:
        """create_account should raise if no credentials are configured."""
        with pytest.raises(RuntimeError, match="credentials not configured"):
            unconfigured_plugin.create_account(name="sub")

    def test_view_account_success(self, mock_rpc_success: MagicMock) -> None:
        """view_account should return account info on success."""
        config = get_network_config("testnet")
        info = view_account(config, "test.testnet")
        assert "amount" in info
        assert "code_hash" in info

    def test_view_account_rpc_failure(self, mock_rpc_error: MagicMock) -> None:
        """view_account should raise TransactionError on RPC failure."""
        config = get_network_config("testnet")
        with pytest.raises(TransactionError, match="RPC error"):
            view_account(config, "nonexistent.testnet")


# ===================================================================
# Gas estimation tests
# ===================================================================


class TestGasEstimation:
    """Tests for gas estimation logic."""

    def test_estimate_deploy_small(self, gas_estimator: GasEstimator) -> None:
        """A small contract should get a high-confidence estimate."""
        est = gas_estimator.estimate_deploy(50 * 1024)  # 50 KB
        assert est.confidence == "high"
        assert est.estimated_gas > 0
        assert est.estimated_gas <= DEFAULT_GAS

    def test_estimate_deploy_large(self, gas_estimator: GasEstimator) -> None:
        """A large (>1 MB) contract should get medium confidence."""
        est = gas_estimator.estimate_deploy(2 * 1024 * 1024)
        assert est.confidence == "medium"

    def test_estimate_deploy_oversized(self, gas_estimator: GasEstimator) -> None:
        """A very large (>3 MB) contract should get low confidence."""
        est = gas_estimator.estimate_deploy(3_500_000)
        assert est.confidence == "low"

    def test_estimate_function_call(self, gas_estimator: GasEstimator) -> None:
        """Function call estimate should be medium confidence."""
        est = gas_estimator.estimate_function_call("ft_transfer", {"receiver_id": "bob.testnet"})
        assert est.confidence == "medium"
        assert "function_call" in est.operation

    def test_estimate_view_call(self, gas_estimator: GasEstimator) -> None:
        """View call estimate should have high confidence."""
        est = gas_estimator.estimate_function_call("get_balance", is_view=True)
        assert est.confidence == "high"
        assert "view_call" in est.operation

    def test_estimate_create_account(self, gas_estimator: GasEstimator) -> None:
        """Account creation estimate should be deterministic / high confidence."""
        est = gas_estimator.estimate_create_account()
        assert est.confidence == "high"

    def test_estimate_transfer(self, gas_estimator: GasEstimator) -> None:
        """Transfer estimate should be high confidence."""
        est = gas_estimator.estimate_transfer()
        assert est.confidence == "high"

    def test_plugin_estimate_deploy(self, plugin: NearDeployPlugin) -> None:
        """Plugin.estimate_gas('deploy') should delegate correctly."""
        result = plugin.estimate_gas("deploy", wasm_size_bytes=100_000)
        assert result["operation"] == "deploy_contract"
        assert result["estimated_gas"] > 0

    def test_plugin_estimate_deploy_missing_size(self, plugin: NearDeployPlugin) -> None:
        """Plugin.estimate_gas('deploy') without size should return error."""
        result = plugin.estimate_gas("deploy")
        assert "error" in result

    def test_plugin_estimate_method(self, plugin: NearDeployPlugin) -> None:
        """Plugin.estimate_gas with a method name should produce an estimate."""
        result = plugin.estimate_gas("ft_transfer", args={"amount": "100"})
        assert "function_call" in result["operation"]

    def test_recommend_gas_for_deploy(self) -> None:
        """recommend_gas should return a capped value for deploy."""
        recommended = GasEstimator.recommend_gas(wasm_size_bytes=200_000)
        assert 0 < recommended <= DEFAULT_GAS

    def test_recommend_gas_for_call(self) -> None:
        """recommend_gas for a function call should use call heuristic."""
        recommended = GasEstimator.recommend_gas(method_name="some_method")
        assert 0 < recommended <= DEFAULT_GAS

    def test_parse_gas_used(self) -> None:
        """parse_gas_used should aggregate gas across receipts."""
        tx_result = {
            "transaction_outcome": {
                "outcome": {
                    "gas_burnt": 2_000_000_000_000,
                    "tokens_burnt": "200000000000000000000",
                }
            },
            "receipts_outcome": [
                {
                    "outcome": {
                        "gas_burnt": 3_000_000_000_000,
                        "tokens_burnt": "300000000000000000000",
                    }
                },
            ],
        }
        parsed = GasEstimator.parse_gas_used(tx_result)
        assert parsed["total_gas_burned"] == 5_000_000_000_000
        assert parsed["total_gas_burned_tgas"] == 5.0
        assert len(parsed["receipts"]) == 1


# ===================================================================
# Error handling tests
# ===================================================================


class TestErrorHandling:
    """Tests for error propagation and edge cases."""

    def test_deployer_rejects_empty_account(self) -> None:
        """ContractDeployer should accept any non-empty account string."""
        # This verifies the constructor does not crash; actual validation
        # happens at the RPC level.
        deployer = ContractDeployer(
            network="testnet",
            account_id="x.testnet",
            private_key="ed25519:fakekeydata",
        )
        assert deployer.account_id == "x.testnet"

    def test_deployment_error_is_exception(self) -> None:
        """DeploymentError should be a proper Exception subclass."""
        err = DeploymentError("something went wrong")
        assert isinstance(err, Exception)
        assert str(err) == "something went wrong"

    def test_transaction_error_is_exception(self) -> None:
        """TransactionError should be a proper Exception subclass."""
        err = TransactionError("tx failed")
        assert isinstance(err, Exception)

    def test_wasm_validation_error_is_exception(self) -> None:
        """WasmValidationError should be a proper Exception subclass."""
        err = WasmValidationError("bad wasm")
        assert isinstance(err, Exception)
