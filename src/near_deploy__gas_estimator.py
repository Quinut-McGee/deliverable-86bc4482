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
