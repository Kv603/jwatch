# jwatch

jwatch watches one Junos switch for link and Power over Ethernet (PoE) changes. It accepts SNMPv2c traps on the Docker host’s IPv4 address, **UDP 16200** by default. A scheduled poll backs up the listener in case a trap goes missing. Both processes log events and can notify Slack, MQTT/Telegraf and IoTPlotter.

| Compose service | Job |
| --- | --- |
| `snmptrapd` | Net-SNMP listens continuously and runs `port-trap.py` for each authorized trap. |
| `monitor` | Runs `monitor.py` once at startup, then waits `check_interval_seconds` after each run before polling again. The default is 60 seconds. |

## Start with Docker Compose

Use Docker Engine with Linux containers and Compose v2. The example switch is `192.0.2.10`. The Docker host is `192.0.2.20`. Substitute your actual addresses and two different community strings throughout.

1. Create the local files from the project directory. Run these commands once as the user who will own the state files.

   ```sh
   umask 077
   cp config.yml.dist config.yaml
   cp .env.example .env
   mkdir -p data
   id -u
   id -g
   ```

2. Edit `config.yaml`. For a first run, leave the notification credentials empty so events go only to the logs. The two community values below are examples to replace.

   ```yaml
   host: 192.0.2.10
   switch_name: edge-sw
   community: "replace-poll-key"
   trap_community: "replace-trap-key"
   check_interval_seconds: 60
   flap_limit: 2
   ```

   `host` is the polling target and expected sender. Set `trap_source` separately if the switch sends from another address. Use an IPv4 address or a hostname resolvable inside the container. Choose a stable `switch_name` for filenames and alerts. Without one, jwatch uses `host`.

3. Edit `.env`. Set `JWATCH_UID` and `JWATCH_GID` to the numeric IDs printed above. Both services need to read the configuration and write to the same folder. The defaults are 1000 and 1000. Set `JWATCH_BIND_IP` to a management IP assigned to your Docker host if possible. The default `0.0.0.0` publishes on every IPv4 interface.

   ```dotenv
   JWATCH_STATE_DIR=./data
   JWATCH_BIND_IP=192.0.2.20
   JWATCH_TRAP_PORT=16200
   ```

4. Build and start the services. The listener can receive traps even if the monitor has yet to reach the switch.

   ```sh
   docker compose config -q
   docker compose up -d --build
   docker compose ps
   docker compose logs -f --tail=100
   ```

Allow inbound UDP 16200 **only from the expected switch** at the network or Docker host firewall. Permit outbound UDP 161 for SNMP polling. SNMPv2c communities travel in clear text. Use a trusted management network. The container always listens on UDP 16200 internally. If you change `JWATCH_TRAP_PORT`, use that host port on Junos too.

### Keep the JSON files on the host

