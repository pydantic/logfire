---
title: "Logfire Kubernetes view: resource findings, logs, and events"
description: "Find Kubernetes resources that need attention, inspect their Events and container logs, and open the application traces they produced."
---
# Kubernetes

Find Kubernetes resources that need attention, then inspect their events, container logs, and application traces in the <OpenInLogfire path="kubernetes" variant="inline" label="Kubernetes view" />. A trace is the full journey of one request, made of nested spans. Each span is one unit of work: a single operation, with a name, a start, and a duration. Open the trace in [Live View](live.md) to investigate what the application did.

You'll find **Kubernetes** in the project sidebar. Resource findings are available in the inventory, and the dedicated **Logs** and **Events** tabs show container logs and Kubernetes Events.

Switch to the **Pods** tab to drop into individual pod state: restart counts, CPU and memory per pod, status pill, and the workload they belong to.

## What's in the view

The top of the page shows clusters, nodes, namespaces, workloads, pods, and unique container images observed in the latest 15 minutes of the selected time range. The page also checks the full selected range for Kubernetes data, so an older resource does not make the project look unconfigured when its current snapshot is empty.

Below the cards, six tabs let you browse by level:

| Tab | Shows |
|-----|-------|
| **Clusters** | One row per cluster, with pod, namespace, and node counts and reported cumulative restarts across pods. |
| **Nodes** | One row per node, with cluster, CPU + sparkline, memory, ready status, and pod count. |
| **Namespaces** | Pod count, CPU and memory usage, restart count. |
| **Workloads** | Workload name and kind, namespace, cluster, pod count, available-vs-desired replicas, restarts. |
| **Pods** | Status (Running / Pending / Failed / Succeeded / Unknown), restart count, CPU, memory, workload, and node. |
| **Images** | Container image and tag, with pod, namespace, and cluster counts. |

Pods show their reported cumulative container restart counts. Workload, namespace, and cluster rows roll up those counts across their pods. These totals can help you choose where to investigate; they do not count new restarts during the selected range.

## Find current Kubernetes problems

The **Nodes**, **Workloads**, and **Pods** tabs show finding counts. Open one of those tabs and select **With findings** to query the full fleet for resources with current findings, including resources beyond the rows initially loaded on the page.

- **Nodes**: not ready, reporting memory or disk pressure, or using at least 80% of allocatable processor or memory capacity.
- **Workloads**: a deployment has fewer available replicas than desired, or a job reports failed pods.
- **Pods**: pending or failed, or reporting at least three cumulative container restarts. This is the count reported by Kubernetes, not the number of restarts in the selected range. Kubernetes can reset it after a node restart.

![Kubernetes node findings and full-fleet filter](../../images/kubernetes/findings-overview.png)

Finding counts use metric samples from the final 15 minutes of the selected range, or the whole range if it is shorter. **With findings** checks the latest 15 minutes at the time of the request, regardless of the selected range. In a historical range, the counts and filtered rows can therefore differ.

One resource can have more than one condition, which means the condition counts can overlap. A missing metric means Logfire cannot evaluate that condition, not that the resource is healthy.

Kubernetes Events remain separate log records. An image-pull failure, scheduling event, or `OOMKilled` event can explain a finding, but it is not itself counted as one.

## Drill-down

The view follows the Kubernetes hierarchy you already think in:

- From a **cluster** to the namespaces, nodes and workloads inside it.
- From a **namespace** to the workloads and pods inside it.
- From a **workload** (Deployment, StatefulSet, DaemonSet, etc.) to its pods.
- From a **pod** to its workload, its namespace, its node, **and the traces it produced**.

Resource detail pages retain your time range and environment when you switch between **Overview**, **Logs**, and **Events**. The Logs and Events tabs keep the selected cluster, namespace, node, workload, or pod scope. Each detail page also links to [Live View](live.md) for application traces.

## Logs and Events tabs

The **Logs** and **Events** tabs are available to all organizations. They show data only after you send it. An OpenTelemetry Collector is a separate program that sits between your apps and Logfire, gathering telemetry and forwarding it. Use the [Kubernetes monitoring setup](../../how-to-guides/otel-collector/kubernetes-monitoring.md) to collect pod logs and Kubernetes Events. A metrics-only installation does not populate those tabs.

## Read container logs

Open **Logs** for all Kubernetes resources, or select a cluster, namespace, node, workload, or pod first. Search messages, filter by severity, and choose a container on a pod's Logs tab. Open a row to inspect its original body and attributes; a truncated message preview does not replace the stored record.

