# Fallback chain image for networks where `forge build` cannot download solc
# from binaries.soliditylang.org during `docker build`.
# The project's own chain/Dockerfile is used by default; this file only
# replaces the compiler download source with the official GitHub release.
FROM curlimages/curl:8.11.1 AS solc
RUN curl -fsSL -o /tmp/solc \
    https://github.com/ethereum/solidity/releases/download/v0.8.24/solc-static-linux

FROM ghcr.io/foundry-rs/foundry:v1.1.0

WORKDIR /contracts

COPY --chown=foundry:foundry contracts/ ./
COPY --from=solc --chmod=755 /tmp/solc /tmp/solc-bin
ENV FOUNDRY_SOLC=/tmp/solc-bin
RUN forge build --offline

COPY --chown=foundry:foundry chain/entrypoint.sh /tmp/chain-entrypoint.sh
RUN sed 's/\r$//' /tmp/chain-entrypoint.sh > /tmp/chain-entrypoint && chmod +x /tmp/chain-entrypoint

EXPOSE 8545

ENTRYPOINT ["/tmp/chain-entrypoint"]
