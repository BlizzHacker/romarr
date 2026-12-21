#!/usr/bin/env bash
# Throwaway MariaDB and PostgreSQL servers for tests/test_state_db_tls_integration.py.
#
#   db-tls-servers.sh certs DIR   write a test CA, a second (untrusted) CA, a
#                                 server certificate for "localhost" and one for
#                                 "wrong.test", both signed by the test CA
#   db-tls-servers.sh start DIR   start, per database, a TLS server with the
#                                 localhost certificate, a TLS server with the
#                                 wrong-host certificate and a server without
#                                 TLS, then wait until all six accept logins
#
# Everything is generated in the job and thrown away with the runner: the keys
# and the database passwords are test values, never real credentials. Images are
# pinned by digest. Ports are fixed (see the workflow's env).
set -euo pipefail

MARIADB_IMAGE="${MARIADB_IMAGE:-mariadb:11.4@sha256:a106fece95d9c406df814614fb6c7922df0687a04b38810c794223e12758eca0}"
POSTGRES_IMAGE="${POSTGRES_IMAGE:-postgres:17@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a}"
# The uid that runs mysqld and postgres in the official Debian-based images.
DB_UID=999

# One CA; extensions chosen to pass Python 3.13+'s VERIFY_X509_STRICT.
make_ca() {
  local dir="$1" name="$2"
  openssl req -x509 -new -newkey rsa:2048 -nodes -sha256 -days 2 \
    -keyout "$dir/$name.key" -out "$dir/$name.pem" -subj "/CN=ROMarr test $name" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" 2>/dev/null
}

# A server certificate for one DNS name, signed by the test CA.
make_server() {
  local dir="$1" name="$2" host="$3"
  openssl req -new -newkey rsa:2048 -nodes -sha256 -keyout "$dir/$name.key" \
    -out "$dir/$name.csr" -subj "/CN=$host" 2>/dev/null
  printf '%s\n' \
    "basicConstraints=critical,CA:FALSE" \
    "keyUsage=critical,digitalSignature,keyEncipherment" \
    "extendedKeyUsage=serverAuth" \
    "subjectKeyIdentifier=hash" \
    "authorityKeyIdentifier=keyid,issuer" \
    "subjectAltName=DNS:$host" > "$dir/$name.ext"
  openssl x509 -req -in "$dir/$name.csr" -CA "$dir/ca.pem" -CAkey "$dir/ca.key" \
    -CAcreateserial -days 2 -sha256 -extfile "$dir/$name.ext" -out "$dir/$name.pem" 2>/dev/null
  rm -f "$dir/$name.csr" "$dir/$name.ext"
}

certs() {
  local dir="$1"
  mkdir -p "$dir"
  make_ca "$dir" ca
  make_ca "$dir" untrusted-ca
  make_server "$dir" localhost localhost
  make_server "$dir" wronghost wrong.test
  openssl verify -CAfile "$dir/ca.pem" "$dir/localhost.pem" "$dir/wronghost.pem" >/dev/null
  if openssl verify -CAfile "$dir/untrusted-ca.pem" "$dir/localhost.pem" >/dev/null 2>&1; then
    echo "the untrusted CA must not verify the server certificate" >&2
    exit 1
  fi
}

# A directory holding one server's certificate and key, owned by the
# database user inside the container (PostgreSQL refuses a key anyone else
# can read).
server_dir() {
  local dir="$1" name="$2" out="$1/server-$2"
  mkdir -p "$out"
  cp "$dir/ca.pem" "$out/ca.pem"
  cp "$dir/$name.pem" "$out/server.pem"
  cp "$dir/$name.key" "$out/server.key"
  chmod 0644 "$out/ca.pem" "$out/server.pem"
  chmod 0600 "$out/server.key"
  sudo chown -R "$DB_UID:$DB_UID" "$out"
  printf '%s\n' "$out"
}

