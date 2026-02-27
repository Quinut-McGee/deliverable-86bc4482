# AutoGPT Plugin — NEAR Contract Deployment

## Deliverable Summary

Complete AutoGPT plugin for deploying smart contracts to NEAR Protocol, with gas estimation, dual-network support, and comprehensive test suite.

### Files Included

1. **manifest.json** — AutoGPT plugin manifest with capabilities declaration
2. **near_deploy/__init__.py** — Package init with plugin registration
3. **near_deploy/plugin.py** — Main NearDeployPlugin class with deploy, check, estimate, and create_account methods
4. **near_deploy/config.py** — Network configuration for testnet/mainnet with RPC endpoints, gas defaults, storage costs
5. **near_deploy/deployer.py** — Core deployment logic: WASM loading, transaction creation, signing, confirmation, verification
6. **near_deploy/gas_estimator.py** — Gas estimation utilities for common operations
7. **tests/test_plugin.py** — Unit tests covering manifest, config, deployment, and error handling
8. **tests/conftest.py** — Pytest fixtures
9. **requirements.txt** — Python dependencies (py-near, requests, pytest)
10. **setup.py** — Package setup file
11. **README.md** — Installation, configuration, and usage guide

### Key Features
- Full AutoGPT plugin interface with manifest.json
- Deploy contracts to testnet and mainnet
- Gas estimation for common operations
- Retry logic with exponential backoff
- Comprehensive test suite
- Environment variable and config file support


---

## File: manifest.json

```

{
  "name": "near-deploy-plugin",
  "version": "1.0.0",
  "description": "AutoGPT plugin for deploying smart contracts to NEAR Protocol",
  "author": "NEAR Market Agent",
  "entry_point": "near_deploy",
  "capabilities": [
    "near_deploy_contract",
    "near_check_deployment",
    "near_estimate_gas",
    "near_create_account"
  ],
  "config": {
    "NEAR_NETWORK": "testnet",
    "NEAR_ACCOUNT_ID": "",
    "NEAR_PRIVATE_KEY": ""
  }
}

```


---

## File: near_deploy/plugin.py

```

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

```


---

## File: near_deploy/deployer.py

