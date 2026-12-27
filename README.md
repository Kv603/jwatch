# jwatch

jwatch monitors link and Power over Ethernet (PoE) changes on one or more Junos switches. It accepts SNMPv2c traps on the Docker host’s IPv4 address, **UDP 16200** by default. Scheduled polls catch changes missed by the listener. Each switch has its own event history, polling health, and Slack message. Port alerts also support MQTT/Telegraf and IoTPlotter.

| Compose service | Job |
| --- | --- |
| `snmptrapd` | Net-SNMP listens continuously and runs `port-trap.py` for each authorized trap. |
| `monitor` | Polls the configured switches at startup, then waits `check_interval_seconds` after each round before polling again. The default is 60 seconds. |

## Start with Docker Compose

Use Docker Engine with Linux containers and Compose v2. The example switches are `192.0.2.10` and `192.0.2.12`. The Docker host is `192.0.2.20`. Substitute your addresses and two different community strings throughout.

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
   community: "replace-poll-key"
   trap_community: "replace-trap-key"
   check_interval_seconds: 60
   flap_limit: 2
   failure_threshold: 2
   switches:
     - host: 192.0.2.10
       switch_name: edge-sw
     - host: 192.0.2.12
       switch_name: lab-sw
       trap_source: 192.0.2.13
   ```

   Each entry inherits top-level settings. Use a unique IPv4 `host` for polling. Omit `trap_source` unless the switch sends traps from a different IPv4 address. Here, only `192.0.2.13` may send traps on behalf of `lab-sw`. The optional `switch_name` is the shortname in Slack and the filename prefix. Both default to `host`.

3. Edit `.env`. Set `JWATCH_UID` and `JWATCH_GID` to the numeric IDs printed above. Compose passes both as [build arguments](https://docs.docker.com/reference/compose-file/build/#args) for the image’s `jwatch` account and sets the same IDs for both running services. Each ID defaults to 1000. Choose a non-root UID unused in the base image. The build reuses an existing group with the requested GID if present.

   Both services need to read the configuration and write to the same folder. Set `JWATCH_BIND_IP` to a management IP assigned to your Docker host if possible. The default `0.0.0.0` publishes on every IPv4 interface.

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

   After changing either ID, run `docker compose up -d --build --force-recreate`. The build leaves ownership of your host files unchanged. Exported shell variables take precedence over `.env`.

Allow inbound UDP 16200 **only from the expected trap sources** at the network or Docker host firewall. Permit outbound UDP 161 for SNMP polling. SNMPv2c communities travel in clear text. Use a trusted management network. The container always listens on UDP 16200 internally. If you change `JWATCH_TRAP_PORT`, use that host port on Junos too.

### Upgrade a single-switch setup

The original top-level `host` and optional `switch_name` and `trap_source` still work, including resolvable IPv4 hostnames. To add switches, move those keys into the first entry under `switches`. Keep the same shortname and data folder to preserve existing history. Using a new shortname starts a new history.

Each list entry can override shared polling credentials, notification settings, thresholds, and PoE mapping. Keep `check_interval_seconds`, `state_dir`, and the listener’s `trap_community` at the top level. A list cannot also have a top-level host. Duplicate addresses, ambiguous senders, and overlapping state filenames are rejected. For example, `east` and `east_traps` would both need `east_traps.json`.

### Keep the JSON files on the host

`JWATCH_STATE_DIR` is a [bind mount](https://docs.docker.com/engine/storage/bind-mounts/). The default `./data` is relative to `compose.yaml`. An absolute path such as `/srv/jwatch/state` works too. Create it on the Docker host before starting. Use a local filesystem that supports file locks and atomic replacement.

| Host file | Contents |
| --- | --- |
| `edge-sw.json` | Latest successful interface inventory, keyed by base interface name. |
| `edge-sw_traps.json` | Last observed link, PoE and power threshold states, timestamps and hourly flap counts. |
| `edge-sw_health.json` | Consecutive failures, outage timing, last successful poll and last good measurements with timestamps. |
| `edge-sw_slack.json` | Latest confirmed Slack message, channel ID, exact `ts` string, port and event details, original post and edit times, and next summary deadline. |
| `edge-sw*.lock` | Coordinates writes between processes. Leave these files in place. |

Both containers see this directory at `/data`. Recreating containers leaves these files intact. To relocate existing state, stop both services, copy the files with their permissions, change `JWATCH_STATE_DIR`, then run `docker compose up -d --force-recreate`. An empty directory starts a new baseline. The configuration is a separate read-only mount, selected by `JWATCH_CONFIG_FILE`.

Keep `config.yaml`, `.env`, SSH keys and runtime data out of Git. The default locations are ignored. Place custom credential and state paths outside the repository or add them to your local excludes. Recreate both services after editing mounted files, especially after changing the trap community.

## Configure Junos

Repeat the setup on each standalone EX2200, EX2300 or EX3200, using its own source address. PoE commands apply to models with PoE. Review existing configuration and inherited settings first. Run the following from operational mode.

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
run show snmp mib walk 1.3.6.1.2.1.105.1.3.1.1.2
run show snmp mib walk 1.3.6.1.2.1.105.1.3.1.1.4
```

