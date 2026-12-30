---
title: "Manage OpenTelemetry Collectors with Fleet"
description: "Install a managed OpenTelemetry Collector on one or many hosts, or connect a Kubernetes cluster, and change what it collects from Logfire."
---
# Manage Collectors

Install an OpenTelemetry Collector on one or many hosts, or connect the Collectors in a Kubernetes cluster, then change what they collect and where they send it from Logfire. An OpenTelemetry Collector is a separate program that sits between your apps and Logfire, gathering telemetry (host metrics, log files, or data your applications send it), processing it, and forwarding it.

!!! note "Beta"

    Fleet, and its support for the Open Agent Management Protocol (OpAMP), is in beta. Its features, settings, and packages can change between releases.

Each managed Collector runs the pipeline (receivers that collect data, processors that filter or batch it, and exporters that send it on) in its **Collector policy**, which you edit in Logfire: see [Change policies](policies.md).

Already run a Collector whose configuration you manage yourself? Add the Collector's own `opamp` extension to see it in Fleet without changing how you configure it: see [Connect an existing Collector](existing-collectors.md).

## Add a host

One command installs a Collector and its Supervisor (the helper service that keeps the Collector running and applies policy updates from Fleet) as a system service and connects it to Fleet. It works on Linux, macOS, and Windows.