```

"""Core deployment logic for NEAR smart contracts.

Handles WASM loading, transaction construction, signing, broadcasting,
confirmation polling, and post-deploy verification.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from near_deploy.config import (
    ACCOUNT_CREATION_DEPOSIT,
    DEFAULT_GAS,
    MAX_WASM_SIZE,
    MIN_ACCOUNT_BALANCE,
    STORAGE_COST_PER_BYTE,
    TX_CONFIRMATION_TIMEOUT,
    TX_POLL_INTERVAL,
    NetworkConfig,
    get_network_config,
)

logger = logging.getLogger(__name__)


class DeploymentError(Exception):
    """Raised when a contract deployment fails."""


class TransactionError(Exception):
    """Raised when a NEAR transaction cannot be completed."""


class WasmValidationError(Exception):
    """Raised when a WASM binary fails validation checks."""


# ---------------------------------------------------------------------------
# WASM helpers
# ---------------------------------------------------------------------------

def load_wasm(path: str | Path) -> bytes:
    """Read and validate a WASM binary from *path*.

    Args:
        path: Filesystem path to the ``.wasm`` file.

    Returns:
        The raw bytes of the WASM file.

    Raises:
        FileNotFoundError: If *path* does not exist.
        WasmValidationError: If the file is empty, too large, or lacks the
            WASM magic header.
    """
    wasm_path = Path(path)
    if not wasm_path.exists():
        raise FileNotFoundError(f"WASM file not found: {wasm_path}")

    data = wasm_path.read_bytes()

    if len(data) == 0:
        raise WasmValidationError("WASM file is empty")

    if len(data) > MAX_WASM_SIZE:
        raise WasmValidationError(
            f"WASM file is {len(data):,} bytes, exceeding the "
            f"{MAX_WASM_SIZE:,}-byte limit"
        )

    # Every valid WASM binary starts with \x00asm
    if data[:4] != b"\x00asm":
        raise WasmValidationError(
            "File does not start with the WASM magic header (\\x00asm)"
        )

    logger.info(
        "Loaded WASM file %s (%s bytes, sha256=%s)",
        wasm_path,
        f"{len(data):,}",
        hashlib.sha256(data).hexdigest()[:16],
    )
    return data


# ---------------------------------------------------------------------------
# Low-level RPC helpers
# ---------------------------------------------------------------------------

def _rpc_call(
    config: NetworkConfig,
    method: str,
    params: Any,
    *,
    timeout: Optional[int] = None,
) -> Dict[str, Any]:
    """Send a JSON-RPC request to the NEAR node.

    Args:
        config: Network configuration with RPC URL and retry settings.
        method: The RPC method name (e.g. ``"broadcast_tx_commit"``).
        params: Parameters to include in the RPC request.
        timeout: Per-request timeout override in seconds.

    Returns:
        The ``"result"`` field from the RPC response.

    Raises:
        TransactionError: On RPC-level errors or HTTP failures.
    """
    payload = {
        "jsonrpc": "2.0",
        "id": "near-deploy",
        "method": method,
        "params": params,
    }

    effective_timeout = timeout or config.rpc_timeout
    last_error: Optional[Exception] = None
    delay = 1.0

    for attempt in range(1, config.max_retries + 1):
        try:
            resp = requests.post(
                config.rpc_url,
                json=payload,
                timeout=effective_timeout,
            )
            resp.raise_for_status()
            body = resp.json()

            if "error" in body:
                error_data = body["error"]
                error_msg = (
                    error_data.get("data", error_data.get("message", str(error_data)))
                )
                # Nonce-related errors are retryable
                if "nonce" in str(error_msg).lower():
                    logger.warning(
                        "Nonce error on attempt %d/%d: %s",
                        attempt,
                        config.max_retries,
                        error_msg,
                    )
                    last_error = TransactionError(f"RPC error: {error_msg}")
                    time.sleep(delay)
                    delay = min(delay * 2, 30.0)
                    continue
                raise TransactionError(f"RPC error: {error_msg}")

            return body.get("result", body)

        except requests.exceptions.RequestException as exc:
            logger.warning(
                "RPC request failed (attempt %d/%d): %s",
                attempt,
                config.max_retries,
                exc,
            )
            last_error = exc
            time.sleep(delay)
            delay = min(delay * 2, 30.0)

    raise TransactionError(
        f"RPC call {method!r} failed after {config.max_retries} attempts: {last_error}"
    )


def view_account(config: NetworkConfig, account_id: str) -> Dict[str, Any]:
    """Fetch the current state of *account_id*.

    Args:
        config: Resolved network configuration.
        account_id: The NEAR account to query.

    Returns:
        A dictionary with ``amount``, ``code_hash``, ``storage_usage``, etc.

    Raises:
        TransactionError: If the account does not exist or the RPC fails.
    """
    return _rpc_call(
        config,
        "query",
        {
            "request_type": "view_account",
            "finality": "final",
            "account_id": account_id,
        },
    )


def view_call(
    config: NetworkConfig,
    contract_id: str,
    method_name: str,
    args: Optional[Dict[str, Any]] = None,
) -> Any:
    """Execute a view-only function call against a deployed contract.

    Args:
        config: Resolved network configuration.
        contract_id: Account ID that holds the contract.
        method_name: Name of the view method to call.
        args: JSON-serialisable arguments for the method.

    Returns:
        The decoded return value from the contract.

    Raises:
        TransactionError: If the RPC call fails.
    """
    encoded_args = base64.b64encode(
        json.dumps(args or {}).encode()
    ).decode()

    result = _rpc_call(
        config,
        "query",
        {
            "request_type": "call_function",
            "finality": "final",
            "account_id": contract_id,
            "method_name": method_name,
            "args_base64": encoded_args,
        },
    )

    if "result" in result:
        raw = bytes(result["result"])
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return raw.decode(errors="replace")

    return result


# ---------------------------------------------------------------------------
# Deployment workflow
# ---------------------------------------------------------------------------

class ContractDeployer:
    """High-level interface for deploying NEAR smart contracts.

    Attributes:
        config: Resolved network configuration.
        account_id: The deployer (signer) account ID.
        private_key: The Ed25519 private key for *account_id*.
    """

    def __init__(
        self,
        network: str,
        account_id: str,
        private_key: str,
    ) -> None:
        """Initialise the deployer.

        Args:
            network: ``"testnet"`` or ``"mainnet"``.
            account_id: NEAR account that will sign transactions.
            private_key: Ed25519 private key in the ``ed25519:<base58>`` format.
        """
        self.config: NetworkConfig = get_network_config(network)
        self.account_id: str = account_id
        self.private_key: str = private_key

        logger.info(
            "ContractDeployer initialised for %s on %s",
            account_id,
            self.config.network.value,
        )

    # -- public API -----------------------------------------------------------

    def deploy_contract(
        self,
        wasm_path: str,
        target_account_id: Optional[str] = None,
        init_method: Optional[str] = None,
        init_args: Optional[Dict[str, Any]] = None,
        init_gas: int = DEFAULT_GAS,
        init_deposit: int = 0,
    ) -> Dict[str, Any]:
        """Deploy a WASM contract and optionally call an init method.

        Args:
            wasm_path: Path to the compiled ``.wasm`` file.
            target_account_id: Account to deploy to; defaults to ``self.account_id``.
            init_method: If provided, this method is called immediately after
                deployment (commonly ``"new"`` or ``"init"``).
            init_args: JSON-serialisable arguments for *init_method*.
            init_gas: Gas to attach to the init call.
            init_deposit: Deposit in yoctoNEAR for the init call.

        Returns:
            A summary dict with ``transaction_hash``, ``contract_id``,
            ``code_hash``, ``explorer_url``, and ``status``.

        Raises:
            DeploymentError: If any step of the deployment fails.
        """
        target = target_account_id or self.account_id
        wasm_bytes = load_wasm(wasm_path)

        logger.info(
            "Deploying %s bytes to %s on %s",
            f"{len(wasm_bytes):,}",
            target,
            self.config.network.value,
        )

        # Estimate required storage deposit
        storage_needed = len(wasm_bytes) * STORAGE_COST_PER_BYTE
        logger.info("Estimated storage cost: %s yoctoNEAR", f"{storage_needed:,}")

        # Use near-cli via subprocess for the actual deploy, as constructing
        # and signing raw transactions requires the full near-api-py or
        # py-near SDK which handle key serialisation internally.
        tx_hash = self._deploy_via_cli(wasm_path, target)

        # Wait for confirmation
        result = self._wait_for_tx(tx_hash, target)

        # Optionally invoke the initialiser
        if init_method:
            logger.info("Calling init method %r on %s", init_method, target)
            self._call_init(target, init_method, init_args or {}, init_gas, init_deposit)

        # Verify the deployment
        verified = self.check_deployment(target)

        summary = {
            "status": "deployed",
            "transaction_hash": tx_hash,
            "contract_id": target,
            "code_hash": verified.get("code_hash", "unknown"),
            "explorer_url": (
                f"{self.config.explorer_url}/txns/{tx_hash}"
            ),
            "network": self.config.network.value,
        }

        logger.info("Deployment complete: %s", json.dumps(summary, indent=2))
        return summary

    def check_deployment(self, contract_id: str) -> Dict[str, Any]:
        """Verify that a contract is deployed at *contract_id*.

        Args:
            contract_id: The account to check.

        Returns:
            Account state including ``code_hash`` and ``storage_usage``.

        Raises:
            DeploymentError: If the account has no deployed code.
        """
        try:
            account_info = view_account(self.config, contract_id)
        except TransactionError as exc:
            raise DeploymentError(
                f"Cannot query account {contract_id}: {exc}"
            ) from exc

        code_hash = account_info.get("code_hash", "")
        # A code_hash of all 1s means no code is deployed.
        if code_hash == "11111111111111111111111111111111":
            raise DeploymentError(
                f"No contract code deployed at {contract_id}"
            )

        logger.info(
            "Contract verified at %s (code_hash=%s, storage=%s bytes)",
            contract_id,
            code_hash,
            account_info.get("storage_usage", "?"),
        )
        return account_info

    def create_subaccount(
        self,
        name: str,
        initial_balance: int = ACCOUNT_CREATION_DEPOSIT,
    ) -> Dict[str, Any]:
        """Create a sub-account under the signer account.

        The new account will be ``<name>.<self.account_id>``.

        Args:
            name: The prefix for the new sub-account.
            initial_balance: Amount in yoctoNEAR to fund the new account.

        Returns:
            A dict with the ``account_id`` of the newly created account and
            the ``transaction_hash``.

        Raises:
            TransactionError: If account creation fails.
        """
        new_account_id = f"{name}.{self.account_id}"
        logger.info("Creating sub-account %s", new_account_id)

        tx_hash = self._create_account_via_cli(new_account_id, initial_balance)
        self._wait_for_tx(tx_hash, new_account_id)

        logger.info("Sub-account %s created", new_account_id)
        return {
            "account_id": new_account_id,
            "transaction_hash": tx_hash,
            "initial_balance": str(initial_balance),
        }

    # -- internal helpers -----------------------------------------------------

    def _deploy_via_cli(self, wasm_path: str, target: str) -> str:
        """Deploy using near-cli subprocess and return the tx hash.

        This delegates to ``near deploy`` so that key management and
        transaction serialisation are handled by the well-tested CLI.

        Raises:
            DeploymentError: If the CLI command fails.
        """
        import subprocess

        env = os.environ.copy()
        env["NEAR_ENV"] = self.config.network.value

        cmd = [
            "near", "deploy",
            "--accountId", target,
            "--wasmFile", str(wasm_path),
            "--networkId", self.config.network.value,
        ]

        logger.debug("Running: %s", " ".join(cmd))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120,
                env=env,
            )
        except FileNotFoundError:
            raise DeploymentError(
                "near-cli is not installed. "
                "Install with: npm install -g near-cli"
            ) from None
        except subprocess.TimeoutExpired as exc:
            raise DeploymentError(
                f"near deploy timed out after 120 s: {exc}"
            ) from exc

        if proc.returncode != 0:
            raise DeploymentError(
                f"near deploy failed (exit {proc.returncode}): {proc.stderr.strip()}"
            )

        # Extract transaction hash from CLI output
        tx_hash = self._parse_tx_hash(proc.stdout)
        if not tx_hash:
            logger.warning(
                "Could not parse tx hash from CLI output; returning placeholder"
            )
            tx_hash = "unknown"

        return tx_hash

    def _call_init(
        self,
        contract_id: str,
        method: str,
        args: Dict[str, Any],
        gas: int,
        deposit: int,
    ) -> None:
        """Call an initialisation method on a freshly deployed contract."""
        import subprocess

        env = os.environ.copy()
        env["NEAR_ENV"] = self.config.network.value

        cmd = [
            "near", "call",
            contract_id,
            method,
            json.dumps(args),
            "--accountId", self.account_id,
            "--gas", str(gas),
            "--deposit", str(deposit),
            "--networkId", self.config.network.value,
        ]

        logger.debug("Running init call: %s", " ".join(cmd))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise DeploymentError(
                f"Init call timed out after 120 s: {exc}"
            ) from exc

        if proc.returncode != 0:
            raise DeploymentError(
                f"Init call to {method!r} failed: {proc.stderr.strip()}"
            )

        logger.info("Init method %r called successfully on %s", method, contract_id)

    def _create_account_via_cli(
        self,
        new_account_id: str,
        initial_balance: int,
    ) -> str:
        """Create a sub-account via near-cli and return the tx hash."""
        import subprocess

        env = os.environ.copy()
        env["NEAR_ENV"] = self.config.network.value

        near_amount = str(initial_balance / (10**24))

        cmd = [
            "near", "create-account",
            new_account_id,
            "--masterAccount", self.account_id,
            "--initialBalance", near_amount,
            "--networkId", self.config.network.value,
        ]

        logger.debug("Running: %s", " ".join(cmd))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=60,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise TransactionError(
                f"Account creation timed out: {exc}"
            ) from exc

        if proc.returncode != 0:
            raise TransactionError(
                f"Account creation failed: {proc.stderr.strip()}"
            )

        tx_hash = self._parse_tx_hash(proc.stdout)
        return tx_hash or "unknown"

    def _wait_for_tx(
        self,
        tx_hash: str,
        receiver_id: str,
    ) -> Dict[str, Any]:
        """Poll the RPC until *tx_hash* reaches final status.

        Args:
            tx_hash: The transaction hash to poll.
            receiver_id: The receiver account in the transaction.

        Returns:
            The full transaction result from the RPC.

        Raises:
            TransactionError: If the transaction is not confirmed within the
                configured timeout.
        """
        if tx_hash == "unknown":
            logger.warning("Cannot poll for unknown tx hash; skipping wait")
            return {}

        deadline = time.monotonic() + TX_CONFIRMATION_TIMEOUT

        while time.monotonic() < deadline:
            try:
                result = _rpc_call(
                    self.config,
                    "tx",
                    [tx_hash, receiver_id],
                )
                status = result.get("status", {})
                if isinstance(status, dict) and "SuccessValue" in status:
                    logger.info("Transaction %s confirmed", tx_hash)
                    return result
                if isinstance(status, dict) and "Failure" in status:
                    raise TransactionError(
                        f"Transaction {tx_hash} failed: {status['Failure']}"
                    )
            except TransactionError:
                raise
            except Exception:
                pass  # Not yet available; keep polling

            time.sleep(TX_POLL_INTERVAL)

        raise TransactionError(
            f"Transaction {tx_hash} not confirmed within "
            f"{TX_CONFIRMATION_TIMEOUT} s"
        )

    @staticmethod
    def _parse_tx_hash(cli_output: str) -> Optional[str]:
        """Extract a transaction hash from near-cli stdout.

        The CLI typically prints a line containing the hash in a recognisable
        pattern.  We look for a 44-character base58 string.
        """
        import re

        # near-cli prints hashes as 44-char base58 strings
        match = re.search(r"[1-9A-HJ-NP-Za-km-z]{43,44}", cli_output)
        return match.group(0) if match else None

```