start_mariadb() {
  local container="$1" port="$2" tls_dir="$3"
  local args=()
  if [[ -n "$tls_dir" ]]; then
    args=(-v "$tls_dir:/tls:ro")
    set -- --ssl-ca=/tls/ca.pem --ssl-cert=/tls/server.pem --ssl-key=/tls/server.key
  else
    set -- --skip-ssl
  fi
  docker run -d --name "$container" -p "127.0.0.1:$port:3306" "${args[@]}" \
    -e MARIADB_ROOT_PASSWORD="$DB_ROOT_PASSWORD" -e MARIADB_DATABASE="$DB_NAME" \
    -e MARIADB_USER="$DB_USER" -e MARIADB_PASSWORD="$DB_PASSWORD" \
    --health-cmd "healthcheck.sh --connect --innodb_initialized" --health-interval 2s \
    "$MARIADB_IMAGE" "$@" >/dev/null
}

start_postgres() {
  local container="$1" port="$2" tls_dir="$3"
  local args=()
  if [[ -n "$tls_dir" ]]; then
    args=(-v "$tls_dir:/tls:ro")
    set -- -c ssl=on -c ssl_cert_file=/tls/server.pem -c ssl_key_file=/tls/server.key
  else
    set -- -c ssl=off
  fi
  docker run -d --name "$container" -p "127.0.0.1:$port:5432" "${args[@]}" \
    -e POSTGRES_DB="$DB_NAME" -e POSTGRES_USER="$DB_USER" -e POSTGRES_PASSWORD="$DB_PASSWORD" \
    --health-cmd "pg_isready -h 127.0.0.1 -U $DB_USER -d $DB_NAME" --health-interval 2s \
    "$POSTGRES_IMAGE" "$@" >/dev/null
}

wait_healthy() {
  local container
  for container in "$@"; do
    for _ in $(seq 1 90); do
      state=$(docker inspect --format '{{.State.Health.Status}}' "$container")
      [[ "$state" == healthy ]] && break
      if [[ "$(docker inspect --format '{{.State.Running}}' "$container")" != true ]]; then
        docker logs "$container" >&2 || true
        echo "$container stopped" >&2
        exit 1
      fi
      sleep 2
    done
    if [[ "$state" != healthy ]]; then
      docker logs "$container" >&2 || true
      echo "$container did not become healthy" >&2
      exit 1
    fi
  done
}

start() {
  local dir="$1"
  # DB_ROOT_PASSWORD is the caller's (masked) value: MariaDB's own random
  # root password would be printed into the container log.
  : "${DB_NAME:?}" "${DB_USER:?}" "${DB_PASSWORD:?}" "${DB_ROOT_PASSWORD:?}"
  : "${MARIADB_TLS_PORT:?}" "${MARIADB_WRONGHOST_PORT:?}" "${MARIADB_PLAIN_PORT:?}"
  : "${POSTGRES_TLS_PORT:?}" "${POSTGRES_WRONGHOST_PORT:?}" "${POSTGRES_PLAIN_PORT:?}"
  local good wrong
  good=$(server_dir "$dir" localhost)
  wrong=$(server_dir "$dir" wronghost)
  start_mariadb mariadb-tls "$MARIADB_TLS_PORT" "$good"
  start_mariadb mariadb-wronghost "$MARIADB_WRONGHOST_PORT" "$wrong"
  start_mariadb mariadb-plain "$MARIADB_PLAIN_PORT" ""
  start_postgres postgres-tls "$POSTGRES_TLS_PORT" "$good"
  start_postgres postgres-wronghost "$POSTGRES_WRONGHOST_PORT" "$wrong"
  start_postgres postgres-plain "$POSTGRES_PLAIN_PORT" ""
  wait_healthy mariadb-tls mariadb-wronghost mariadb-plain postgres-tls postgres-wronghost postgres-plain
}

case "${1:-}" in
  certs) certs "${2:?certificate directory}" ;;
  start) start "${2:?certificate directory}" ;;
  *) echo "usage: $0 certs|start DIR" >&2; exit 2 ;;
esac
