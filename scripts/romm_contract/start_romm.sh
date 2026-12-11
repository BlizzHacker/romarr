#!/usr/bin/env bash
# Start a throwaway RomM (plus its MariaDB) for the RomM contract check.
#
#   start_romm.sh IMAGE_TAG WORK_DIR [PORT]
#
# IMAGE_TAG is a tag of rommapp/romm (5.5.2, 5.6.0-beta.1, nightly, ...).
# WORK_DIR receives the seeded library, so the contract knows what RomM should
# find. Nothing here needs a secret: the database and the signing key are
# random per run and die with the containers. stop_romm.sh tears it down.
set -euo pipefail

tag=${1:?usage: start_romm.sh IMAGE_TAG WORK_DIR [PORT]}
work=${2:?usage: start_romm.sh IMAGE_TAG WORK_DIR [PORT]}
port=${3:-8089}
image="rommapp/romm:${tag}"
net=romm-contract
db_pass=$(openssl rand -hex 16)
secret=$(openssl rand -hex 32)

case "$tag" in
  *[!A-Za-z0-9._-]*|"") echo "refusing odd RomM tag '$tag'" >&2; exit 2 ;;
esac

mkdir -p "$work/library/roms/nes" "$work/library/roms/gba" \
         "$work/library/bios/gba" "$work/assets" "$work/resources" "$work/config"
# Tiny files with distinct bytes, so RomM hashes them and the hashes differ.
printf 'NES\x1aROMarr contract nes' > "$work/library/roms/nes/Contract Test Game (USA).nes"
printf 'ROMarr contract gba rom' > "$work/library/roms/gba/Another Contract Game (USA).gba"
printf 'ROMarr contract gba bios' > "$work/library/bios/gba/gba_bios.bin"
# RomM runs as uid 1000 inside the image and has to write its own folders.
chmod -R a+rwX "$work"

docker network inspect "$net" >/dev/null 2>&1 || docker network create "$net" >/dev/null
docker rm -f romm-contract romm-contract-db >/dev/null 2>&1 || true

docker run -d --name romm-contract-db --network "$net" \
  -e MARIADB_ROOT_PASSWORD="$db_pass" -e MARIADB_DATABASE=romm \
  -e MARIADB_USER=romm -e MARIADB_PASSWORD="$db_pass" \
  --health-cmd "healthcheck.sh --connect --innodb_initialized" \
  --health-interval 5s --health-retries 30 \
  mariadb:11 >/dev/null

for _ in $(seq 1 60); do
  state=$(docker inspect -f '{{.State.Health.Status}}' romm-contract-db)
  [[ "$state" = healthy ]] && break
  sleep 2
done
[[ "$state" = healthy ]] || { docker logs romm-contract-db | tail -40; echo "MariaDB never became healthy" >&2; exit 1; }

docker pull -q "$image" >/dev/null
docker run -d --name romm-contract --network "$net" -p "127.0.0.1:${port}:8080" \
  -e DB_HOST=romm-contract-db -e DB_NAME=romm -e DB_USER=romm -e DB_PASSWD="$db_pass" \
  -e ROMM_AUTH_SECRET_KEY="$secret" \
  -e HASHEOUS_API_ENABLED=false -e IPV4_ONLY=true \
  -v "$work/library:/romm/library" -v "$work/assets:/romm/assets" \
  -v "$work/resources:/romm/resources" -v "$work/config:/romm/config" \
  "$image" >/dev/null

for _ in $(seq 1 90); do
  if curl -fs -o /dev/null "http://127.0.0.1:${port}/api/heartbeat"; then
    echo "RomM ${tag} is up on port ${port}"
    docker inspect -f '{{.Image}}' romm-contract
    exit 0
  fi
  sleep 2
done
docker logs romm-contract 2>&1 | tail -60
echo "RomM ${tag} did not answer its heartbeat" >&2
exit 1