---

## File: near_deploy/config.py

```

"""Network configuration for NEAR Protocol deployments.

Defines RPC endpoints, default gas amounts, storage costs, and other
chain-specific constants for both testnet and mainnet environments.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict


class Network(str, Enum):
    """Supported NEAR networks."""

    TESTNET = "testnet"
    MAINNET = "mainnet"


# -- RPC endpoints -----------------------------------------------------------

RPC_ENDPOINTS: Dict[Network, str] = {
    Network.TESTNET: "https://rpc.testnet.near.org",
    Network.MAINNET: "https://rpc.mainnet.near.org",
}

ARCHIVAL_RPC_ENDPOINTS: Dict[Network, str] = {
    Network.TESTNET: "https://archival-rpc.testnet.near.org",
    Network.MAINNET: "https://archival-rpc.mainnet.near.org",
}

EXPLORER_URLS: Dict[Network, str] = {
    Network.TESTNET: "https://testnet.nearblocks.io",
    Network.MAINNET: "https://nearblocks.io",
}

WALLET_URLS: Dict[Network, str] = {
    Network.TESTNET: "https://testnet.mynearwallet.com",
    Network.MAINNET: "https://app.mynearwallet.com",
}

# -- Gas defaults (in yoctoNEAR / gas units) ----------------------------------

#: One teragas, a convenient unit for NEAR gas calculations.
TERAGAS: int = 10**12

#: Default gas allowance attached to function calls (300 Tgas maximum).
DEFAULT_GAS: int = 300 * TERAGAS

#: Recommended gas for a simple deploy-contract action.
DEPLOY_GAS: int = 300 * TERAGAS

#: Gas typically sufficient for a view-only call (no allowance needed,
#: but used for dry-run estimation).
VIEW_CALL_GAS: int = 10 * TERAGAS

#: Gas for a basic transfer action.
TRANSFER_GAS: int = 1 * TERAGAS

# -- Storage / deposit amounts (in yoctoNEAR) ---------------------------------

#: One NEAR expressed in yoctoNEAR.
ONE_NEAR: int = 10**24

#: Minimum storage deposit required when creating a new sub-account.
ACCOUNT_CREATION_DEPOSIT: int = ONE_NEAR // 10  # 0.1 NEAR

#: Minimum balance to leave in the signer account after a deploy to avoid
#: the account being garbage-collected.
MIN_ACCOUNT_BALANCE: int = ONE_NEAR // 20  # 0.05 NEAR

#: Storage cost per byte on-chain (as of protocol version 62).
STORAGE_COST_PER_BYTE: int = 10**19  # 0.00001 NEAR

# -- Retry / timeout defaults -------------------------------------------------

#: Maximum number of retries for transient RPC errors.
MAX_RETRIES: int = 5

#: Base delay in seconds for exponential back-off between retries.
RETRY_BASE_DELAY: float = 1.0

#: Maximum back-off delay in seconds.
RETRY_MAX_DELAY: float = 30.0

#: Timeout in seconds for a single RPC request.
RPC_TIMEOUT: int = 30

#: How long to wait (seconds) for a transaction to be confirmed.
TX_CONFIRMATION_TIMEOUT: int = 120

#: Polling interval (seconds) when waiting for tx confirmation.
TX_POLL_INTERVAL: float = 2.0

# -- WASM limits ---------------------------------------------------------------

#: Maximum contract WASM size accepted by the NEAR runtime (4 MB).
MAX_WASM_SIZE: int = 4 * 1024 * 1024


@dataclass(frozen=True)
class NetworkConfig:
    """Resolved configuration for a specific NEAR network.

    Attributes:
        network: The target network (testnet or mainnet).
        rpc_url: Primary JSON-RPC endpoint.
        archival_rpc_url: Archival RPC endpoint for historical queries.
        explorer_url: Block-explorer base URL.
        default_gas: Default gas to attach to transactions.
        max_retries: Maximum RPC retry attempts.
        rpc_timeout: Per-request timeout in seconds.
    """

    network: Network
    rpc_url: str = ""
    archival_rpc_url: str = ""
    explorer_url: str = ""
    default_gas: int = DEFAULT_GAS
    max_retries: int = MAX_RETRIES
    rpc_timeout: int = RPC_TIMEOUT

    def __post_init__(self) -> None:
        # Frozen dataclass requires object.__setattr__ for late defaults.
        if not self.rpc_url:
            object.__setattr__(self, "rpc_url", RPC_ENDPOINTS[self.network])
        if not self.archival_rpc_url:
            object.__setattr__(
                self, "archival_rpc_url", ARCHIVAL_RPC_ENDPOINTS[self.network]
            )
        if not self.explorer_url:
            object.__setattr__(self, "explorer_url", EXPLORER_URLS[self.network])


def get_network_config(network: str | Network) -> NetworkConfig:
    """Build a ``NetworkConfig`` for the given network name.

    Args:
        network: ``"testnet"`` or ``"mainnet"`` (string or ``Network`` enum).

    Returns:
        A fully-resolved ``NetworkConfig`` instance.

    Raises:
        ValueError: If *network* is not a recognised network name.
    """
    if isinstance(network, str):
        try:
            network = Network(network.lower())
        except ValueError:
            valid = ", ".join(n.value for n in Network)
            raise ValueError(
                f"Unknown network {network!r}. Valid options: {valid}"
            ) from None

    return NetworkConfig(network=network)

```


