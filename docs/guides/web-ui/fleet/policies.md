---
title: "Change and roll out Fleet policies"
description: "Create and edit Collector and SDK policies in Logfire, preview privacy and drop rules on recent telemetry, publish changes to connected clients, and roll back."
---
# Change policies

Change what your OpenTelemetry Collectors and applications collect, preview and review the exact change, and publish it to every client that uses the policy. Every published version stays in **Version history**, so you can roll back.

!!! note "Beta"

    Fleet, and its support for the Open Agent Management Protocol (OpAMP), is in beta. Its features, settings, and packages can change between releases.

A **policy** is a versioned set of settings in Logfire. There are two types:

- A **Collector policy** holds the whole pipeline of an OpenTelemetry Collector (a separate program that gathers telemetry and forwards it): what it receives, how it processes data, and where it sends it. Host and Kubernetes Collectors each use their own Collector policies, listed on the **Policies** tab.
- An **SDK policy** sets chosen SDK settings in an application: log levels, rate limits, trace sampling (keeping a representative subset of traces to control cost and volume), sampling rules, signal exports (traces, metrics, and logs), and data privacy (scrubbing, which hides values matching configured patterns at export once a policy applies, and attribute redaction). Every setting left as **Application controlled** (or **Use application settings**) keeps the application's own value. Each application owns its own SDK policy, which you edit directly in the application's panel on the **SDKs** tab.

Each client runs the policy it was connected with when you [added the Collector](collectors.md) or [connected the application](applications.md). The **Policies** tab lists every Collector policy, its **Version**, what it **Applies to**, and who manages it (**Managed by**).

![The Policies tab listing Collector policies with their version, instance count, and who manages them](../../../images/fleet/policies.png)

A Collector that reports a configuration managed elsewhere, such as by Kubernetes tools like Helm or GitOps, shows **External source** under **Managed by**. Fleet displays that configuration read-only.

## Create a Collector policy

1. In **Fleet management**, open **Policies** and select **Add policy**.
2. Choose **Host Collector policy** or **Kubernetes Collector policy**.
3. Follow the policy wizard:
    - **Details**: enter a policy name (unique in the project), choose a platform when applicable, or start from **Build from a template** (such as Linux, Windows, or macOS host monitoring, File logs, Prometheus scraping (pulling metrics from `/metrics` endpoints), or Application telemetry) or **Import configuration** to load existing Collector YAML configuration.
    - **Add receivers**, **Add processors**, and **Add exporters**: choose components and check which signals (Traces, Metrics, Logs, Profiles) each collects, processes, or sends. Fleet builds the pipelines from your choices.
    - **Review**: inspect the generated configuration, then select **Save draft** (creating or saving a draft changes no connected Collector) or **Publish policy**.

![The Create a Collector policy wizard on the Details step, showing policy name, platform selector, Build from a template, and Import configuration](../../../images/fleet/create-host-policy.png)

## Edit a Collector policy

Open a Collector policy from **Policies**. It opens on **Overview**, a read-only flow diagram with one row per signal and live rates reported by your Collectors.

Switch views to edit the pipeline:

- **Visual**: drag and connect sources, processors, and destinations, add components from the library on the left, and select a component to edit its settings.
- **YAML**: edit the full Collector configuration as text.
- **Split**: view and edit **Visual** and **YAML** side by side.
- **Edit policy** (host policies): reopen the step-by-step wizard with the current draft.
- **Resource YAML** (Kubernetes policies): inspect or edit the generated `OpenTelemetryCollector` resource manifest, or use **+ Add workload** to add another Collector workload.

![The Collector policy editor in Visual mode showing a host metrics pipeline: host metrics, memory limiter, and batch processing, sending to Logfire](../../../images/fleet/collector-editor.png)

From a Collector policy's page you can also:

