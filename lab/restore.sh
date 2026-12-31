#!/usr/bin/env bash
# Everything, including the cluster, lives inside a new private directory.
set -euo pipefail
umask 077
if ! command -v initdb >/dev/null; then
  if command -v pg_config >/dev/null && [[ -x "$(pg_config --bindir)/initdb" ]]; then
    export PATH="$(pg_config --bindir):$PATH"
  else
    bin=$(python3 -c 'import importlib.util,pathlib;print(pathlib.Path(importlib.util.find_spec("pgserver").origin).parent/"pginstall/bin")')
    export PATH="$bin:$PATH"
  fi
fi
work=$(mktemp -d /tmp/pg-proof.XXXXXXXX)
export PGHOST=127.0.0.1 PGUSER=proof PGDATABASE=postgres
PGPORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
export PGPORT PGPASSFILE="$work/pgpass"
python3 -c 'import secrets; print(secrets.token_hex(24))' > "$work/key"
echo "127.0.0.1:$PGPORT:*:proof:$(cat "$work/key")" > "$PGPASSFILE"
unset PGSERVICE PGPASSWORD PGOPTIONS
trap 'pg_ctl -D "$work/data" -m fast -w stop >/dev/null 2>&1 || true; rm -rf "$work"' EXIT
initdb -D "$work/data" -U proof -A scram-sha-256 --pwfile="$work/key" --no-locale -E UTF8 >/dev/null
# Short-lived loopback listener with a random password and private pgpass file.
pg_ctl -D "$work/data" -l "$work/server.log" -o "-c listen_addresses=127.0.0.1 -p $PGPORT -c unix_socket_directories=''" -w start >/dev/null || { cat "$work/server.log"; exit 1; }
echo "UTC=$(date -u +%FT%TZ) isolated PostgreSQL logical restore"
psql -XAtc 'SHOW server_version'
createdb source_db
psql -X -v ON_ERROR_STOP=1 -d source_db <<'SQL'
CREATE TABLE tenants(id integer PRIMARY KEY);
INSERT INTO tenants VALUES (1),(2);
CREATE TABLE receipts(id bigint PRIMARY KEY, tenant integer REFERENCES tenants(id), amount integer CHECK (amount >= 0));
INSERT INTO receipts SELECT i, 1 + i%2, i*13 FROM generate_series(1,10000) i;
SQL
fingerprint() {
  psql -XqAt -v ON_ERROR_STOP=1 -d "$1" -c 'COPY (SELECT * FROM receipts ORDER BY id) TO STDOUT' | sha256sum | cut -d' ' -f1
}
before=$(fingerprint source_db)
pg_dump -Fc --no-owner -d source_db -f "$work/base.dump"
psql -X -v ON_ERROR_STOP=1 -d source_db -c 'DELETE FROM receipts WHERE tenant = 1'
[[ $(fingerprint source_db) != "$before" ]]
start=$(date +%s%N)
createdb recovery_db
pg_restore --exit-on-error --single-transaction --no-owner -d recovery_db "$work/base.dump"
after=$(fingerprint recovery_db)
[[ "$after" == "$before" ]]
[[ $(psql -XAt -d recovery_db -c "SELECT count(*) FROM receipts") == 10000 ]]
psql -XAt -v ON_ERROR_STOP=1 -d recovery_db <<'SQL'
SELECT tenant, count(*), sum(amount) FROM receipts GROUP BY tenant ORDER BY tenant;
DO $$ BEGIN
  INSERT INTO receipts VALUES(10001,3,10);
  RAISE EXCEPTION 'foreign key missing';
EXCEPTION WHEN foreign_key_violation THEN NULL;
END $$;
SQL
echo "source_sha256=$before restored_sha256=$after"
echo "PASS rows=10000 fk=verified local_restore_and_check_ms=$(( ($(date +%s%N)-start)/1000000 ))"
psql -Xq -v ON_ERROR_STOP=1 -d recovery_db -f lab/migration.sql