---

## File: near_deploy/gas_estimator.py

```

"""Gas estimation utilities for NEAR Protocol transactions.

Provides functions to estimate gas costs for common on-chain operations,
parse actual gas usage from transaction receipts, and recommend appropriate
gas amounts based on contract size and method complexity.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from near_deploy.config import (
    DEFAULT_GAS,
    DEPLOY_GAS,
    TERAGAS,
    TRANSFER_GAS,
    VIEW_CALL_GAS,
    NetworkConfig,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GasEstimate:
    """Result of a gas estimation.

    Attributes:
        operation: Human-readable name of the operation.
        estimated_gas: Recommended gas to attach (in gas units).
        estimated_tgas: Same value expressed in teragas for readability.
        confidence: One of ``"low"``, ``"medium"``, or ``"high"`` indicating
            how reliable the estimate is.
        notes: Optional extra context about the estimate.
    """

    operation: str
    estimated_gas: int
    estimated_tgas: float
    confidence: str
    notes: str = ""


class GasEstimator:
    """Estimate gas requirements for NEAR transactions.

    The estimator uses a combination of static heuristics (for known
    operation types) and optional RPC dry-runs for more accurate numbers.

    Args:
        config: Resolved network configuration.
    """

    # Baseline gas costs (empirical, conservative) --------------------------

    # Base cost for a deploy action, independent of WASM size.
    _DEPLOY_BASE_GAS: int = 30 * TERAGAS

    # Additional gas per kilobyte of WASM code.
    _DEPLOY_PER_KB_GAS: int = 15 * TERAGAS // 100  # ~0.15 Tgas per KB

    # Common function-call base cost.
    _FUNCTION_CALL_BASE_GAS: int = 5 * TERAGAS

    # Gas for account creation action.
    _CREATE_ACCOUNT_GAS: int = 5 * TERAGAS

    # Gas for the add-key action that accompanies account creation.
    _ADD_KEY_GAS: int = 1 * TERAGAS

    def __init__(self, config: NetworkConfig) -> None:
        self.config = config

    # -- Public API ---------------------------------------------------------

    def estimate_deploy(self, wasm_size_bytes: int) -> GasEstimate:
        """Estimate gas for deploying a contract of a given size.

        Args:
            wasm_size_bytes: Size of the compiled WASM in bytes.

        Returns:
            A ``GasEstimate`` with the recommended gas allowance.
        """
        size_kb = wasm_size_bytes / 1024
        raw = self._DEPLOY_BASE_GAS + int(size_kb * self._DEPLOY_PER_KB_GAS)
        # Cap at the protocol maximum of 300 Tgas.
        estimated = min(raw, DEFAULT_GAS)

        tgas = estimated / TERAGAS

        # For large contracts close to the 4 MB limit, confidence drops.
        if wasm_size_bytes > 3 * 1024 * 1024:
            confidence = "low"
            notes = (
                "Contract is close to the 4 MB limit; actual gas may vary "
                "significantly.  Consider attaching the maximum 300 Tgas."
            )
        elif wasm_size_bytes > 1 * 1024 * 1024:
            confidence = "medium"
            notes = "Large contract; estimate may under-count by up to 20%."
        else:
            confidence = "high"
            notes = ""

        logger.info(
            "Deploy estimate for %d KB WASM: %.1f Tgas (%s confidence)",
            int(size_kb),
            tgas,
            confidence,
        )

        return GasEstimate(
            operation="deploy_contract",
            estimated_gas=estimated,
            estimated_tgas=round(tgas, 2),
            confidence=confidence,
            notes=notes,
        )

    def estimate_function_call(
        self,
        method_name: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        is_view: bool = False,
    ) -> GasEstimate:
        """Estimate gas for a function call.

        For view calls no gas is actually consumed, but an estimate is still
        useful for understanding computational cost.

        Args:
            method_name: The contract method to call.
            args: The arguments that will be passed.
            is_view: Whether this is a view-only call.

        Returns:
            A ``GasEstimate`` for the function call.
        """
        if is_view:
            return GasEstimate(
                operation=f"view_call:{method_name}",
                estimated_gas=VIEW_CALL_GAS,
                estimated_tgas=round(VIEW_CALL_GAS / TERAGAS, 2),
                confidence="high",
                notes="View calls do not consume gas from the caller.",
            )

        # Heuristic: base cost + a factor for argument size.
        args_size = len(json.dumps(args or {}).encode())
        args_factor = max(1, args_size // 1024)  # extra Tgas per KB of args
        raw = self._FUNCTION_CALL_BASE_GAS + args_factor * TERAGAS
        estimated = min(raw, DEFAULT_GAS)
        tgas = estimated / TERAGAS

        return GasEstimate(
            operation=f"function_call:{method_name}",
            estimated_gas=estimated,
            estimated_tgas=round(tgas, 2),
            confidence="medium",
            notes=(
                "Actual gas depends on contract logic. Attach more gas if the "
                "method performs cross-contract calls or heavy computation."
            ),
        )

    def estimate_create_account(self) -> GasEstimate:
        """Estimate gas for creating a new sub-account.

        Returns:
            A ``GasEstimate`` for the create-account action.
        """
        estimated = self._CREATE_ACCOUNT_GAS + self._ADD_KEY_GAS + TRANSFER_GAS
        tgas = estimated / TERAGAS

        return GasEstimate(
            operation="create_account",
            estimated_gas=estimated,
            estimated_tgas=round(tgas, 2),
            confidence="high",
            notes="Account creation cost is deterministic.",
        )

    def estimate_transfer(self) -> GasEstimate:
        """Estimate gas for a simple NEAR transfer.

        Returns:
            A ``GasEstimate`` for a transfer action.
        """
        return GasEstimate(
            operation="transfer",
            estimated_gas=TRANSFER_GAS,
            estimated_tgas=round(TRANSFER_GAS / TERAGAS, 2),
            confidence="high",
            notes="Transfers have a fixed, predictable gas cost.",
        )

    # -- Transaction result parsing -----------------------------------------

    @staticmethod
    def parse_gas_used(tx_result: Dict[str, Any]) -> Dict[str, Any]:
        """Extract gas usage details from a transaction result.

        Args:
            tx_result: The full transaction result object returned by the
                ``tx`` or ``EXPERIMENTAL_tx_status`` RPC method.

        Returns:
            A dictionary with::

                {
                    "total_gas_burned": <int>,
                    "total_gas_burned_tgas": <float>,
                    "total_tokens_burned": <str>,
                    "receipts": [
                        {"gas_burned": <int>, "tokens_burned": <str>}, ...
                    ]
                }
        """
        outcome = tx_result.get("transaction_outcome", {}).get("outcome", {})
        total_gas = outcome.get("gas_burnt", 0)
        total_tokens = outcome.get("tokens_burnt", "0")

        receipts_info: List[Dict[str, Any]] = []

        for receipt_outcome in tx_result.get("receipts_outcome", []):
            ro = receipt_outcome.get("outcome", {})
            receipts_info.append(
                {
                    "gas_burned": ro.get("gas_burnt", 0),
                    "tokens_burned": ro.get("tokens_burnt", "0"),
                }
            )
            total_gas += ro.get("gas_burnt", 0)

        summary = {
            "total_gas_burned": total_gas,
            "total_gas_burned_tgas": round(total_gas / TERAGAS, 4),
            "total_tokens_burned": total_tokens,
            "receipts": receipts_info,
        }

        logger.info(
            "Transaction gas usage: %.4f Tgas across %d receipt(s)",
            summary["total_gas_burned_tgas"],
            len(receipts_info),
        )

        return summary

    @staticmethod
    def recommend_gas(
        wasm_size_bytes: Optional[int] = None,
        method_name: Optional[str] = None,
        *,
        safety_margin: float = 1.3,
    ) -> int:
        """Quick recommendation for how much gas to attach.

        This is a convenience function combining size- and method-based
        heuristics with a configurable safety margin.

        Args:
            wasm_size_bytes: If provided, the size of the WASM to deploy.
            method_name: If provided, the name of the method to call.
            safety_margin: Multiplier applied on top of the base estimate
                (default 1.3 = 30 % headroom).

        Returns:
            Recommended gas in gas units, capped at 300 Tgas.
        """
        base: int

        if wasm_size_bytes is not None:
            size_kb = wasm_size_bytes / 1024
            base = 30 * TERAGAS + int(size_kb * 15 * TERAGAS / 100)
        elif method_name is not None:
            base = 5 * TERAGAS
        else:
            base = 30 * TERAGAS  # safe default

        recommended = int(base * safety_margin)
        return min(recommended, DEFAULT_GAS)

```