- **Duplicate** a saved host policy to start a new policy from its configuration and platform.
- **Enroll hosts** (published host policies) or **Connect another cluster** (published Kubernetes policies) to add more clients to the policy.
- Set a per-policy disconnected-host removal limit (host policies: **Remove this policy's hosts after they disconnect for**), which applies immediately without publishing a new version.

The editor checks YAML structure and pipeline references, and refuses literal credentials (such as API keys or passwords) in policy text: reference `${env:NAME}` instead. It also displays **usage warnings** when receiver settings can multiply metric volume and increase costs, with a fix for each warning. Structural validation cannot prove that every Collector binary includes every component you add: the publish review flags any connected Collectors that lack a component.

## Edit an SDK policy

Open an application on the **SDKs** tab to edit its SDK policy directly in its panel. You can also inspect and adjust starter settings during **Add application** before the policy is created.

An SDK policy has five sections:

- **Log levels and rate limits**: set **Minimum log level**, **Trace rate limit** (traces per second per instance), and **Log rate limit** (log records per second per instance).
- **Trace sampling**: override the local head-sampling rate (deciding at the start of a trace whether to keep it, 0% to 100%) for new traces.
- **Signal exports**: choose **Application controlled**, **Allow exports**, or **Pause exports** for Traces, Metrics, and Logs.
- **Sampling rules**: ordered rules matching root spans (the first span that starts a trace; a span is one unit of work with a name, a start, and a duration; first match wins, `*` wildcard, case-sensitive) before the default trace sampling rate.
- **Data privacy**: configure **Scrubbing** (**Use Logfire's default patterns** and **Additional patterns**) and **Attribute redaction** (**Mask attributes** and **Drop attributes**), each as **Use application settings** or **Set by Fleet policy**.

![An application panel with the inline SDK policy editor showing Log levels and rate limits, Trace sampling, Signal exports, Sampling rules, and Data privacy](../../../images/fleet/sdk-policy-editor.png)

Sampling and exports change what reaches Logfire. Scrubbing and attribute redaction change what Logfire stores.

### Preview changes on recent telemetry

Two live previews help verify draft changes before you publish:

- **Attributes in recent spans and logs** (inside **Data privacy**): samples top-level attributes from the application's last hour of spans and logs (filter by **All**, **Spans**, or **Logs**, or search by key). It shows whether each attribute is kept, **Scrubbed**, **Masked**, or **Dropped** by your draft, and lets you add or remove an exact-key scrub, mask, or drop rule in one click.

    ![Data privacy controls and the Attributes in recent spans and logs preview showing scrubbed and masked attributes](../../../images/fleet/sdk-data-privacy-preview.png)

- **Recent spans and logs** (shown when you open the policy directly via its **SDK policy** link on the **SDKs** tab, not inside the inline application panel): loads the 10 newest spans and log records from the last hour and predicts paused signal exports, minimum log level drops, and whether head trace sampling or a trace rate limit may drop spans (sampling rules and log rate limits are not predicted).

### Protect data at startup

!!! warning "A new application starts with its own settings"

    With no saved policy, the SDK uses the application's own settings until it connects to Fleet and applies its first policy. Records exported before then are not filtered or scrubbed by the policy. Configure any protection you need from startup in the application itself; do not rely on Fleet for it.

On a restart with a usable saved policy, the SDK restores that policy from its state directory and applies it from startup, before connecting to Fleet. You hit the startup gap above on a first-ever start, with `OTEL_OPAMP_STATE_DIR=none`, in a container whose state directory does not survive replacement, or when a saved policy is unreadable or no longer supported. See [SDK startup behavior](https://github.com/pydantic/opamp-clients/blob/main/docs/sdk-settings.md#at-start).

Set `OTEL_OPAMP_STATE_DIR` to a persistent, writable directory so the SDK keeps its last applied policy across restarts, for example `/var/lib/checkout-api/opamp`. Give each process its own directory; in a container, keep it on storage that survives container replacement. If you leave the variable unset, the SDK tries to use a [default state directory](https://github.com/pydantic/opamp-clients/blob/main/docs/default-state-dir.md). Setting `OTEL_OPAMP_STATE_DIR=none` disables persistence, so every start uses the application's settings until a policy arrives.

### Match scrubbing patterns

A policy's additional scrubbing patterns match a **whole attribute key or whole string value**, ignoring ASCII letter case. They are not regular expressions: only `*` has a special meaning, matching any number of characters, including none.

| Policy pattern | Matches | Does not match |
| --- | --- | --- |
| `zebra` | The key or string value `zebra` | `zebra_ref`, `a zebra reference` |
| `*zebra*` | `zebra`, `zebra_ref`, `a zebra reference` | `horse_ref` |

When a key matches, scrubbing replaces its value. When a string value matches, scrubbing replaces that string. The SDK's [built-in scrubbing patterns](../../../how-to-guides/scrubbing.md) match substrings instead, which is why a built-in pattern such as `password` also catches the key `user_password` without `*`.

A policy **adds** scrubbing patterns. Unchecking **Use Logfire's default patterns** does not turn off scrubbing the application configures itself, such as the Python Logfire SDK's default `auth`, `password`, and `secret` patterns. Leaving scrubbing on **Use application settings** leaves the application's scrubbing in place. See the [policy scrubbing reference](https://github.com/pydantic/opamp-clients/blob/main/docs/sdk-settings.md#scrubbing) for safe keys and other matching rules.

### Apply changes without a restart

Minimum log level, rate limits, sampling, signal exports, attribute redaction, and scrubbing change while the application runs, with no restart or redeploy. After publishing to connected instances, expect changes **within seconds**, not at an exact interval. Sampling changes apply to new traces; export-time settings apply when the next batch is exported. Data already sent cannot be changed by a later policy.

At export, **Minimum log level** drops log records below the chosen level before the policy's rate limiting, redaction, and scrubbing. A dropped record never reaches policy scrubbing. For example, with the level set to **Warn**, an info log containing `zebra_ref` is dropped rather than scrubbed. The SDK's own scrubbing may already have run before the policy processes the record.

Records emitted before a policy arrives can still be in an export batch when it takes effect. They receive the export-time settings in force when that batch is processed, not necessarily the settings from when they were emitted.

## Review and publish

1. Select **Save draft** to keep your changes without sending them.
2. Select **Review version** for a Collector policy, or **Review changes** for an SDK policy. The review shows the change against the published version, any component compatibility warnings, and for Kubernetes policies any Collector workloads that would be removed.
3. Select **Publish and apply** (or **Publish version** / **Publish policy** if your project enabled experimental rollouts).

![The publish review showing a one-line change and a warning that three Collectors lack components this version uses](../../../images/fleet/publish-review.png)

!!! warning "Publishing changes running clients"

    **Publish and apply** sends the new version to every connected client that uses the policy, within seconds. Clients that are offline get it when they reconnect. A version that stops exporting a signal or lowers sampling drops that data from then on: it never reaches Logfire. A version that adds redaction or scrubbing removes those values before the data leaves the client. Removing a Collector resource from a Kubernetes policy deletes its workload in every assigned cluster.

A host Collector or an application that cannot run a version refuses it and keeps the configuration it has. A host's first policy has nothing earlier to keep, so if the Collector exits on startup (for example, a port is busy), the host Supervisor service keeps restarting it until the host issue is fixed or you publish a policy that works. A Collector's **Policy status** shows **Failed** on **Collectors** with the reason; for an application, select it on **SDKs** to see which instances applied or failed the version. Outside a rollout, Fleet retries failed deliveries automatically (after 1 minute, 5 minutes, 30 minutes, and then every 2 hours), and the client's panel offers **Retry now**. Kubernetes Collectors do not validate a version before running it: a version they cannot run restarts their pods until you publish a fixed one.

### Roll out to a pilot group (Experimental)

By default, publishing sends a new version to every assigned client at once. To try a version on a pilot group first:

1. Open **Settings → Early access**, select the flask icon next to the **Early access** heading to show experimental features, and turn on **Fleet rollouts**. The **Early access** page needs the Growth or Enterprise plan, or a self-hosted deployment.
2. In **Fleet management**, open **Settings → Policy delivery** and turn on **Use rollouts** (only changeable when no rollout is running).

With rollouts on, publishing (**Publish version** or **Publish policy**) creates a version without sending it until you start a rollout (**Plan rollout** or **Roll out policy**), choose how many instances (or bridges for Kubernetes) join the pilot, and watch progress from the **Rollouts** tile on **Policies**, where you can pause or cancel it. A pilot does not expand on its own; new instances start on the policy's stable version until you roll out further.

## See past versions and roll back

Each policy lists its newest published versions under **Version history**. Open one to diff it against the published version, then select **Restore into editor** to load it as unsaved changes. To roll back, review and publish that content as a new version.

## See what your Collectors send

The **Flows** tab draws where your published Collector policies receive data and where they send it, with the rate each Collector reported. **Data volume** on the **Overview** tab totals what your Collectors and SDKs sent over the selected time range (up to the last day, controlled by the header time picker) and compares it with the period of the same length before it.

![The Flows tab showing the Payments API policy's logs and traces pipelines, with reported span rates to Logfire and a File archive exporter showing Not reported](../../../images/fleet/flows.png)

Flows and Collector **Data volume** read the Collectors' own metrics, which Fleet's Collector templates send to Logfire. A policy or component that does not report metrics in the selected time range shows as **Not reported**.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| No **Add policy** button, or it is disabled | Your role needs permission to manage Fleet policies, or your organization reached its plan's Collector policy limit. Fleet shows which. |
| Clients still run the old version | Check the client's connection on **Collectors** or **SDKs**; offline clients update when they reconnect. If your project enabled the experimental **Use rollouts** setting, published versions wait until you start a rollout. |
| A policy reports **Failed** after publishing | Open the client. It names the component, port, or setting it could not apply. Fix the policy and publish again, or fix the host/bridge and select **Retry now**. |
| Collector policy refuses to publish with a secret or security error | Remove literal credentials (tokens, passwords, `Authorization` headers) and use `${env:NAME}` instead. Kubernetes policies also reject privileged containers, host mounts outside `/var/log` and `/var/lib/docker/containers`, custom `serviceAccount` fields, non-OpenTelemetry Collector images, and reserved namespaces. |
| **Flows** shows **Not reported** | The Collectors in that policy do not send their own metrics to Logfire, or no metrics were reported in the selected time range. |

## Next steps

- [Manage Collectors](collectors.md) and [Manage applications](applications.md): connect more clients to a policy.
- [Live View](../live.md): watch the effect of a change as data arrives.