`JWATCH_STATE_DIR` is a [bind mount](https://docs.docker.com/engine/storage/bind-mounts/). The default `./data` is relative to `compose.yaml`. An absolute path such as `/srv/jwatch/state` works too. Create it on the Docker host before starting. Use a local filesystem that supports file locks and atomic replacement.

| Host file | Contents |
| --- | --- |
| `edge-sw.json` | Latest successful interface inventory, keyed by base interface name. |
| `edge-sw_traps.json` | Last observed link, PoE and power threshold states, timestamps and hourly flap counts. |
| `edge-sw.lock` | Coordinates updates between processes. Leave it in place. |

Both containers see this directory at `/data`. Recreating containers leaves these files intact. To relocate existing state, stop both services, copy the files with their permissions, change `JWATCH_STATE_DIR`, then run `docker compose up -d --force-recreate`. An empty directory starts a new baseline. The configuration is a separate read-only mount, selected by `JWATCH_CONFIG_FILE`.

Keep `config.yaml`, `.env`, SSH keys and runtime data out of Git. The default locations are ignored. Place custom credential and state paths outside the repository or add them to your local excludes. Recreate both services after editing mounted files, especially after changing the trap community.

## Configure Junos

These examples target a PoE-capable EX switch. Review existing configuration and inherited settings first. Run the following from operational mode.

```text
show configuration snmp | display set
show configuration interfaces | display inheritance | match no-traps
show configuration poe | display set
show poe notification-control
```

### Send link and PoE traps to the Docker host

Use a new [trap group](https://www.juniper.net/documentation/us/en/software/junos/network-mgmt/topics/topic-map/snmp-traps.html). Its name becomes the SNMPv2c trap community and must match `trap_community`. jwatch accepts 1–32 letters, digits, dots, underscores or hyphens. The [destination port](https://www.juniper.net/documentation/us/en/software/junos/cli-reference/topics/ref/statement/destination-port-edit-snmp.html) belongs to that group. The target is the **Docker host**, never the container’s private address.

```text
configure
set snmp trap-group replace-trap-key version v2
set snmp trap-group replace-trap-key destination-port 16200
set snmp trap-group replace-trap-key targets 192.0.2.20
set poe notification-control fpc 0
```

- Leave the [categories](https://www.juniper.net/documentation/us/en/software/junos/cli-reference/topics/ref/statement/categories-edit-snmp.html) unset on this new group so it can forward link and PoE notifications. A group limited to `categories link` can exclude PoE. Other traps may arrive. The handler ignores unsupported notification OIDs.
- Junos normally generates link-up and link-down traps on physical interfaces. Check for [`no-traps` overrides](https://www.juniper.net/documentation/us/en/software/junos/network-mgmt/topics/topic-map/junos-os-snmp-faqs.html). If an explicit override on a test port should be removed, use `delete interfaces ge-0/0/1 no-traps` in configuration mode. Handle inherited overrides at their source.
- On [supported EX models](https://www.juniper.net/documentation/us/en/software/junos/poe/poe.pdf#page=44), FPC 0 is a standalone switch or member 0. Repeat the notification command for each relevant member or line card. Remove an explicit `disable` on that entry if present. This option enables notifications. The tested port must also support and have PoE enabled.
- If the switch needs a consistent source, `set snmp trap-options source-address 192.0.2.10` selects an address already assigned to it. This affects **all** trap groups. Alternatively, configure jwatch’s `trap_source` to match the actual sender.

### Permit polling and check the configuration

For SNMP polling, use a separate [read-only community](https://www.juniper.net/documentation/us/en/software/junos/network-mgmt/topics/topic-map/snmp-communities.html) matching `community`. Restrict it to the source address the switch sees for polls. Skip these two lines if using an existing authorized community or PyEZ.

```text
set snmp community replace-poll-key authorization read-only
set snmp community replace-poll-key clients 192.0.2.20/32
```

Review the changes in configuration mode. Commit only after confirming the target, credentials and any changes affecting existing receivers.

```text
show | compare
commit check
commit
run show poe notification-control
run show poe interface
run show snmp mib walk 1.3.6.1.2.1.105.1.1.1.6
```

Look for notification status `ON` on the intended member. Check `docker compose logs -f snmptrapd monitor` while connecting and disconnecting a device on a spare test port. Verify the switch source IP, event type and port. A power change and a link change are separate events. A switch may omit a PoE notification when the port enters the searching state.

## What the Python scripts do

### monitor.py

A direct invocation performs **one poll and exits**. The Compose scheduler owns the interval. A failed poll logs to stderr, exits nonzero, and leaves the scheduler running for the next attempt. No responding interfaces, missing credentials and failed state saves count as failures. Missing readings never imply a down port.

- **SNMPv2c** is selected when `username` is empty. PySNMP reads uptime and walks interface names, descriptions, administrative and operational states and last-change ticks. Names containing a slash but no dot qualify. The inventory retains the numeric interface index for traps.
- **Junos PyEZ** is selected by a nonempty `username`. Supply `password` and enable NETCONF over SSH on the switch. The default `netconf_port` is 22. Set it to 830 for the dedicated NETCONF port if needed. Set `JWATCH_KNOWN_HOSTS` in `.env` to a verified SSH known-hosts file. Host key verification defaults to on. PyEZ reads physical `ge-`, `xe-` and `et-` ports and requests a local SNMP MIB walk for PoE. The login needs permission to run those commands. A failed PyEZ connection does not switch to SNMP.
- **PoE fallback** uses the [RFC 3621](https://www.rfc-editor.org/rfc/rfc3621.html#section-5) detection status indexed by power group and port. If that table is unavailable, the monitor warns on stderr and continues monitoring links. A zero or missing wattage reading cannot establish a power failure.

The original standalone poller updated JSON and never populated its notification buffers. This version adds fallback alerts. It uses stable configured names instead of deriving filenames from the switch’s reported hostname. To reuse old files, back them up and use their filename prefix as `switch_name`.

### port-trap.py and alert rules

`snmptrapd` authorizes the community and supplies the sender, transport address and numeric variable bindings to `port-trap.py` on standard input. The script checks the sender and matches the exact notification OID. It uses `ifName` or looks up `ifIndex` in the inventory. Before the first poll it can report a numeric interface index.

| Notification | OID | Meaning |
| --- | --- | --- |
| linkDown / linkUp | `1.3.6.1.6.3.1.1.5.3` / `.4` | Operational link state changed. |
| PoE port | `1.3.6.1.2.1.105.0.1` | Disabled, searching, delivering power, fault, test or other fault. |
| PoE threshold | `1.3.6.1.2.1.105.0.2` / `.3` | Group usage exceeded or cleared the threshold. Trap only. |

PoE group and port numbers are independent of the Ethernet interface index. jwatch reports them directly. A PoE event cannot mark a link down or increment its flap count.

When a port switches between `searching` and `otherFault` in either direction, jwatch logs the change and updates the saved state without sending a notification. This applies to both traps and polls. Transitions involving `fault` or `deliveringPower` still alert normally.

The first poll silently records each new state. A genuine trap can alert before that baseline. Afterward, the first observation of a change wins. For example, if a poll sees a down port before a delayed linkDown trap, only the poll alerts. Outages shorter than the polling interval can go unnoticed if both traps are lost.

With `flap_limit: 2`, the third link transition on a port during a clock hour carries a flapping warning. Further link alerts on that port are muted until the next hour. State still updates. Use `0` to disable muting.

### Optional notifications

Set only the destinations you need. In Docker, `localhost` refers to the container itself.

| Destination | Settings | Output |
| --- | --- | --- |
| Slack | `slack_token`, `slack_channel` | Switch, port, status, source and previous duration when known. |
| MQTT | `mqtt_host`, `mqtt_port`, `mqtt_topic` | JSON measurements `port_trap`, `poe_port` and `poe_budget`. The built-in client uses plain MQTT. |
| IoTPlotter | `iot_api_key`, `iot_feed_id` | Link values 0 up, −2 down, −3 flapping down. Separate PoE series carry detection codes 1–6 or threshold flags 1/0. |

Each destination gets one delivery attempt per unmuted transition. State is saved before sending. Delivery errors are logged and do not prevent attempts to the other destinations. Failed deliveries are not queued for replay.

## Diagnose problems

```sh
docker compose logs --tail=100 monitor snmptrapd
docker compose exec monitor sh -c 'id && ls -ld /data && ls -l /data'
docker compose port --protocol udp snmptrapd 16200
```

- **Poll failed** — Check the host, read credentials, source address allowed by Junos and access to UDP 161 or the configured NETCONF port. A missing PoE table alone produces a warning.
- **No events** — Check the published UDP port, firewall, matching group name and `trap_source`. On Docker setups that translate source addresses, check the address reported by the listener before changing the allowed sender.
- **Cannot write JSON** — Check the logged path, UID/GID, directory permissions, free space and whether the mount is read-only. jwatch uses a per-switch lock and replaces each file atomically. A failed replacement preserves the prior version of that file. Repair invalid state from a backup while both services are stopped.
- **Missing notification** — Look for duplicate, muted, stale or delivery error messages. Verify destination settings. Neither script requires a syslog socket or verbose mode for normal events and errors.

## Run and test without a switch

For local use on Linux, use Python 3.11 or 3.12 with `venv`. Run `sh setup.sh` as the service account. Edit `config.yaml` before running `.venv/bin/python monitor.py --config config.yaml -v` against a switch. The optional `juniper-monitor.service` assumes this checkout is at `/home/jwatch` and runs once per start. Use only one scheduler per switch.

The test suite uses a local SNMP responder and temporary storage. It needs no real switch or notification credentials.

```sh
.venv/bin/python -m unittest discover -s tests -v
```

On Linux with Docker Compose and the Net-SNMP `snmptrap` command, run `bash tests/docker-smoke.sh` from an unprivileged Docker account. It uses an isolated Compose project, sends synthetic link and PoE traps to the Docker host, checks a deliberate polling failure, recreates the containers and verifies duplicate suppression. Use `JWATCH_TRAP_PORT=16201 bash tests/docker-smoke.sh` if UDP 16200 is in use. GitHub Actions runs both suites.