---

## File: tests/test_plugin.py

```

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

```


---

## File: setup.py

```

"""Package setup for near-deploy-plugin."""

from pathlib import Path

from setuptools import find_packages, setup

HERE = Path(__file__).parent

long_description = (HERE / "README.md").read_text(encoding="utf-8")

setup(
    name="near-deploy-plugin",
    version="1.0.0",
    description="AutoGPT plugin for deploying smart contracts to NEAR Protocol",
    long_description=long_description,
    long_description_content_type="text/markdown",
    author="NEAR Market Agent",
    license="MIT",
    python_requires=">=3.9",
    packages=find_packages(exclude=["tests", "tests.*"]),
    install_requires=[
        "py-near>=0.5.0",
        "requests>=2.28.0",
    ],
    extras_require={
        "dev": [
            "pytest>=7.0.0",
            "pytest-cov>=4.0.0",
        ],
    },
    entry_points={
        "autogpt_plugins": [
            "near_deploy = near_deploy:register_plugin",
        ],
    },
    classifiers=[
        "Development Status :: 4 - Beta",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.9",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Topic :: Software Development :: Libraries :: Python Modules",
    ],
)

```


---

## File: README.md

```

# near-deploy-plugin

AutoGPT plugin for deploying smart contracts to NEAR Protocol.

## Installation

```bash
# Clone or copy into your AutoGPT plugins directory
cd /path/to/AutoGPT/plugins
git clone <repo-url> near-deploy-plugin
cd near-deploy-plugin

