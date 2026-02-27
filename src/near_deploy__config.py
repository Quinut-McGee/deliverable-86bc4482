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
