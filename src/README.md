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