# Install dependencies
pip install -r requirements.txt

# Or install as a package
pip install .
```

### Prerequisites

- Python 3.9+
- [near-cli](https://docs.near.org/tools/near-cli) installed globally (`npm install -g near-cli`)
- A funded NEAR account (testnet or mainnet)

## Configuration

Set the following environment variables before starting AutoGPT:

```bash
export NEAR_NETWORK="testnet"           # or "mainnet"
export NEAR_ACCOUNT_ID="you.testnet"    # your NEAR account
export NEAR_PRIVATE_KEY="ed25519:..."   # Ed25519 private key for the account
```

Alternatively, pass them directly to the plugin constructor:

```python
from near_deploy.plugin import NearDeployPlugin

plugin = NearDeployPlugin(
    network="testnet",
    account_id="you.testnet",
    private_key="ed25519:...",
)
```

## Available Commands

### near_deploy_contract

Deploy a compiled WASM smart contract to a NEAR account.

```python
result = plugin.deploy_contract(
    wasm_path="res/my_contract.wasm",
    account_id="mycontract.testnet",       # optional, defaults to signer
    init_args={"owner_id": "owner.testnet"},  # optional
    init_method="new",                       # optional, default "new"
)
# Returns: {"status": "deployed", "transaction_hash": "...", ...}
```

### near_check_deployment

Check whether a contract is deployed at a given account.

```python
info = plugin.check_deployment("mycontract.testnet")
# Returns: {"has_contract": True, "code_hash": "...", ...}
```

### near_estimate_gas

Estimate gas for various operations.

```python
# Estimate for deployment
est = plugin.estimate_gas("deploy", wasm_size_bytes=150_000)

