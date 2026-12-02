---
title: Self-Hosted Logfire Overview
description: "Overview of self-hosted Pydantic Logfire, including production requirements and operational procedures."
---
# Self-Hosted Logfire Overview

Self-hosted Logfire runs the same product as the public Logfire deployment in your own Kubernetes environment. It is delivered through the official [Logfire Helm chart](https://github.com/pydantic/logfire-helm-chart).

Self-hosted Logfire is included in the [Enterprise plan](../../enterprise.md). Contact [sales@pydantic.dev](mailto:sales@pydantic.dev) for access to the private container images and commercial terms.

Use the [Logfire Helm chart README](https://github.com/pydantic/logfire-helm-chart) and its versioned `docs/` guides for the current chart commands and chart-version-specific values. These website docs focus on planning, architecture, examples, and operational procedures.

## Website Docs

* [Local quickstart](./local-quickstart.md): run a first install with the chart's `values.dev.yaml` file.
* [Architecture](./architecture.md): understand the main services, dependencies, and data flow.
* [Production requirements](./installation.md): plan the production values you need before installing the chart.
* [Examples](./examples.md): configure SSO connectors and exchange instance-admin tokens.
* [Troubleshooting](./troubleshooting.md): debug image pull, database, and runtime issues.
* [Bucket migration](./bucket-migration.md): migrate telemetry object storage buckets.
* [FusionFire database migration](./ff-database-migration.md): move the `ff` database to a new PostgreSQL instance.
* [Usage report](./usage-report.md): generate usage reports for self-hosted deployments.

## Chart Configuration Guides

Chart-version-specific configuration lives in the [Logfire Helm chart](https://github.com/pydantic/logfire-helm-chart/tree/main/charts/logfire) and is packaged under `docs/` inside the chart archive. The links below open the `main` branch, which can describe a newer chart than the one you install, so open the `logfire-<version>` tag from the [list of chart tags](https://github.com/pydantic/logfire-helm-chart/tags) for your installed release:

* [Networking & Istio](https://github.com/pydantic/logfire-helm-chart/blob/main/charts/logfire/docs/networking.md): hostnames, Gateway API, Ingress, ingest-only hostnames (`public.intake`), strict host enforcement, WebSockets, and Istio service mesh.
* [Databases, Storage & Sizing](https://github.com/pydantic/logfire-helm-chart/blob/main/charts/logfire/docs/databases-and-storage.md): PostgreSQL, post-deploy migrations, PgBouncer connection poolers, object storage bucket settings, Redis / Valkey, sizing presets, and bcache PVC resizing.
* [Security, TLS & External Secrets](https://github.com/pydantic/logfire-helm-chart/blob/main/charts/logfire/docs/security-and-secrets.md): Argo CD / ExternalSecrets / Reloader, `valueFrom` credentials, in-cluster HTTPS (`inClusterTls`), private CA certificates (`trustedCaBundle`), and Restricted Pod Security.
* [Authentication & Optional Features](https://github.com/pydantic/logfire-helm-chart/blob/main/charts/logfire/docs/features.md): Dex SSO, organization group mappings, admin bootstrap API keys, AI models, alert channels (Slack, PagerDuty), Fleet (OpAMP), AI Gateway, Remote MCP, and Source Maps.

## Production Prerequisites

A production deployment needs:

* A Kubernetes cluster with enough capacity for the selected sizing preset.
* Image pull credentials for Logfire's private images.
* PostgreSQL, with three databases: one for Logfire application data, one for FusionFire metadata, and one for Dex.
* Object storage using Amazon S3, Google Cloud Storage, Azure Storage, or an S3-compatible provider.
* A managed Redis instance.
* An identity provider supported by [Dex](https://dexidp.io/docs/connectors/).
* Kubernetes storage for scratch and ingest volumes, either through a default `StorageClass` or explicit storage class settings in values.

[Production requirements](./installation.md) explains what to decide for each service. The [Logfire Helm chart README](https://github.com/pydantic/logfire-helm-chart/tree/main/charts/logfire) of your chart version states the supported versions and settings.

## Upgrades

Each chart version has a [GitHub release](https://github.com/pydantic/logfire-helm-chart/releases) with **Upgrade notes** and **Breaking changes** sections. Before you upgrade, read these sections for every version after your current one, up to and including the target version. You can then upgrade to the target version in one `helm upgrade`.

The backend and FusionFire migrations run as Helm pre-upgrade jobs, before the new pods start. The running pods keep serving requests during the migrations, because the migrations keep blocking locks short:

* Index changes use `CONCURRENTLY`.
* Validations of large tables use locks that do not block reads or writes.
* A statement that needs a stronger lock sets a short lock timeout, usually under a second. If it cannot get the lock in that time, the migration fails and Kubernetes runs the job again.

## Moving From Logfire Cloud

There is no supported way to move existing data from Logfire Cloud to a self-hosted instance. Point your applications at the self-hosted instance, and keep access to Logfire Cloud until you no longer need the data there.

## Client Configuration

After deploying self-hosted Logfire, create a project and copy its write token from
**Project → Settings → Write tokens**. Set it before running your application:

```bash
export LOGFIRE_TOKEN="your-write-token"
```

Point the SDK at your Logfire base URL:

```python
import logfire

logfire.configure(
    advanced=logfire.AdvancedOptions(base_url='https://logfire.example.com'),
)
```

For local development, you can instead sign in and save project credentials with
the CLI. These commands require [`uv`](https://docs.astral.sh/uv/); pass the same
base URL to both:

```bash
uvx logfire-cli --base-url="https://logfire.example.com" auth
uvx logfire-cli --base-url="https://logfire.example.com" init
```
