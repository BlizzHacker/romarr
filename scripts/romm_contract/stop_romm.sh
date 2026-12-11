#!/usr/bin/env bash
# Tear down what start_romm.sh started.
set -u
docker rm -f romm-contract romm-contract-db >/dev/null 2>&1 || true
docker network rm romm-contract >/dev/null 2>&1 || true