Live tail follows incoming records. **Pause** freezes the window for inspection. Scrolling away stops automatic scrolling. A new-row indicator appears when new records arrive while you're scrolled away; select **Resume** to return to live output. A fixed historical range stays within its selected bounds.

<span id="where-kubernetes-events-surface-today"></span>

## Inspect Kubernetes Events

Open **Events** for the fleet or a selected resource. Search by message, reason, or affected object. Each event shows its type, reason, message, affected resource, and reported total occurrence count when available. Open an event to inspect its original structured body.

An Event is a Kubernetes lifecycle record, such as a scheduling failure or a container restart. The chart's `kubernetesEvents` preset sends these records to Logfire through the `k8s_objects` receiver. Repeated updates to the same Event appear together; its occurrence count is reported by Kubernetes, not a count of rows received in your selected range. The list starts with recent records; use **Show more** when available to request older records in the range.

You can also read the records in [Live View](live.md) or query `records` in [SQL Workbench](explore.md).

## Alert on Kubernetes problems

Logfire has 24 alert templates for Kubernetes. Each template is a ready-made SQL query that reads the metrics your Collector sends. To start one, open **Alerts**, click **New alert**, and go to the **Kubernetes** category. Click **Customize** on a template to open the create form with its query, name, and schedule filled in. Pick a notification channel if you want one, then click **Create alert**. Without a channel, the alert still runs and shows on the Alerts page.

The templates are in five groups:

| Group | Templates |
|-------|-----------|
| Pods & containers | Pod crash looping, Pod stuck pending, Pod failed, Container not ready, Image pull or config error, Pods evicted, Container out of memory |
| Workloads | Deployment has no available pods, Deployment below desired replicas, Deployment rollout stuck, StatefulSet below desired replicas, StatefulSet update not rolled out, DaemonSet pods missing, DaemonSet pods not scheduled, DaemonSet pods on wrong nodes, Job failed |
| Nodes | Node under pressure, Node near pod capacity |
| Capacity & scaling | Autoscaler at maximum, Autoscaler not reaching target, Namespace quota almost full, Cluster overcommitted, Quotas exceed cluster capacity |
| Storage | Persistent volume errors |

Each template starts with a check every 10 minutes. You can change the schedule in the create form. A condition must last for the time that the template states, such as 10 minutes for **Pod stuck pending**. So a pod that starts slowly or a short rollout does not fire the alert. Each row in the alert result names one resource, such as a cluster, namespace, and pod.

### Settings that some templates need

Most templates work with the [standard setup](../../how-to-guides/otel-collector/kubernetes-monitoring.md). Some read data that the `k8s_cluster` receiver (the Collector component that reads cluster state from the Kubernetes API) sends only with the setting in this table. The standard setup already reports `cpu` and `memory` in `allocatable_types_to_report`. So the last row applies only to a custom Collector configuration:

| Template | `k8s_cluster` receiver setting |
|----------|--------------------------------|
| Image pull or config error | Enable the `k8s.container.status.reason` metric. |
| Pods evicted | Enable the `k8s.pod.status_reason` metric. |
| Container out of memory | Enable the `k8s.container.status.last_terminated_reason` resource attribute. |
| Persistent volume errors | Enable the `k8s.persistentvolume.status.phase` metric. |
| Node under pressure | List `MemoryPressure`, `DiskPressure`, and `PIDPressure` in `node_conditions_to_report`. |
| Node near pod capacity | List `pods` in `allocatable_types_to_report`. |
| Cluster overcommitted, Quotas exceed cluster capacity | List `cpu` and `memory` in `allocatable_types_to_report`. |

For example, this receiver configuration turns on every setting in the table:

```yaml
k8s_cluster:
  node_conditions_to_report: [Ready, MemoryPressure, DiskPressure, PIDPressure]
  allocatable_types_to_report: [cpu, memory, pods]
  metrics:
    k8s.container.status.reason: {enabled: true}
    k8s.pod.status_reason: {enabled: true}
    k8s.persistentvolume.status.phase: {enabled: true}
  resource_attributes:
    k8s.container.status.last_terminated_reason: {enabled: true}
```