Look for notification status `ON` on the intended member. Check `docker compose logs -f snmptrapd monitor` while connecting and disconnecting a device on a spare test port. Verify the switch source IP, event type and port. A power change and a link change are separate events. A switch may omit a PoE notification when the port enters the searching state.

### Match PoE identifiers to port descriptions

The first walk above returns detection states by `group.port`. The next two return `pethMainPsePower` (budget) and `pethMainPseConsumptionPower` (consumption) in watts by group. The [PoE MIB](https://www.rfc-editor.org/rfc/rfc3621.html#section-5) does not specify how a port number maps to a Junos interface.

Compare `show poe interface` with the detection walk for known powered devices on a low and a high port on each model. Check any gaps. If group 1 port 1 is physical port 0 and port 8 is physical port 7, set `poe_port_offset: -1`. The number is added to the SNMP port number. Leave it unset until verified.

```yaml
poe_port_offset: -1
switches:
  - host: 192.0.2.10
    switch_name: edge-sw
  - host: 192.0.2.12
    switch_name: lab-sw
    poe_port_offset: null
    poe_port_map:
      "1.8": ge-0/0/7
```

This fragment illustrates mapping settings only. Keep the credentials and other shared settings from the full example. Quoted keys preserve identifiers such as `"1.10"`. An explicit mapping wins over the offset. A switch can disable the inherited offset with `null`. The offset requires an exact, unique inventory match on built-in port `0/0/N`. Unmatched alerts keep the PoE number without borrowing an unrelated description or editing a named port.

## What the Python scripts do

### monitor.py

A direct invocation performs **one polling round and exits**. Up to 16 switches poll concurrently. Use `python monitor.py --host 192.0.2.10` to select a configured target. In the original single-switch format, `--host` still overrides the target. A failed poll or local state error logs to stderr and makes the round exit nonzero after all targets finish. Compose keeps scheduling rounds. Missing readings never imply a down port.

- **SNMPv2c** is selected when `username` is empty. PySNMP reads uptime and walks interface names, descriptions, administrative and operational states and last-change ticks. Names containing a slash but no dot qualify. The inventory retains the numeric interface index for traps.
- **Junos PyEZ** is selected by a nonempty `username`. Supply `password` and enable NETCONF over SSH on the switch. The default `netconf_port` is 22. Set it to 830 for the dedicated NETCONF port if needed. Set `JWATCH_KNOWN_HOSTS` in `.env` to a verified SSH known-hosts file. Host key verification defaults to on. PyEZ reads physical `ge-`, `mge-`, `xe-` and `et-` ports and requests local SNMP MIB walks for PoE. The login needs permission to run those commands. A failed PyEZ connection does not switch to SNMP.
- **PoE fallback** uses the [RFC 3621](https://www.rfc-editor.org/rfc/rfc3621.html#section-5) detection status indexed by power group and port. If that table is unavailable, the monitor warns on stderr and continues monitoring links. A zero or missing wattage reading cannot establish a power failure.

The original standalone poller updated JSON and never populated its notification buffers. This version adds fallback alerts. It uses stable configured names instead of deriving filenames from the switch’s reported hostname. To reuse old files, back them up and use their filename prefix as `switch_name`.

### port-trap.py and alert rules

`snmptrapd` authorizes the community and supplies the sender, transport address and numeric variable bindings to `port-trap.py` on standard input. The script checks the sender and matches the exact notification OID. It uses `ifName` or looks up `ifIndex` in the inventory. Before the first poll it can report a numeric interface index.

| Notification | OID | Meaning |
| --- | --- | --- |
| linkDown / linkUp | `1.3.6.1.6.3.1.1.5.3` / `.4` | Operational link state changed. |
| PoE port | `1.3.6.1.2.1.105.0.1` | Disabled, searching, delivering power, fault, test or other fault. |
| PoE threshold | `1.3.6.1.2.1.105.0.2` / `.3` | Group usage exceeded or cleared the threshold. Trap only. |

PoE group and port numbers are independent of the Ethernet interface index. Matching a PoE number to an interface lets Slack show its description and both states. A PoE event cannot mark a link down or increment its flap count.

When a port switches between `searching` and `otherFault` in either direction, jwatch logs the change and updates the saved state without sending a notification. This applies to both traps and polls. Transitions involving `fault` or `deliveringPower` still alert normally.

The first poll establishes a baseline without individual port alerts. A genuine trap can alert before that baseline. Afterward, the first observation of a change wins. For example, if a poll sees a down port before a delayed linkDown trap, only the poll alerts. Outages shorter than the polling interval can go unnoticed if both traps are lost.

With `flap_limit: 2`, the third link transition on a port during a clock hour carries a flapping warning. Further link alerts on that port are muted until the next hour. State still updates. Use `0` to disable muting.

### Optional notifications

Set only the destinations you need. In Docker, `localhost` refers to the container itself.

| Destination | Settings | Output |
| --- | --- | --- |
| Slack | `slack_token`, `slack_channel` | Port alerts, polling failures, recovery, and switch summaries. |
| MQTT | `mqtt_host`, `mqtt_port`, `mqtt_topic` | JSON measurements `port_trap`, `poe_port` and `poe_budget`. The built-in client uses plain MQTT. |
| IoTPlotter | `iot_api_key`, `iot_feed_id` | Link values 0 up, −2 down, −3 flapping down. Separate PoE series carry detection codes 1–6 or threshold flags 1/0. |

Event state is saved before sending. Delivery errors are logged and do not prevent attempts to the other destinations. Failed event deliveries are not queued for replay.

### Slack messages and daily summaries

Set `slack_token` to a bot token with `chat:write`, invite that bot to the channel, and put its channel ID in `slack_channel`. Keep using the same bot for [posts](https://docs.slack.dev/reference/methods/chat.postMessage/) and [edits](https://docs.slack.dev/reference/methods/chat.update/). Leaving the token blank disables Slack.

- **Port changes.** If a switch’s latest message is about the same port, jwatch edits that message. It includes the description, both link and PoE states when known, and any flapping warning. Messages from other switches do not affect this choice. Another port, a different channel or a confirmed deleted message starts a new post.
- **Polling failures.** After `failure_threshold` consecutive failed polls (default 2), jwatch posts **Switch unreachable** for a connectivity error or **Polling failed** for an explicit rejection or unusable interface data. A timeout alone cannot distinguish lost connectivity from a silently dropped SNMP request. The first successful interface poll resets the counter and announces recovery after an outage. A trap cannot clear it. Optional PoE failures and local storage errors do not count toward the threshold.
- **First summary.** The first successful poll posts a summary when the switch has no saved Slack message. Restarting with the saved state preserves the schedule.
- **Quiet switches.** Only new posts restart the 24-hour timer. An alert posted Monday at 09:00 and edited at 17:00 still leads to a Tuesday 09:00 summary. The next quiet day, jwatch edits that summary in place. Refreshes run on the first eligible poll, once per 24-hour interval. Missed intervals produce a single refresh.
- **Measurements.** Counts use physical access ports on `0/0/N`. Uplinks still generate alerts. The PoE count uses `deliveringPower`. Usage is 100 × consumed watts divided by budget watts, using matching power groups. A measured zero is valid. A zero budget has no percentage.
- **Missing data.** Each missing PoE figure falls back to its last good value with a UTC timestamp. A figure never measured is unavailable. During an outage, daily summaries include the outage duration, last successful poll if known, and dated readings.

Example summary after a partial poll

```text
edge-sw · Switch status · 2026-01-02 09:00 UTC
Access ports · 24 total · 16 up · 8 down
PoE · 12 powered ports
Power · 148 W (last known 2026-01-02 08:45 UTC) of 370 W · 40% (last known 2026-01-02 08:45 UTC)
```

## Diagnose problems

Both services log their effective IDs and the numeric owners and permissions of the mounts before loading the configuration. For example, a process with UID 1200 and GID 1300 might log

```text
Startup effective uid=1200 gid=1300
Startup config path=/config/config.yaml uid=1200 gid=1300 mode=0600 (-rw-------)
Startup data path=/data uid=1200 gid=1300 mode=0700 (drwx------)
```

If a path is missing or inaccessible, its log line reports the error. Check that the effective IDs can read the config file and write to the data directory. The diagnostics do not read or print configuration contents.

```sh
docker compose logs --tail=100 monitor snmptrapd
docker compose exec monitor sh -c 'id && ls -ld /data && ls -l /data'
docker compose port --protocol udp snmptrapd 16200
```

- **Permission denied on `/app/jwatch/__init__.py`** — An older image can inherit owner-only permissions from the checkout. After updating the Dockerfile, run `docker compose up -d --build --force-recreate` to rebuild the shared image and replace both containers. The build sets permissions on the application code and template inside the image. Keep the host configuration private and the services running under their configured UID and GID.
- **Poll failed** — Check the host, read credentials, source address allowed by Junos and access to UDP 161 or the configured NETCONF port. A missing PoE table alone produces a warning.
- **No events** — Check the published UDP port, firewall, matching group name and `trap_source`. On Docker setups that translate source addresses, check the address reported by the listener before changing the allowed sender.
- **Cannot write JSON** — Check the logged path, UID/GID, directory permissions, free space and whether the mount is read-only. jwatch uses a per-switch lock and replaces each file atomically. A failed replacement preserves the prior version of that file. Repair invalid state from a backup while both services are stopped.
- **Missing notification** — Look for duplicate, muted, stale or delivery error messages. Verify destination settings. Neither script requires a syslog socket or verbose mode for normal events and errors.

## Run and test without a switch

For local use on Linux, use Python 3.11 or 3.12 with `venv`. Run `sh setup.sh` as the service account. Edit `config.yaml` before running `.venv/bin/python monitor.py --config config.yaml -v` against a switch. The optional `juniper-monitor.service` assumes this checkout is at `/home/jwatch` and runs once per start. Use only one scheduler per switch.

The test suite uses local SNMP responders, a simulated Slack client, a test clock and temporary storage. It needs no real switch or notification credentials.

```sh
.venv/bin/python -m unittest discover -s tests -v
```

On Linux with Docker Compose and the Net-SNMP `snmptrap` command, run `bash tests/docker-smoke.sh` from an unprivileged Docker account. It uses an isolated Compose project, sends synthetic link and PoE traps to the Docker host, checks a deliberate polling failure, recreates the containers and verifies duplicate suppression. Use `JWATCH_TRAP_PORT=16201 bash tests/docker-smoke.sh` if UDP 16200 is in use. GitHub Actions runs both suites.
