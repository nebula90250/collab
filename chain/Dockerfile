# Local EVM node (Anvil) with the Collab contracts deployed on startup.
# Build context is the repository root (see docker-compose.yml).
FROM ghcr.io/foundry-rs/foundry:v1.1.0

WORKDIR /contracts

COPY contracts/ ./

# Compile at image build time so container startup does not depend on solc downloads.
RUN forge build

COPY chain/entrypoint.sh /tmp/chain-entrypoint.sh
RUN sed 's/\r$//' /tmp/chain-entrypoint.sh > /tmp/chain-entrypoint && chmod +x /tmp/chain-entrypoint

EXPOSE 8545

ENTRYPOINT ["/tmp/chain-entrypoint"]
