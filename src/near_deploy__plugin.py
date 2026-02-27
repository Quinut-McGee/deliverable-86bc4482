"""AutoGPT plugin for deploying smart contracts to NEAR Protocol.

Implements the ``NearDeployPlugin`` class that exposes NEAR deployment
capabilities to the AutoGPT framework.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from near_deploy.config import (
    DEFAULT_GAS,
    ACCOUNT_CREATION_DEPOSIT,
    NetworkConfig,
    get_network_config,
)
from near_deploy.deployer import (
    ContractDeployer,
    DeploymentError,
    TransactionError,
    load_wasm,
    view_account,
    view_call,
)
from near_deploy.gas_estimator import GasEstimate, GasEstimator

logger = logging.getLogger(__name__)


class NearDeployPlugin:
    """AutoGPT plugin that provides NEAR smart-contract deployment capabilities.

    The plugin reads its configuration from environment variables or from the
    ``config`` section of ``manifest.json``.  At a minimum the following must
    be set:

    * ``NEAR_NETWORK``   -- ``"testnet"`` (default) or ``"mainnet"``
    * ``NEAR_ACCOUNT_ID`` -- the signer account
    * ``NEAR_PRIVATE_KEY`` -- the Ed25519 private key for the signer

    Example usage inside an AutoGPT agent::

        plugin = NearDeployPlugin()
        result = plugin.deploy_contract(
            wasm_path="res/my_contract.wasm",
            account_id="mycontract.testnet",
            init_args={"owner_id": "owner.testnet"},
        )
    """

    # -- Class-level metadata used by AutoGPT's loader ----------------------

    name: str = "near-deploy-plugin"
    version: str = "1.0.0"
    description: str = (
        "Deploy and manage smart contracts on NEAR Protocol."
    )
    capabilities: List[str] = [
        "near_deploy_contract",
        "near_check_deployment",
        "near_estimate_gas",
        "near_create_account",
    ]

    # -- Retry configuration ------------------------------------------------

    _MAX_RETRIES: int = 5
    _RETRY_BASE_DELAY: float = 1.0
    _RETRY_MAX_DELAY: float = 30.0

    def __init__(
        self,
        network: Optional[str] = None,
        account_id: Optional[str] = None,
        private_key: Optional[str] = None,
    ) -> None:
        """Initialise the plugin, reading unset values from the environment.

        Args:
            network: Target network; falls back to ``NEAR_NETWORK`` env var.
            account_id: Signer account; falls back to ``NEAR_ACCOUNT_ID``.
            private_key: Signer key; falls back to ``NEAR_PRIVATE_KEY``.
        """
        self._network: str = network or os.getenv("NEAR_NETWORK", "testnet")
        self._account_id: str = account_id or os.getenv("NEAR_ACCOUNT_ID", "")
        self._private_key: str = private_key or os.getenv("NEAR_PRIVATE_KEY", "")

        self._config: NetworkConfig = get_network_config(self._network)
        self._gas_estimator: GasEstimator = GasEstimator(self._config)
        self._deployer: Optional[ContractDeployer] = None

        if self._account_id and self._private_key:
            self._deployer = ContractDeployer(
                network=self._network,
                account_id=self._account_id,
                private_key=self._private_key,
            )

        logger.info(
            "NearDeployPlugin initialised (network=%s, account=%s)",
            self._network,
            self._account_id or "<not set>",
        )

    # -- Public capability methods ------------------------------------------

    def deploy_contract(
        self,
        wasm_path: str,
        account_id: Optional[str] = None,
        init_args: Optional[Dict[str, Any]] = None,
        init_method: str = "new",
    ) -> Dict[str, Any]:
        """Deploy a WASM smart contract to the NEAR blockchain.

        This is the primary entry point for the ``near_deploy_contract``
        capability.  It loads the WASM binary, deploys it to the specified
        account, and optionally calls an initialisation method.

        Args:
            wasm_path: Filesystem path to the compiled ``.wasm`` file.
            account_id: Target account for deployment.  Defaults to the
                signer account configured in the plugin.
            init_args: Arguments to pass to the init method.  If ``None``,
                the init call is skipped entirely.
            init_method: Name of the initialisation method (default ``"new"``).

        Returns:
            A dict summarising the deployment::

                {
                    "status": "deployed",
                    "transaction_hash": "...",
                    "contract_id": "...",
                    "code_hash": "...",
                    "explorer_url": "...",
                    "network": "testnet"
                }

        Raises:
            DeploymentError: If the deployment or init call fails.
            RuntimeError: If the plugin has no credentials configured.
        """
        self._require_deployer()

        target = account_id or self._account_id

        last_error: Optional[Exception] = None
        delay = self._RETRY_BASE_DELAY

        for attempt in range(1, self._MAX_RETRIES + 1):
            try:
                logger.info(
                    "Deploy attempt %d/%d for %s",
                    attempt,
                    self._MAX_RETRIES,
                    target,
                )
                return self._deployer.deploy_contract(  # type: ignore[union-attr]
                    wasm_path=wasm_path,
                    target_account_id=target,
                    init_method=init_method if init_args is not None else None,
                    init_args=init_args,
                )

            except (DeploymentError, TransactionError) as exc:
                last_error = exc
                logger.warning(
                    "Attempt %d failed: %s",
                    attempt,
                    exc,
                )
                if attempt < self._MAX_RETRIES:
                    logger.info("Retrying in %.1f s ...", delay)
                    time.sleep(delay)
                    delay = min(delay * 2, self._RETRY_MAX_DELAY)

        raise DeploymentError(
            f"Deployment to {target} failed after {self._MAX_RETRIES} "
            f"attempts.  Last error: {last_error}"
        )

    def check_deployment(self, contract_id: str) -> Dict[str, Any]:
        """Check whether a contract is deployed at *contract_id*.

        This is the entry point for the ``near_check_deployment`` capability.

        Args:
            contract_id: The NEAR account to inspect.

        Returns:
            Account state dict with ``code_hash``, ``storage_usage``, and
            a boolean ``has_contract`` field.
        """
        try:
            account_info = view_account(self._config, contract_id)
        except TransactionError as exc:
            return {
                "contract_id": contract_id,
                "has_contract": False,
                "error": str(exc),
            }

        code_hash = account_info.get("code_hash", "")
        has_contract = code_hash != "11111111111111111111111111111111"

        return {
            "contract_id": contract_id,
            "has_contract": has_contract,
            "code_hash": code_hash,
            "storage_usage": account_info.get("storage_usage", 0),
            "amount": account_info.get("amount", "0"),
            "network": self._network,
        }

    def estimate_gas(
        self,
        method: str,
        args: Optional[Dict[str, Any]] = None,
        wasm_size_bytes: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Estimate gas for a NEAR operation.

        This is the entry point for the ``near_estimate_gas`` capability.

        The *method* parameter determines the type of estimation:

        * ``"deploy"`` -- estimate gas for a contract deployment (supply
          *wasm_size_bytes*).
        * ``"create_account"`` -- estimate gas for sub-account creation.
        * ``"transfer"`` -- estimate gas for a simple token transfer.
        * Any other string -- treated as a contract function-call method name.

        Args:
            method: The operation or method name to estimate for.
            args: Arguments for a function call estimate.
            wasm_size_bytes: WASM binary size (required when *method* is
                ``"deploy"``).

        Returns:
            A dict representation of a ``GasEstimate``.
        """
        estimate: GasEstimate

        if method == "deploy":
            if wasm_size_bytes is None:
                return {
                    "error": "wasm_size_bytes is required for deploy estimation"
                }
            estimate = self._gas_estimator.estimate_deploy(wasm_size_bytes)

        elif method == "create_account":
            estimate = self._gas_estimator.estimate_create_account()

        elif method == "transfer":
            estimate = self._gas_estimator.estimate_transfer()

        else:
            estimate = self._gas_estimator.estimate_function_call(
                method_name=method,
                args=args,
            )

        return {
            "operation": estimate.operation,
            "estimated_gas": estimate.estimated_gas,
            "estimated_tgas": estimate.estimated_tgas,
            "confidence": estimate.confidence,
            "notes": estimate.notes,
        }

    def create_account(
        self,
        name: str,
        initial_balance: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Create a NEAR sub-account.

        This is the entry point for the ``near_create_account`` capability.

        Args:
            name: Prefix for the sub-account (e.g. ``"mycontract"`` creates
                ``mycontract.<signer>.testnet``).
            initial_balance: Funding amount in yoctoNEAR.  Defaults to
                ``ACCOUNT_CREATION_DEPOSIT`` (0.1 NEAR).

        Returns:
            A dict with ``account_id`` and ``transaction_hash``.

        Raises:
            RuntimeError: If no credentials are configured.
        """
        self._require_deployer()
        balance = initial_balance if initial_balance is not None else ACCOUNT_CREATION_DEPOSIT

        return self._deployer.create_subaccount(  # type: ignore[union-attr]
            name=name,
            initial_balance=balance,
        )

    # -- Introspection helpers ----------------------------------------------

    def get_manifest(self) -> Dict[str, Any]:
        """Return the plugin manifest as a dictionary."""
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "capabilities": self.capabilities,
            "config": {
                "NEAR_NETWORK": self._network,
                "NEAR_ACCOUNT_ID": self._account_id,
            },
        }

    def is_configured(self) -> bool:
        """Return ``True`` if the plugin has valid credentials."""
        return bool(self._account_id and self._private_key)

    # -- Internal -----------------------------------------------------------

    def _require_deployer(self) -> None:
        """Raise if the plugin has no configured deployer."""
        if self._deployer is None:
            raise RuntimeError(
                "NEAR credentials not configured.  Set NEAR_ACCOUNT_ID and "
                "NEAR_PRIVATE_KEY environment variables, or pass them to the "
                "plugin constructor."
            )
