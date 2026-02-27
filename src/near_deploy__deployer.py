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
