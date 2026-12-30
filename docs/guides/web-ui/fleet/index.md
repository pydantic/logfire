---
title: "Fleet: manage Collectors and SDKs from Logfire"
description: "Change what your OpenTelemetry Collectors and application SDKs collect, and where they send it, from Logfire, without editing files on each machine or redeploying."
---
# Fleet

Change what your OpenTelemetry Collectors and applications collect, and where they send it, from Logfire: no config files to edit on each machine and no redeploys.

!!! note "Beta"

    Fleet, and its support for the Open Agent Management Protocol ([OpAMP](https://opentelemetry.io/docs/specs/opamp/)), is in beta. Its features, settings, and packages can change between releases.

Your telemetry reaches Logfire from two kinds of software, and Fleet manages both:

- **Collectors**: an OpenTelemetry Collector is a separate program that sits between your apps and Logfire, gathering host metrics, log files, or application telemetry and forwarding it. Fleet manages Collectors on hosts (servers, virtual machines, laptops) and in Kubernetes clusters. See [Manage Collectors](collectors.md).
- **Applications**: the SDK inside your application decides what it records and sends. Fleet changes its settings while it runs: minimum log level, rate limits, sampling (keeping a representative subset of traces to control cost and volume), data privacy (scrubbing, which hides values matching configured patterns at export once a policy applies, and attribute redaction), and signal exports (traces, metrics, and logs). See [Manage applications](applications.md).

Fleet-managed Collectors and applications take their settings from a **policy**: a versioned set of settings you edit and publish in Logfire. A **Collector policy** holds a Collector's whole pipeline (what it receives, how it processes data, and where it sends it) and lives on the **Policies** tab. An **SDK policy** belongs to one application on the **SDKs** tab; it sets only the controls you choose and leaves the rest to the application. A Collector configured elsewhere, such as by Kubernetes tools like Helm or GitOps, can [show in Fleet](existing-collectors.md) as **Report only** while keeping its own configuration. See [Change policies](policies.md).

Clients connect over OpAMP, the OpenTelemetry standard for managing telemetry software remotely. Each client reports its health and active settings, so Fleet also shows what runs where.

## Find Fleet in Logfire

Fleet is on for every Logfire Cloud plan, and available as an optional feature on Enterprise Self-Hosted. Open **Infrastructure → Fleet management** in your project's sidebar. The [Hosts](../hosts.md), [Kubernetes](../kubernetes.md), and [Services](../services.md) pages also link to it.

If Fleet was turned off in your browser, opening any Fleet URL offers **Turn on Fleet** to bring it back in that browser; hiding Fleet does not stop your Collectors, applications, or policies.

![The Collectors tab of Fleet management, showing the five tabs and listing each Collector with its connection, health, policy status, and policy](../../../images/fleet/collectors.png)

The page has five tabs:

- **Overview**: items needing attention, client counts, **Data volume** for Collectors and SDKs, policy activity, and a **Recent changes** timeline.
- **Flows**: where your published Collector policies receive data and send it, with reported rates.
- **SDKs**: connected applications, each with an inline SDK policy editor, instances, and logs. **Add application** connects one.
- **Collectors**: host and Kubernetes Collectors with connection, health, policy status, and policy. **Add Collector** connects a host, cluster, or existing Collector.
- **Policies**: Host Collector and Kubernetes Collector policies. **Add policy** creates one.

Use the header time picker (up to the last day) for **Data volume**, **Flows**, and stored counts, **How this works** for a short five-page tour, and **Settings** for keys, [key notifications](collectors.md#get-notified-about-key-problems), and **Disconnected hosts** cleanup.

## When to use Fleet

Use Fleet when you run Collectors or applications on more than a few machines and want to change them from one place: lower sampling during an incident, stop debug logs, scrub a sensitive attribute, or add a log file to every host, then see which clients applied the change.

You do not need Fleet to send data to Logfire. An application calling `logfire.configure()`, or a Collector you configure yourself, sends data without it.

## Limits

Your plan sets organization-wide limits across all projects (connected SDK instances do not count toward the Collector limit):

| Plan | Connected Collectors | Applications | Collector policies |
| --- | --- | --- | --- |
| Personal | 20 | 3 | 3 |
| Team | 100 | 5 | 5 |
| Growth | 1,000 | 50 | 50 |
| Enterprise Cloud | 10,000 | Unlimited | Unlimited |
| Enterprise Dedicated | Custom | Unlimited | Unlimited |
| Enterprise Self-Hosted | Unlimited | Unlimited | Unlimited |

Fleet shows your usage when you reach a limit. If a plan change leaves you over a limit, existing applications and Collector policies keep working, and already-connected Collectors stay connected; however, once over the connected Collector limit, a Collector that disconnects cannot reconnect to Fleet until connected Collectors drop below the limit.

## Next steps

- [Manage Collectors](collectors.md): install a Collector on one or many hosts, or connect a Kubernetes cluster.
- [Connect an existing Collector](existing-collectors.md): see a Collector you already run without letting Fleet change its configuration.
- [Manage applications](applications.md): connect a Python, Node.js, Java, .NET, or Go application.
- [Change policies](policies.md): edit policies, preview rules on recent telemetry, publish, and roll back.
