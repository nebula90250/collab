#!/bin/sh
# Starts a fresh Anvil node and deploys CollabToken + CollabEscrow from the default
# Anvil account (nonce 0 and 1), so their addresses are deterministic:
#   token  = 0x5FbDB2315678afecb367f032d93F642f64180aa3
#   escrow = 0xe7f1725E7734CE288F8367e1Bb143E90bb3F0512
# TOKEN_ADDRESS / ESCROW_ADDRESS are passed in by docker compose; if a different
# deployer key is used, the resulting addresses no longer match and the script fails
# with a clear message instead of silently leaving the backend pointed at nothing.
set -eu

RPC_URL="http://127.0.0.1:8545"
CHAIN_ID="${CHAIN_ID:-31337}"
TOKEN_ADDRESS="${TOKEN_ADDRESS:?TOKEN_ADDRESS is required}"
ESCROW_ADDRESS="${ESCROW_ADDRESS:?ESCROW_ADDRESS is required}"
ADMIN_ADDRESS="${ADMIN_ADDRESS:?ADMIN_ADDRESS is required}"
INITIAL_SUPPLY="${INITIAL_SUPPLY:-10000000000000000000000000}"
# Default Anvil account #0. Publicly known test key - local use only.
DEPLOYER_PRIVATE_KEY="${DEPLOYER_PRIVATE_KEY:-0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80}"

lower() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | tr -d '\r\n'
}

echo "[chain] starting anvil on :8545 (chain id $CHAIN_ID)"
anvil --host 0.0.0.0 --port 8545 --chain-id "$CHAIN_ID" --silent &
ANVIL_PID=$!
trap 'kill "$ANVIL_PID" 2>/dev/null || true' EXIT INT TERM

echo "[chain] waiting for RPC"
until cast chain-id --rpc-url "$RPC_URL" >/dev/null 2>&1; do
  sleep 0.2
done

deploy_contract() {
  expected="$1"
  shift
  echo "[chain] deploying $1 (expected $expected)"
  out=$(forge create --broadcast --rpc-url "$RPC_URL" --private-key "$DEPLOYER_PRIVATE_KEY" "$@" 2>&1)
  printf '%s\n' "$out"
  actual=$(printf '%s\n' "$out" | sed -n 's/^Deployed to: //p' | tail -n 1)
  if [ -z "$actual" ]; then
    echo "[chain] ERROR: could not read the deployed address from forge output" >&2
    exit 1
  fi
  if [ "$(lower "$actual")" != "$(lower "$expected")" ]; then
    echo "[chain] ERROR: contract deployed at $actual, but $expected was expected." >&2
    echo "[chain] Put $actual into .env, or use the default Anvil deployer key." >&2
    exit 1
  fi
}

# Anvil starts from an empty state, so both contracts normally need deploying.
if [ "$(cast code "$TOKEN_ADDRESS" --rpc-url "$RPC_URL")" = "0x" ]; then
  deploy_contract "$TOKEN_ADDRESS" \
    src/CollabToken.sol:CollabToken \
    --constructor-args "$INITIAL_SUPPLY"
fi

if [ "$(cast code "$ESCROW_ADDRESS" --rpc-url "$RPC_URL")" = "0x" ]; then
  deploy_contract "$ESCROW_ADDRESS" \
    src/FreelanceEscrow.sol:CollabEscrow \
    --constructor-args "$TOKEN_ADDRESS" "$ADMIN_ADDRESS"
fi

if [ "$(cast code "$TOKEN_ADDRESS" --rpc-url "$RPC_URL")" = "0x" ] \
  || [ "$(cast code "$ESCROW_ADDRESS" --rpc-url "$RPC_URL")" = "0x" ]; then
  echo "[chain] ERROR: contracts are missing at the configured addresses" >&2
  exit 1
fi

echo "[chain] ready: token=$TOKEN_ADDRESS escrow=$ESCROW_ADDRESS"
wait "$ANVIL_PID"