1. In **Fleet management**, open **Collectors**, select **Add Collector**, then **Host**.
2. Choose the **Host operating system** (Linux, Windows, or macOS). Fleet lists only policies compatible with that operating system and warns if a policy uses receivers that only run on another operating system.
3. Choose a policy. If your project has no Host Collector policies yet, Fleet opens **What to collect** directly; otherwise select **Create a new policy** or **Use an existing policy**. For a new policy, pick a template (such as host monitoring for that operating system, file logs, Prometheus scraping (pulling metrics from `/metrics` endpoints), OpenTelemetry Protocol (OTLP, the standard wire format Logfire uses to receive telemetry) application telemetry, or **Import configuration**) and enter a **Policy name**. For an existing policy, choose one under **Policy to apply**. You can edit the policy later.
4. Optionally set an **Environment** label (defaults to `production`; used for filtering and grouping in Fleet and not added to telemetry) and choose when the **Enrollment key expires after** (24 hours, 7 days, or 30 days). To enroll more than one host, set **Number of hosts** (up to 100,000); Fleet defaults the key lifetime to 7 days, and you can choose where to [send key notifications](#get-notified-about-key-problems).
5. Select **Create policy, assignment and key** (or **Create assignment and key** / **Create enrollment key** for an existing policy).
6. Run the command Logfire shows on the host. On Linux or macOS, for a project in the US region:

    ```bash
    uvx --from 'logfire-cli>=0.1.21' logfire-cli --beta \
      --base-url https://logfire-us.pydantic.dev --org <your-org> \
      collector install --project <your-project> --token-stdin
    ```

    Use `https://logfire-eu.pydantic.dev` for the EU region, or your self-hosted Logfire base URL. On Windows, run the PowerShell command Logfire shows in an administrator PowerShell terminal. The command needs [uv](https://docs.astral.sh/uv/getting-started/installation/), asks for administrator access, prints its steps, and asks for confirmation before changing the host. The host does not need to sign in to Logfire: the enrollment key places it in your project.

7. Copy the **Enrollment key** (shown once) and paste it when the command asks. `--token-stdin` hides the key as you paste and keeps it out of shell history and process arguments. Each enrolled host receives its own connection key, which its Supervisor renews automatically.
8. Select **Continue to check connection** to watch the host connect, apply its policy, and report a live send pulse for each exporter in the policy. Check [Hosts](../hosts.md) or [Live View](../live.md) to confirm data arrives in your project.

### Install on multiple hosts

To enroll many hosts with the same policy, set **Number of hosts** above one during host setup, or open a published host policy under **Policies** and select **Enroll hosts**.

You can run the CLI command on each host, or deploy with your own configuration tool (such as Ansible, Microsoft Intune, or Jamf):

1. Install the native Supervisor package (`.deb` or `.rpm` on Linux, `.pkg` on macOS, or `.msi` on Windows) from [Supervisor releases](https://github.com/pydantic/opamp-clients/releases?q=opampsupervisor&expanded=true). See the [package and enrollment guide](https://github.com/pydantic/opamp-clients/blob/main/go/opampsupervisor/packaging/README.md) for platform details.
2. Supply the enrollment key from your tool's secret manager in `LOGFIRE_ENROLLMENT_KEY` (not in a script or command argument) and run the package's enrollment helper as root or an administrator:

    === "Linux"

        ```bash
        printenv LOGFIRE_ENROLLMENT_KEY | tr -d ' \t' | /usr/sbin/pydantic-opamp-enroll --endpoint wss://logfire-us.pydantic.dev/v1/opamp
        ```

    === "macOS"

        ```bash
        printenv LOGFIRE_ENROLLMENT_KEY | tr -d ' \t' | /opt/pydantic-opamp/bin/pydantic-opamp-enroll --endpoint wss://logfire-us.pydantic.dev/v1/opamp
        ```

    === "Windows (PowerShell)"

        ```powershell
        Set-PSDebug -Off; $env:LOGFIRE_ENROLLMENT_KEY.Trim() | powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$env:ProgramFiles\pydantic-opamp\pydantic-opamp-enroll.ps1" -Endpoint wss://logfire-us.pydantic.dev/v1/opamp
        ```

    Use `wss://logfire-eu.pydantic.dev/v1/opamp` for the EU region, or the OpAMP endpoint shown in setup. For Linux and macOS, setup also includes a ready-to-use **Use Ansible** task with `no_log: true`.

3. Keep step 3 of the setup dialog (**Check connection**) open to track each host in the enrollment progress list and verify that data arrives.

!!! warning "Do not bake Supervisor state into machine images"

    Install and enroll separately on each host. Keep the Supervisor's state directory out of machine images, because it holds that host's identity and credentials. When your rollout finishes, revoke the enrollment key in **Settings** to stop new hosts from enrolling; already enrolled hosts keep their own connection keys.

### Reuse one key for short-lived hosts

Containers and autoscaled machines come and go, and each new one enrolls as a new host. One enrollment key can serve them all, because its **Number of hosts** limits how many hosts are enrolled now, not how many ever used the key. When Fleet removes a disconnected host, the host's place on the key becomes free for a new one.

Fleet waits 90 days before it removes a disconnected host, so a busy key can fill up with hosts that stopped long ago. To keep places free:

1. Shorten the wait, for example to **1 hour**. See [Remove disconnected hosts automatically](#remove-disconnected-hosts-automatically).
2. Set **Number of hosts** above the hosts you run at one time plus the hosts that stop during that wait. For example, 200 running hosts and 100 stopped hosts an hour need more than 300 places. Leave some room, because Fleet looks for hosts to remove every 15 minutes.
3. Create a new key before the current one expires. An enrollment key lasts 30 days at most.

A project can hold at most 100,000 enrolled hosts and other Collectors at one time. Hosts that Fleet removed do not count. Your plan can set a lower limit on connected Collectors: see [Limits](index.md#limits).

### Limit what policies may do on a host

By default, a Fleet-enrolled host runs any configuration its policy sends: any Collector component, any file the Collector can read, and any destination.

To restrict a host, pass `--restricted` to `logfire-cli collector install` (`logfire-cli` 0.1.22 or later; `--restricted` is a CLI flag only and has no toggle in the Fleet UI). The CLI passes `--restricted`, `--host-logs`, and `--exporter-endpoint` (`-Restricted`, `-HostLogs`, and `-ExporterEndpoint` on Windows) to the package's enrollment helper, limiting Fleet policies to Logfire's components, the host's system logs, and the project's Logfire endpoint. Run `uvx --from 'logfire-cli>=0.1.22' logfire-cli --beta collector install --help` to see all install options.
<!-- TODO: link to the public `logfire-cli` collector reference ("What Fleet policies may do on the host") once it is published. -->

For current Supervisor packages (older packages, such as 0.6.0, write a shorter list without `resource` or `transform`), a host enrolled with `collector install --restricted` allows:

- **Receivers**: `otlp`, `host_metrics`, `file_log`, `nop`, plus the system log receiver for the operating system (`journald` on Linux, `macos_unified_logging` on macOS, `windows_event_log` on Windows)
- **Processors**: `batch`, `memory_limiter`, `resource`, `resource_detection`, `transform`
- **Exporters**: `otlp_grpc`, `otlp_http`, `debug`, `nop`
- **Extensions**: `health_check`, `file_storage`

The system log receiver and `file_storage` are included because the CLI passes `--host-logs`; running `pydantic-opamp-enroll --restricted` directly without `--host-logs` omits them.

Anything outside the allow list is refused on the host (`host_policy_refused`), including components that the bundled `otelcol-contrib` Collector includes, such as the `docker_stats` receiver or Prometheus scraping (`prometheus`).

The server cannot change a host's local policy. To allow additional components on a restricted host, edit `agent.remote_config_policy.allowed_components` in `supervisor.yaml` (`/etc/pydantic-opamp/supervisor.yaml` on Linux, `/opt/pydantic-opamp/etc/supervisor.yaml` on macOS, or `%ProgramData%\pydantic-opamp\supervisor.yaml` on Windows) and restart the Supervisor service. Fleet sends the policy version again automatically, so changing the host is enough. See [the restricted policy](https://github.com/pydantic/opamp-clients/blob/main/go/opampsupervisor/packaging/README.md#the-restricted-policy) for widening log paths, storage directories, and exporter endpoints.

### Manage or uninstall a host

The setup dialog and each host's detail panel include service commands (status, logs, stop, start, restart) for Linux (`systemd` service `pydantic-opamp-supervisor.service`), macOS (`launchd` service `dev.pydantic.opamp-supervisor`), and Windows (`pydantic-opamp-supervisor`).

To uninstall the Supervisor and Collector from a host:

```bash
uvx --from 'logfire-cli>=0.1.21' logfire-cli --beta collector uninstall
```

On Windows, add `--yes`. Add `--purge` to also delete local configuration and saved credentials.

When the Supervisor is running and can reach Fleet during uninstall, it notifies Fleet: its connection keys are revoked and the host shows as **Uninstalled** on the **Collectors** tab (otherwise it shows as **Disconnected**). Uninstalling removes the local service, not its record in Fleet; open the host in Fleet and delete it to remove its record. If you enroll that machine again later, Fleet creates a new entry.

## Connect a Kubernetes cluster

In a cluster, Fleet manages Collectors through the [OpenTelemetry Operator](https://github.com/open-telemetry/opentelemetry-operator), the standard Kubernetes add-on that runs Collectors from `OpenTelemetryCollector` resources. You install one small Operator bridge in the `logfire-fleet` namespace. It connects to Fleet and creates, updates, and deletes the Collector resources your policy describes.

1. In **Fleet management**, open **Collectors**, select **Add Collector**, then **Kubernetes cluster**.
2. Enter a **Cluster name** (unique in the project). When creating a new policy (the default if your project has no Kubernetes Collector policies yet, or **Create a new policy** if it does), enter a **Policy name** and select what to collect (**Application telemetry**, **Kubernetes cluster metrics**, and **Container logs**); otherwise select **Use an existing policy**. Optionally set an **Environment** label (shows **Not set** when left empty).

    ![The Add Kubernetes Collectors dialog with a cluster name, policy name, What to collect checkboxes, environment field, and setup summary](../../../images/fleet/connect-kubernetes.png)

3. Under **Advanced**, set the **Collector namespaces** Fleet may run Collectors in (defaults to `observability`). Fleet refuses `logfire-fleet`, `kube-system`, `kube-public`, `kube-node-lease`, and `opentelemetry-operator-system`. Leave **Connection key expires after** on **Never** (the default, because Fleet does not renew a cluster's key), or choose 90 days, 180 days, or 1 year; if your organization limits API key lifetimes, that limit caps the key. **Limit the bridge to this policy's components** is on by default so the bridge refuses a later policy that uses any other receiver, processor, or exporter (turn it off to allow new components without updating the bridge manifest).
4. Select **Create policy, assignment and key** (or **Create assignment and key** / **Create connection key** for an existing policy), then follow the two steps Logfire shows:
    1. **Install the OpenTelemetry Operator**: check your `kubectl` context and whether the Operator resource definitions (`opentelemetrycollectors.opentelemetry.io` and `opampbridges.opentelemetry.io`) exist. If not, install Operator `v0.160.0` with **Helm** (chart `0.125.0`, which generates its own webhook certificate and does not need `cert-manager`) or **kubectl** (which installs `cert-manager` `v1.21.3` first).
    2. **Connect this cluster**: run the Bash/zsh command block Logfire shows. It prompts (with hidden input) for the **Fleet connection key** (shown once) and a **Logfire write token** (the credential your Collectors use to send data to a Logfire project), creates the `logfire-opamp` and `logfire-write-token` Secrets, and applies the complete Fleet manifest (Collector namespaces, the bridge, and cluster-metrics read access when selected). You can mint a cluster-linked write token directly inside setup with **Create write token**, or use one from **Project settings → Security & access → Write tokens** (see [Create write tokens](../../../how-to-guides/create-write-tokens.md)).

    !!! warning "The bridge can change Collectors in any namespace"

        The bridge uses the upstream Operator bridge ClusterRole (a cluster-wide Kubernetes permission role). It can read pod and workload status, and create, update, or delete `OpenTelemetryCollector` resources in any namespace. The namespaces you choose limit where the policy places Collectors, not what the role can reach. A policy describes the cluster's complete set of managed Collectors: a managed Collector you leave out of it can be deleted. The bridge and its connection key live in the `logfire-fleet` namespace, where Fleet never places Collectors.

5. Select **Continue to check connection**. Step 3 of the setup dialog verifies **Bridge connection**, **Kubernetes access**, **Policy application**, and **Collector readiness**, then shows **Check delivery**: a live send pulse per workload from each Collector's exporter counters. Send test telemetry and check [Live View](../live.md) to confirm ingestion into your project.

Do not also run the [Helm-based Kubernetes monitoring setup](../../../how-to-guides/otel-collector/kubernetes-monitoring.md) for the same cluster: both would collect the same data.

To connect additional clusters to the same published Kubernetes policy, open that policy under **Policies** and select **Connect another cluster**.

### Replace a cluster's connection key

Fleet does not renew a Kubernetes bridge connection key automatically. By default, a new cluster's connection key does not expire (unless your organization limits API key lifetimes), and revoking it ends it. If you choose a lifetime, your organization caps key lifetimes, or the cluster still uses an older 90-day key, Fleet warns 14 days before it expires, and can [send that warning to a channel](#get-notified-about-key-problems). To rotate a cluster's key:

1. In **Fleet management**, select **Settings** and open the cluster's connection key.
2. Choose **Replacement expires after** (**Never** by default, or 90 days, 180 days, or 1 year, bounded by your organization's API key lifetime limit), select **Issue a replacement key**, and copy the new key (shown once).
3. Run the `kubectl` command Fleet shows to update the `logfire-opamp` Secret in `logfire-fleet`, then restart the bridge pod. It reconnects within about 30 seconds.
4. Once connected, select **Revoke key** on the old key.

If a key leaks, open it in **Settings** and select **Revoke key** right away without issuing a replacement first. The bridge loses its Fleet connection immediately, while your Collectors keep sending telemetry with their write token.

## Get notified about key problems

Find out that a key is full or about to expire before it leaves a host without its policy. A host that cannot enroll runs without the filters and redaction that its policy sets, so it can send data you meant to keep out.

Fleet sends a notification when:

| Problem | When you hear about it |
| --- | --- |
| An enrollment key refuses a host | The key is full and another host tries to enroll. |
| An enrollment key is almost full | 80% of its places are taken. Keys for one host are left out. |
| An enrollment key expires soon | In the last quarter of its lifetime, and at most 14 days before it expires. For a 7-day key, that is less than 2 days before. Keys that last 24 hours are left out. |
| A connection key expires soon | At the same point in its lifetime, for keys that Fleet does not renew: [applications](applications.md#rotate-an-applications-connection-key), [Kubernetes clusters](#replace-a-clusters-connection-key), and [existing Collectors](existing-collectors.md#replace-or-revoke-the-connection-key). Keys that never expire are left out. |
| The project is close to its limit, or reached it | The project has 80,000 Collectors, and again at 100,000. |

You get one notification for each problem, not one for each host, and another when the problem ends or the key expires. A refusal counts as ended when you raise the limit, or after 24 hours in which the key refuses no host. A host that disconnects does not send a notification.

Key notifications are on by default. They appear under the bell in Logfire for project members who can manage Fleet enrollment. To also send them to Slack, email, PagerDuty, or another notification channel:

1. In **Fleet management**, select **Settings** and find **Key notifications**.
2. Under **Send key notifications to**, select **Add channel**, then choose a channel or select **Create channel**.

You can also choose channels while you create an enrollment key for more than one host. The choice applies to every key in the project. On Logfire Cloud, the channel types you can add depend on your plan: see [Notification channels for each plan](../alerts.md#notification-channels-for-each-plan). Self-hosted deployments can use every channel type.

To stop key notifications for the project, turn off **Notify about key problems** in the same place.

### Let a refused host enroll

1. Open **Fleet management → Collectors**. Fleet shows the host that could not enroll and the key it used.
2. Enter a higher **Host limit** and select **Allow … hosts**.

Hosts that are waiting enroll by themselves on their next try. If the key already has 100,000 hosts, the project is full, and a new key does not add places. [Remove disconnected hosts](#remove-disconnected-hosts-automatically) to make room.

## Check your Collectors

The **Collectors** tab lists one row per Collector instance (named by the host name or pod name it reports) or per Kubernetes cluster bridge under the **Collector** column. Each row shows:

- **Connection**: whether the Collector is **Connected**, **Disconnected**, or **Uninstalled** (for hosts removed with the CLI).
- **Health**: combines what the Collector reports over OpAMP with its own exporter failure counters (`otelcol_exporter_send_failed_*` and `otelcol_exporter_enqueue_failed_*`). A connected Collector whose exports are failing shows as **Degraded** even when its components report healthy.
- **Policy status**: **Applied** when it runs the policy's current version, **Pending** while a new version is on its way, **Failed** when it refused the version, or **Report only** for an [existing Collector](existing-collectors.md).
- **Policy** and **Environment**.

![The Collectors tab listing host and Kubernetes Collectors with their connection, health, policy status, policy, and environment](../../../images/fleet/collectors.png)

Select **Needs attention** to show Collectors that are disconnected, degraded, or failed (unfinished setups and **Uninstalled** hosts are excluded; a healthy, connected **Report only** Collector is not flagged merely because Fleet does not manage its configuration, though it appears if disconnected or degraded). By default the list shows Collectors that are connected now, or that reported or were added in the last hour; select **Show inactive** to list all Collectors.

Select a Collector to inspect its **Component health**, **Effective configuration**, **Available components**, and warnings and errors from the last hour (with a link to [Live View](../live.md)). From the detail panel you can:

- **Retry now** when a policy failed (outside a rollout, Fleet also retries automatically after 1 minute, 5 minutes, 30 minutes, and then every 2 hours).
- **Restart** a managed host Collector.
- **Rename** a cluster (display name in Fleet) or a host's installation (under **Installation details**; a reporting host keeps the name it reports in the **Collectors** list). Renaming does not change connection keys or telemetry attributes.
- **Remove instance record** for a disconnected instance, or delete the installation (**Delete host** / **Delete**).

!!! warning "Deleting a host or cluster revokes its Fleet keys"

    Deleting a host or cluster revokes its Fleet connection keys and deletes any write tokens that Fleet created for it. Write tokens you created manually stay active. Fleet cannot stop processes already running on your machines or clusters, so also uninstall the Supervisor or delete the Kubernetes resources. Telemetry already sent stays in Logfire.

### Remove disconnected hosts automatically

By default, Fleet removes a disconnected host from inventory after 90 days. To clean up short-lived hosts faster (1 hour, 6 hours, 1 day, 7 days, 30 days, or 90 days):

- Set a project default in **Fleet management → Settings → Disconnected hosts**.
- Override it for a Host Collector policy on that policy's page (**Remove this policy's hosts after they disconnect for**; takes effect immediately without publishing a new version).

Removing a host this way frees its place on the enrollment key it used. It does not revoke the host's own connection key, so a host that was only offline can connect again without a new enrollment until that key expires. It then appears as a new entry and takes a place on its key again, even if the key is full. A key can therefore show more hosts than its limit, such as 4 of 3.

!!! warning "A removed host can still connect"

    To stop a removed host from coming back, open its connection key in **Settings** and select **Revoke key**. Revoking the enrollment key is not enough: it only stops new hosts from enrolling.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| A host never appears | Run the install command again with `--dry-run` to inspect each step. The host needs outbound HTTPS to Logfire. |
| New hosts stop enrolling, but enrolled hosts still work | The enrollment key is full or expired. If it is full, [raise its limit](#let-a-refused-host-enroll). If it expired, create a new key. If hosts that stopped still hold places, [remove disconnected hosts sooner](#reuse-one-key-for-short-lived-hosts). |
| A host's key was revoked or expired | Open the host's revoked or expired key in **Settings** (switch the status filter from Active if needed) and select **Re-enroll this host** to generate a new enrollment key and run the install again. |
| **Policy status** shows **Failed** | Open the Collector: Fleet explains the failure code (such as `config_invalid`, `port_in_use`, `host_policy_refused`, or `components_not_allowed`). A host Collector validates each version before running it, refuses incompatible ones, and keeps running its previous configuration. On a restricted host (`host_policy_refused`), a policy that names a component, log path, storage directory, destination, or configuration provider outside the host's allow list is refused even when the Collector includes that component: allow it in `remote_config_policy` in the host's `supervisor.yaml` and restart the Supervisor (Fleet sends the version again on its own), or remove it from the policy and publish again (see [Limit what policies may do on a host](#limit-what-policies-may-do-on-a-host)). On Kubernetes, `components_not_allowed` means a component is missing from the bridge's `componentsAllowed` list: update the bridge resource or the policy. For other failures, fix the policy and publish again, or fix the host or bridge and select **Retry now**. |
| **Failed** says another program holds the port (`port_in_use`) | Another Collector or agent on the host already listens on a port the policy uses, often `4317` or `4318` for OTLP. Stop that program, or change the receiver's port in the policy and publish again. If applications send to that receiver, point their OTLP endpoint at the new port too. A host's first policy has nothing earlier to fall back to, so the Supervisor keeps restarting the Collector until the port is free or you publish a policy it can run. |
| Connected, but **Health** shows **Degraded** | Open the Collector and check **Exporter failures** (exporter failure counters increased in the last 5 minutes, for example from an invalid write token or unreachable destination) and **Component health** (for OpAMP-reported component errors). |
| Kubernetes Collector pods keep restarting after a publish | Kubernetes Collectors do not validate a version before running it. Fleet warns in review when a policy uses components the Collector Contrib (`otelcol-contrib`) image lacks. Publish a fixed version, or restore the previous one (see [roll back](policies.md#see-past-versions-and-roll-back)). |
| The Kubernetes bridge never connects | Check the bridge pod's logs in the `logfire-fleet` namespace, and verify that the `logfire-opamp` Secret exists there with a current connection key. |
| Kubernetes Collectors do not start | Check that the Operator's controller and webhooks are ready, and that the Collector namespaces exist. |

## Next steps

- [Connect an existing Collector](existing-collectors.md): see a Collector you configure yourself in Fleet.
- [Change policies](policies.md): edit what your Collectors collect, check usage warnings, and publish changes.
- [Hosts](../hosts.md) and [Kubernetes](../kubernetes.md): see the metrics your Collectors send.