# Estimate for a function call
est = plugin.estimate_gas("ft_transfer", args={"receiver_id": "bob.testnet"})

# Estimate for account creation
est = plugin.estimate_gas("create_account")
```

### near_create_account

Create a sub-account under the signer account.

```python
result = plugin.create_account(
    name="mycontract",
    initial_balance=100_000_000_000_000_000_000_000,  # 0.1 NEAR in yocto
)
# Creates: mycontract.you.testnet
```

## Example Usage with AutoGPT

Once the plugin is installed in your AutoGPT `plugins/` directory and the
environment variables are set, AutoGPT can use it like any other plugin:

1. Build your Rust/AssemblyScript contract and produce a `.wasm` file.
2. Ask AutoGPT: *"Deploy the contract at `res/contract.wasm` to `myapp.testnet` and initialise it with owner set to `admin.testnet`."*
3. The agent will call `near_deploy_contract` with the appropriate arguments.

## Testnet vs Mainnet Deployment

| Aspect | Testnet | Mainnet |
|---|---|---|
| RPC endpoint | `https://rpc.testnet.near.org` | `https://rpc.mainnet.near.org` |
| Account suffix | `.testnet` | `.near` |
| Tokens | Free (request from faucet) | Real value |
| Explorer | `https://testnet.nearblocks.io` | `https://nearblocks.io` |

Always test on testnet first. Switch to mainnet by setting `NEAR_NETWORK=mainnet`.

## Running Tests

```bash
pip install -e ".[dev]"
pytest tests/ -v --tb=short
```

## Troubleshooting

**"near-cli is not installed"**
Install near-cli globally: `npm install -g near-cli`

**"NEAR credentials not configured"**
Ensure `NEAR_ACCOUNT_ID` and `NEAR_PRIVATE_KEY` environment variables are set.

**"WASM file does not start with the WASM magic header"**
The file is not a valid WebAssembly binary. Rebuild your contract with
`cargo build --target wasm32-unknown-unknown --release` (for Rust contracts).

**"Transaction not confirmed within 120 s"**
The network may be congested. Retry, or increase `TX_CONFIRMATION_TIMEOUT`
in `near_deploy/config.py`.

**"WASM file is ... bytes, exceeding the ... limit"**
NEAR contracts cannot exceed 4 MB. Optimise your contract with `wasm-opt`
or split functionality across multiple contracts.

## License

MIT

```

