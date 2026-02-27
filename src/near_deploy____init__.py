"""AutoGPT plugin for deploying smart contracts to NEAR Protocol.

This plugin provides capabilities for compiling, deploying, and managing
smart contracts on the NEAR blockchain, supporting both testnet and mainnet.
"""

from near_deploy.plugin import NearDeployPlugin

__version__ = "1.0.0"
__all__ = ["NearDeployPlugin"]


def register_plugin() -> NearDeployPlugin:
    """Register and return the NEAR Deploy plugin instance.

    This is the entry point called by AutoGPT's plugin loader. It creates
    a configured instance of the plugin ready for use.

    Returns:
        NearDeployPlugin: A fully initialized plugin instance.
    """
    return NearDeployPlugin()
