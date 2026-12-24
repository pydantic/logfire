---
title: "Connect an existing OpenTelemetry Collector to Fleet"
description: "Add the Collector's own opamp extension to a Collector you already run, so Fleet shows its health, components, and configuration. Your configuration stays where it is."
---
# Connect an existing Collector

See the health, components, and running configuration of an OpenTelemetry Collector (a separate program that gathers and forwards telemetry) that you already manage yourself with Kubernetes tools such as Helm or GitOps, or a file on disk, without letting Fleet change its configuration. Add the [`opamp` extension](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/extension/opampextension) that ships in the Collector Contrib distribution (the community distribution with extra extensions) and give it a Fleet connection key. The extension connects to Fleet over the Open Agent Management Protocol (OpAMP), the OpenTelemetry standard for managing telemetry software remotely. You do not install anything else.

!!! note "Beta"

    Fleet, and its support for OpAMP, is in beta. Its features, settings, and packages can change between releases.

## What you get

The extension reports to Fleet, but Fleet cannot change the Collector's configuration.

| | `opamp` extension (this page) | Fleet install ([Manage Collectors](collectors.md)) |
| --- | --- | --- |
| Listed under **Collectors**, connected or disconnected | Yes | Yes |
| Health of each component | Yes | Yes |
| The configuration it runs, and its components | Yes | Yes |
| Collector policies | No | Yes |
| **Restart** | No (unless `accepts_restart_command` is enabled) | Yes |
| Connection key lifetime | Does not expire (replace or revoke anytime) | Renewed automatically (hosts) or does not expire by default (Kubernetes bridge; optional expiry or organization limit) |
| Setup | Edit your Collector's configuration | One command, or the Kubernetes bridge |

Fleet shows such a Collector with **Policy status** set to **Report only**, and does not flag it under **Needs attention** for lacking remote configuration (it still appears under **Needs attention** if it disconnects or reports degraded health). To let Fleet manage a Collector's configuration, [install it with Fleet](collectors.md) instead.

## Before you start

- A Collector Contrib build, or your own build that includes `opampextension`. These steps were checked with Collector Contrib `v0.161.0`.
- Outbound HTTPS from the Collector to Logfire.

## 1. Get a connection key

1. In **Fleet management**, open **Collectors**, select **Add Collector**, then **Existing Collector**.
2. Enter a **Name** for this installation, such as the Collector's role (`gateway`), and an optional **Environment** label (defaults to `production`; used only for filtering and grouping in Fleet).
3. Select **Get connection key**.

Logfire shows the **connection key** once, with the `opamp` extension block for the next step. Copy the key to your secret manager. Because the `opamp` extension cannot renew its own key, newly created existing-Collector keys do not expire; you can replace or revoke them anytime in Fleet **Settings**. (Keys created earlier may have a 90-day expiry; check **Expires** on the key in **Settings**.)

The connection key is not a Logfire API key or [write token](../../../how-to-guides/create-write-tokens.md) (the credential a Collector uses to send data to a Logfire project). It only lets Collectors report to Fleet, as this one installation.

## 2. Add the extension

Add the block Logfire shows to your Collector configuration, and add `opamp` to the extensions you already list under `service.extensions`. Keep the ones you have: this example already runs `health_check`.

```yaml
extensions:
  health_check: {}  # one you already have
  opamp:
    server:
      ws:
        endpoint: wss://logfire-us.pydantic.dev/v1/opamp  # the URL Logfire shows
        headers:
          Authorization: Bearer ${env:LOGFIRE_OPAMP_TOKEN}
    capabilities:
      reports_effective_config: true
      reports_health: true
      reports_available_components: true
    agent_description:
      non_identifying_attributes:
        otel.collector.role: gateway

service:
  extensions: [health_check, opamp]  # your existing extensions, plus opamp
```

Use `wss://logfire-eu.pydantic.dev/v1/opamp` for the EU region, or your self-hosted Logfire host with `/v1/opamp` (replacing `https://` with `wss://`), matching the URL Logfire showed in step 1. Start the Collector with the connection key in `LOGFIRE_OPAMP_TOKEN`.

!!! warning "Running configuration is visible to Collector policy editors"

    `reports_effective_config: true` sends the Collector's running configuration to Fleet, where project members with permission to edit Collector policies (`write_fleet_configuration`) can view it. The Collector replaces values it treats as secrets, such as this `Authorization` header and exporter (the component that sends telemetry out) API keys, with `[REDACTED]`. A secret inside an ordinary field, such as a password in an endpoint URL, is sent as is even when loaded from an environment variable: move it into a secret-typed field, or set `reports_effective_config: false`.

- `agent_description` and its `otel.collector.role` are optional, and not in the block Logfire shows. Fleet displays the role on the Collector, which helps tell Collectors apart.
- Leave `instance_uid` unset. The extension picks a new ID each time the Collector starts.
- Leave `accepts_restart_command` off to keep Fleet read-only (if enabled, Fleet exposes a **Restart** action to users with deploy permission). Leave `reports_raw_config` off; Fleet does not use it.

Many Collectors can share one connection key, such as every pod in a Kubernetes Deployment (replicated Collectors) or DaemonSet (one Collector per node). Fleet lists them under one installation. Your plan's Collector limit counts each connected Collector.

To also send the Collector's data to Logfire, add an exporter with a write token. See the [Collector overview](../../../how-to-guides/otel-collector/otel-collector-overview.md).

## 3. Check it in Fleet

Open **Collectors**. You should see the Collector within a few seconds, named by its host or pod name, with **Connection** set to **Connected** and **Policy status** set to **Report only**. Select it to see its health per component, the configuration it runs, and its available components.

## Troubleshooting

If the Collector does not appear, look for `opamp` in the Collector's own logs:

| Log message | Check |
| --- | --- |
| `Connection failed (websocket: bad handshake)` | The endpoint matches the URL Logfire showed in step 1, and the connection key is active. An expired or revoked key fails the same way. |
| `enrollment needs an agent that accepts connection settings` | The Collector is using an enrollment key, such as one from the **Host** setup. Get a connection key from **Existing Collector** instead. |

## Replace or revoke the connection key

To rotate an existing Collector's connection key without losing contact:

1. In **Fleet management**, select **Settings** and open the connection key (under the **Name** you entered in step 1).
2. Select **Issue a replacement key**. For a non-expiring key, the replacement also does not expire.
3. Set `LOGFIRE_OPAMP_TOKEN` to the new key on your Collectors and restart them.
4. Once they all show as connected, select **Revoke key** on the old key.

To revoke a compromised or unused key right away, open it in **Settings** and select **Revoke key** without issuing a replacement first. Collectors using that key disconnect from Fleet immediately; any telemetry write tokens they use keep working.

## Next steps

- [Manage Collectors](collectors.md): let Fleet install and configure a Collector.
- [Hosts](../hosts.md) and [Kubernetes](../kubernetes.md): see the metrics your Collectors send.
