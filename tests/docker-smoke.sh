#!/usr/bin/env bash
# Requires Linux Docker Engine, Compose v2 and the Net-SNMP CLI.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
export JWATCH_CONFIG_FILE="$work/config.yaml"
export JWATCH_STATE_DIR="$work/saved state"
# Exercise Compose's .env interpolation without inheriting the caller's IDs.
unset JWATCH_UID JWATCH_GID
export JWATCH_TRAP_PORT=${JWATCH_TRAP_PORT:-16200}
export JWATCH_BIND_IP=${JWATCH_BIND_IP:-$(hostname -I | awk '{print $1}')}
project="jwatch-test-$$"
# Reproduce an owner-only checkout without changing the developer's working tree.
src="$work/src"
mkdir -p "$src/jwatch"
cp compose.yaml Dockerfile .dockerignore requirements.txt known_hosts.example \
    monitor.py port-trap.py snmptrapd.conf "$src/"
cp jwatch/*.py "$src/jwatch/"
chmod 0700 "$src/jwatch"
chmod 0600 "$src"/jwatch/*.py "$src"/{monitor.py,port-trap.py,snmptrapd.conf}
set_ids() { printf 'JWATCH_UID=%s\nJWATCH_GID=%s\n' "$1" "$2" > "$src/.env"; }
compose() { docker compose --env-file "$src/.env" -f "$src/compose.yaml" -p "$project" "$@"; }
set_ids 23456 100
cleanup() {
    compose logs --no-color || true
    compose down || true
    chmod u+w "$JWATCH_STATE_DIR" || true
    rm -rf -- "$work"
}
trap cleanup EXIT
mkdir "$JWATCH_STATE_DIR"
cat > "$JWATCH_CONFIG_FILE" <<EOF
host: "$JWATCH_BIND_IP"
switch_name: smoke
trap_community: smoke-only
# Deliberately omit the polling community to exercise failure logging.
EOF
chmod 0600 "$JWATCH_CONFIG_FILE"
chmod 0700 "$JWATCH_STATE_DIR"

wait_for_log() {
    for attempt in {1..30}; do
        if compose logs --no-color "$1" 2>&1 | grep -F "$2" >/dev/null; then return 0; fi
        sleep 1
    done
    echo "Missing $1 log: $2" >&2
    return 1
}
send_trap() {
    snmptrap -m '' -v 2c -c smoke-only "udp:$JWATCH_BIND_IP:$JWATCH_TRAP_PORT" 12345 "$@"
}
link_up() {
    send_trap .1.3.6.1.6.3.1.1.5.4 .1.3.6.1.2.1.31.1.1.1.1.12 s ge-0/0/1
}

compose config -q
# Different IDs catch transposed settings. Debian already has a group with GID 100.
compose build monitor
docker run --rm jwatch:local python -c '
import os, pwd
account = pwd.getpwnam("jwatch")
home = os.stat(account.pw_dir)
assert (account.pw_uid, account.pw_gid) == (23456, 100)
assert (os.geteuid(), os.getegid()) == (23456, 100)
assert (home.st_uid, home.st_gid) == (23456, 100)
'
for service in monitor snmptrapd; do
    compose run --rm --no-deps "$service" python -c '
import os
assert (os.geteuid(), os.getegid()) == (23456, 100)
'
done

# Rebuild with the IDs owning the private bind mounts for the full service test.
set_ids "$(id -u)" "$(id -g)"
compose build snmptrapd
# Exercise imports and the template as a UID unrelated to the builder and image user.
compose run --rm --no-deps --user 12345:12345 monitor python -c '
import runpy
import jwatch.runner
import monitor
runpy.run_path("/app/port-trap.py")
assert "smoke-only" in jwatch.runner.trap_config("smoke-only")
'
compose up -d --no-build --pull never
for service in monitor snmptrapd; do
    wait_for_log "$service" "effective uid=$(id -u) gid=$(id -g)"
    wait_for_log "$service" "config path=/config/config.yaml uid=$(id -u) gid=$(id -g) mode=0600"
    wait_for_log "$service" "data path=/data uid=$(id -u) gid=$(id -g) mode=0700"
done
wait_for_log monitor "Poll failed"
wait_for_log snmptrapd "Starting snmptrapd"
sleep 1
link_up
wait_for_log snmptrapd "type=link port=ge-0/0/1 status=UP"
send_trap .1.3.6.1.2.1.105.0.1 .1.3.6.1.2.1.105.1.1.1.6.1.8 i 4
wait_for_log snmptrapd "type=poe port=1.8 status=fault"
test -s "$JWATCH_STATE_DIR/smoke_traps.json"
# Upgrade from the single-switch format while keeping the original name and history.
# Both targets deliberately lack polling credentials. No live switch is contacted.
cat > "$JWATCH_CONFIG_FILE" <<EOF
trap_community: smoke-only
switches:
  - host: "$JWATCH_BIND_IP"
    switch_name: smoke
  - host: "192.0.2.222"
    switch_name: second
EOF
compose up -d --force-recreate --no-build --pull never
wait_for_log monitor "Poll failed for 192.0.2.222"
wait_for_log snmptrapd "Starting snmptrapd"
sleep 1
link_up
wait_for_log snmptrapd "Duplicate trap"
cp "$JWATCH_STATE_DIR/smoke_traps.json" "$work/saved.json"
chmod 0500 "$JWATCH_STATE_DIR"
send_trap .1.3.6.1.6.3.1.1.5.3 .1.3.6.1.2.1.2.2.1.1.12 i 12
wait_for_log snmptrapd "State directory is not writable: /data"
cmp "$work/saved.json" "$JWATCH_STATE_DIR/smoke_traps.json"
chmod 0700 "$JWATCH_STATE_DIR"
send_trap .1.3.6.1.6.3.1.1.5.3 .1.3.6.1.2.1.31.1.1.1.1.12 s ge-0/0/1
wait_for_log snmptrapd "type=link port=ge-0/0/1 status=DOWN"
test ! -e "$JWATCH_STATE_DIR/second_traps.json"
echo "Verified UDP forwarding, upgrade, switch isolation, persistence and recovery."