See [Collect more data from Kubernetes](../../how-to-guides/otel-collector/kubernetes-collect-more.md#enable-optional-diagnostic-metrics) for where receiver settings go in the Helm chart values.

The **New alert** page checks the data your project sent in the last hour. A template whose data Logfire has not seen shows **No data yet**. Point at the label to see which metric or setting is missing. A metric can also be missing because the cluster has nothing that reports it. For example, a cluster with no HorizontalPodAutoscaler sends no autoscaler metrics.

### Limits

A template fires only on data that arrives. If a node leaves the cluster, or the Collector stops sending metrics, the rows for that node or cluster stop arriving. The alert then resolves, even if the problem continues.

### More templates in Experimental

Ten more templates watch nodes, resource usage, storage, and the Collector itself. They are Experimental, because the limit above affects them most. For example, **Node not ready** resolves when the node stops reporting, and **Kubernetes metrics stopped** can resolve while the metrics are still missing.

To show them, open the **Early access** settings page, show the experimental features, and turn on **More Kubernetes alert templates**. The **Early access** page is available when your account belongs to an eligible organization, and on self-hosted deployments. The templates then appear in the same groups:

| Group | Templates |
|-------|-----------|
| Pods & containers | Container memory near limit, Container CPU near limit |
| Workloads | Job running too long |
| Nodes | Node not ready, Node readiness flapping, Node memory high, Node disk nearly full |
| Storage | Persistent volume filling up, Persistent volume inodes running out |
| Collector | Kubernetes metrics stopped |

Several of them read usage metrics from the `kubeletstats` receiver. The two persistent volume templates also need `volume` in its `metric_groups` and `k8s.volume.type` in its `extra_metadata_labels`. **No data yet** names what is missing for each template.

## Setting up

Follow [Kubernetes monitoring with the OTel Collector](../../how-to-guides/otel-collector/kubernetes-monitoring.md) to install the upstream `opentelemetry-kube-stack` Helm chart and connect it to your Logfire project. The balanced setup collects the full data set this view uses: cluster state, node, pod, and container metrics, pod logs, Kubernetes Events, and Kubernetes identity on telemetry.

Data starts flowing within a minute or two of the daemon pods reaching `Ready`. The chart wires the `k8s_attributes` processor into the daemon's trace pipeline so the **drill-down from a pod to the spans that pod emitted** in the [Live View](live.md) works out of the box.

The setup collects Kubernetes metrics once per minute, omits the kubelet volume group and broad Prometheus scrapes, and keeps the node conditions used by the findings summary. Host metrics are optional because the Kubernetes view gets node CPU and memory from kubelet metrics. After the standard setup works, you can [collect more Kubernetes data](../../how-to-guides/otel-collector/kubernetes-collect-more.md) or [measure and control Kubernetes monitoring volume](../../how-to-guides/otel-collector/kubernetes-reduce-volume.md) without breaking this page.

For the full per-piece breakdown (RBAC, both collector configs, the `k8s_attributes` processor's pod association chain, and a kind walkthrough), see the [custom Collector setup](../../how-to-guides/otel-collector/kubernetes-manual-setup.md). For an end-to-end article including a real application sending traces and unified dashboards, see [Full-stack Kubernetes observability with Logfire](https://pydantic.dev/articles/kubernetes-cluster-observability-logfire).

If you have not set anything up yet, the empty state on each tab has a **Set up** button that deep-links to the relevant page of the add-data wizard.

## Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| Clusters tab is empty or shows `pods: 0` | The cluster-scope collector (or the chart's `clusterMetrics` preset) is not running, or `k8s_cluster` is missing from the metrics pipeline. |
| Nodes tab CPU and memory columns are blank | A custom `kubelet_stats.metric_groups` list omits `node`. Add `node` to the list (the receiver and chart preset include it by default). |
| Pod row has no traces to drill into | The `k8s_attributes` processor is not on the trace pipeline, so spans never get `k8s.pod.name` etc. attached. The chart wires this in by default; if you assembled the setup by hand, see [the custom Collector reference](../../how-to-guides/otel-collector/kubernetes-manual-setup.md#what-k8sattributesprocessor-actually-does). |
| Cluster metrics appear duplicated across nodes | `k8s_cluster` is running on every replica without `k8s_leader_elector`. The chart configures the elector; from-scratch setups must add it. |
| Two clusters collide as one row in the **Clusters** tab | Check `k8s.cluster.uid`: distinct UIDs keep clusters separate even when names match. Without a UID, Logfire falls back to `k8s.cluster.name`. Set a unique `clusterName` for each name-only cluster via the chart's top-level `clusterName:` value or the `resource/cluster` processor in a custom setup. |
| Logs or Events are empty | Check the time range and environment. Confirm that the Collector sends pod logs and Kubernetes Events, with the cluster and resource identity used by the selected scope. Widen to the fleet view to check whether records arrived under a different identity. |
