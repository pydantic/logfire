---
title: "Change application telemetry settings with Fleet"
description: "Connect a Python, Node.js, Java, .NET, or Go application to Fleet, then change its log level, rate limits, sampling, data privacy, and exports from Logfire without a redeploy."
---
# Manage applications

Change what a running application records and sends: its minimum log level, rate limits, sampling (keeping a representative subset of traces to control cost and volume), data privacy (scrubbing, which hides values matching configured patterns at export once a policy applies, and attribute redaction), and which signals it exports (traces, metrics, and logs). You change these from Logfire, with no restart or redeploy.

!!! note "Beta"

    Fleet, and its support for the Open Agent Management Protocol (OpAMP), is in beta. Its features, settings, and packages can change between releases.

Each application has its own **SDK policy**, edited directly inside the application's panel on the **SDKs** tab. A policy sets only the settings you choose; every other setting stays as the application configured it (**Application controlled**). See [Change policies](policies.md).

## Before you start

- Your application sends data to Logfire with a [write token](../../../how-to-guides/create-write-tokens.md) (the credential your deployed app uses to send data to a Logfire project) from **Project settings → Security & access → Write tokens**. If it does not send telemetry yet, you can create a write token and copy its export variables during setup under **Set up telemetry to Logfire**. Fleet manages SDK settings; it does not replace your write token.
- You can add a Fleet package to the application, as shown below for each language.

## Connect an application

### 1. Name the application

1. In **Fleet management**, open **SDKs** and select **Add application**.
2. Enter the **Application name** (unique in the project; Fleet suggests services already sending data, and this becomes `OTEL_SERVICE_NAME`), choose **What does your application use?**, pick when the **Connection key expires after** (90 days, 180 days, or **1 year** by default), and optionally set an **Environment** label.
3. Select **Continue to install** (or **Continue to setup** for **Another application**).

![The Connect an application dialog with application name, setup selector, key lifetime, and environment](../../../images/fleet/connect-application.png)

### 2. Install Fleet support (Step 1 of 3)

Install the Fleet package for your language. Under **Application setup summary**, you can select **Review settings** to inspect or adjust the application's starter SDK policy before setup creates it. Then select **Create policy, assignment and key** (or **Create assignment and key** / **Create connection key** when reusing a policy) to move to Step 2, which shows your connection environment variables alongside the code and start commands below.

=== "Python with Logfire"

    Requires Python 3.11+ and Logfire 5.5.0 or later (5.x or 6.x). If you are upgrading from 4.x, read the [5.x upgrade notes](../../../release-notes.md#upgrading-from-4x-to-5x) first.

    ```bash
    pip install 'logfire[fleet]>=5.5.0,<7'
    # or with uv:
    uv add 'logfire[fleet]>=5.5.0,<7'
    ```

    In Step 2, add `fleet=True` to your `logfire.configure()` call. Keep its other arguments and your instrumentations (the libraries that record what your code does):

    ```py skip-run="true" skip-reason="external-connection" hl_lines="5"
    import logfire

    logfire.configure(
        service_name='checkout-api',  # the application name you entered in Fleet
        fleet=True,
    )
    ```

    Setting `LOGFIRE_FLEET=true` in the environment does the same without a code change. The policy then applies to everything the SDK sends, on every exporter, the console included. Setup also sets `LOGFIRE_CONSOLE=false` to turn off local console output without stopping telemetry export.

    `configure()` never raises for Fleet: without the `fleet` extra or without a Fleet endpoint (`OTEL_OPAMP_ENDPOINT` or `FleetOptions(endpoint=...)`), it warns with `LogfireFleetWarning` and the SDK runs with its own settings. That lets you deploy the code before adding the Fleet environment variables.

    To set the connection in code instead of the environment, pass `fleet=FleetOptions(...)` from `logfire.fleet`. See the [Python Logfire guide](https://github.com/pydantic/opamp-clients/blob/main/docs/python-otel.md#the-logfire-sdk-logfireconfigurefleettrue) for the full reference. On Logfire 5.1 to 5.4, install `'logfire-fleet-otel[logfire]'` and replace `logfire.configure(...)` with `logfire_fleet_otel.configure_logfire(...)`, using the same arguments; see [configure_logfire](https://github.com/pydantic/opamp-clients/blob/main/docs/python-otel.md#the-logfire-sdk-configure_logfire).

=== "Python with OpenTelemetry"

    Requires Python 3.11+. Keeps your existing OpenTelemetry (the open industry standard for collecting traces, metrics, and logs) instrumentations. See the [Python OpenTelemetry guide](https://github.com/pydantic/opamp-clients/blob/main/docs/python-otel.md) for configuration and deployment examples.

    ```bash
    pip install logfire-fleet-otel
    # or with uv:
    uv add logfire-fleet-otel
    ```

    In Step 2, after setting the connection variables below, start your application with the OpAMP launcher:

    ```bash
    export OTEL_PYTHON_DISTRO=opamp
    export OTEL_PYTHON_CONFIGURATOR=opamp
    opentelemetry-instrument python app.py
    ```

    **Set up in code instead?** If your application sets up OpenTelemetry itself, keep that setup and add one call after it. Start the application as usual (`python app.py`), without the two `OTEL_PYTHON_*` variables:

    ```py skip-run="true" skip-reason="external-connection"
    import logfire_fleet_otel

    # ...your existing OpenTelemetry setup...
    logfire_fleet_otel.manage()
    ```

    No setup of your own yet? Call `logfire_fleet_otel.configure()` in its place: it builds the SDK from the `OTEL_*` variables and joins Fleet. See [In code](#in-code) for what changes.

=== "Node.js"

    Requires Node.js 22+. Uses OpenTelemetry automatic instrumentation. See the [Node.js guide](https://github.com/pydantic/opamp-clients/blob/main/docs/node-otel.md) for configuration and deployment examples.

    ```bash
    npm install @pydantic/logfire-fleet-otel
    ```

    In Step 2, after setting the connection variables below, start your application with `--import`:

    ```bash
    node --import @pydantic/logfire-fleet-otel/register app.js
    ```

    **Set up in code instead?** If your application starts its own `NodeSDK`, keep that setup and call `manage()` after it, in place of `--import`. Start the application as usual (`node app.js`):

    ```js
    import { manage } from '@pydantic/logfire-fleet-otel'

    sdk.start() // your existing NodeSDK
    const fleet = manage()

    // On shutdown, await fleet.shutdown() before sdk.shutdown().
    ```

    See [In code](#in-code) for what changes.

    With the Logfire SDK (`@pydantic/logfire-node` 0.22.0 or later), choose **Node.js • Logfire SDK** in setup. Install `@pydantic/logfire-fleet-otel`, then add `fleet: true` to your `logfire.configure()` call in place of `--import` and `manage()`. Setting `LOGFIRE_FLEET=true` in the environment does the same without a code change.

=== "Java"

    Requires Java 17+. Adds the Fleet extension to the OpenTelemetry Java agent `2.31.1`.

    ```bash
    curl -sSfLo opentelemetry-javaagent.jar https://repo1.maven.org/maven2/io/opentelemetry/javaagent/opentelemetry-javaagent/2.31.1/opentelemetry-javaagent-2.31.1.jar
    curl -sSfLo logfire-fleet-javaagent-extension.jar https://repo1.maven.org/maven2/dev/pydantic/logfire-fleet-javaagent-extension/0.2.0/logfire-fleet-javaagent-extension-0.2.0.jar
    ```

    In Step 2, after setting the connection variables below, start your application with the agent and extension:

    ```bash
    java -javaagent:opentelemetry-javaagent.jar \
      -Dotel.javaagent.extensions=logfire-fleet-javaagent-extension.jar \
      -jar app.jar
    ```

    See the [Java guide](https://github.com/pydantic/opamp-clients/blob/main/docs/javaagent.md) for configuration and deployment examples.

=== ".NET"

    Requires .NET 8+ on Linux (glibc, x64 or ARM64). Adds the Fleet plugin to OpenTelemetry automatic instrumentation `1.17.0`. For Alpine, macOS, or Windows, follow the [.NET guide](https://github.com/pydantic/opamp-clients/blob/main/docs/dotnet-otel.md).

    ```bash
    dotnet add package OpenTelemetry.AutoInstrumentation --version 1.17.0
    dotnet add package Logfire.Fleet.AutoInstrumentation
    dotnet publish -c Release -r "linux-$([ "$(uname -m)" = aarch64 ] && echo arm64 || echo x64)" --self-contained false -o ./publish
    ```

    In Step 2, after setting the connection variables below, set the plugin variable and run your published app with `./instrument.sh`:

    ```bash
    export OTEL_DOTNET_AUTO_PLUGINS="Logfire.Fleet.AutoInstrumentation.Plugin, Logfire.Fleet.AutoInstrumentation"
    cd ./publish
    ./instrument.sh dotnet App.dll
    ```

=== "Go"

    Requires Go 1.26+ for the pinned `v0.2.1` module below. One call in `main` sets up OpenTelemetry and keeps your instrumentations.

    ```bash
    go get github.com/pydantic/opamp-clients/go/opampotel@v0.2.1
    ```

    ```go
    package main

    import (
    	"context"
    	"log"

    	"github.com/pydantic/opamp-clients/go/opampotel"
    )

    func main() {
    	ctx := context.Background()
    	// Replaces your OpenTelemetry SDK setup. Keep your instrumentations.
    	sdk, err := opampotel.Setup(ctx)
    	if err != nil {
    		log.Fatal(err)
    	}
    	defer sdk.Shutdown(context.Background())
    	// ...
    }
    ```

    See the [Go guide](https://github.com/pydantic/opamp-clients/blob/main/docs/go-otel.md) for configuration and deployment examples.

=== "Another application"

    Any application that speaks OpAMP and implements the [Logfire SDK policy contract](https://github.com/pydantic/opamp-clients/blob/main/docs/sdk-contract.md) can connect using the endpoint and connection key in the next step.

### 3. Set connection variables and start (Step 2 of 3)

Save the **Fleet connection key** (shown once) in your secret manager. Switch between **Local terminal** (prompts for the key without echoing it) and **Secret manager** (deployment assignments) to set these environment variables before starting the application:

| Variable | Value |
| --- | --- |
| `OTEL_OPAMP_ENDPOINT` | US: `wss://logfire-us.pydantic.dev/v1/opamp`. EU: `wss://logfire-eu.pydantic.dev/v1/opamp`. Use your project's region. |
| `OTEL_OPAMP_HEADERS` | `Authorization=Bearer%20<Fleet connection key>`. Replace `<Fleet connection key>` with the key from setup. `%20` is the encoded space between `Bearer` and the key, required by OpenTelemetry's header format. |
| `OTEL_SERVICE_NAME` | The application name you entered in Fleet, for example `checkout-api`. This names the application in Fleet. |

For self-hosted Logfire, use your [Logfire host](../../../reference/self-hosted/overview.md#client-configuration) with `/v1/opamp`, replacing `https://` with `wss://`: for example, `wss://logfire.example.com/v1/opamp`. If setup shows a different URL, use that.

!!! note "Application keys do not renew automatically"

    Fleet does not renew an application's connection key. [Rotate it](#rotate-an-applications-connection-key) before it expires, or the application stops receiving setting changes. Its telemetry write token continues to work either way.

Select **Continue to check connection**.

### 4. Check the connection (Step 3 of 3)

Start or restart your application, then wait a few seconds for Step 3 to show it as connected.

Each language has a full guide in [pydantic/opamp-clients](https://github.com/pydantic/opamp-clients), including frameworks and deployment examples.

### In code

In **Step 2 of 3 (Connect)**, choose **In my code** for Python with OpenTelemetry or Node.js. With `manage()`, your application keeps its own OpenTelemetry setup, and Fleet places its controls in front of every exporter that setup has:

- **Applied:** minimum log level, log rate limit, data privacy (scrubbing and attribute redaction), and which signals are exported.
- **Kept in your code:** the sampler (head sampling, sampling rules, and trace rate limit) and the instrumentations. At startup, the application logs a warning listing these unsupported controls and advertises only its supported controls to Fleet. If you publish a policy that overrides sampling, trace rate limit, or instrumentations, Fleet withholds it from that instance (showing **Pending** while keeping its previous settings), and the client refuses it (`FAILED`) if sent directly.

The connection still comes from `OTEL_OPAMP_ENDPOINT` and `OTEL_OPAMP_HEADERS`. Call `manage()` once, after your setup: with no SDK set up, it warns and the application runs unmanaged. For full control, including sampling and trace rate limits, use the launcher (`opentelemetry-instrument` or `--import`) or, in Python, `logfire_fleet_otel.configure()`. The [Python](https://github.com/pydantic/opamp-clients/blob/main/docs/python-otel.md#an-sdk-set-up-already-manage) and [Node.js](https://github.com/pydantic/opamp-clients/blob/main/docs/node-otel.md#an-sdk-set-up-already-manage) guides cover `manage()` in full.

## Check the connection

Within a few seconds of starting, Step 3 shows the application as connected and reports how many instances applied its policy:

![Step 3 of application setup, showing the application connected and its policy applied on one instance](../../../images/fleet/application-connected.png)

Once telemetry arrives, Step 3 also displays a live received-telemetry pulse for spans (individual units of work inside a trace), logs, and metrics received over the last 10 minutes.

The **SDKs** tab summarizes connected applications and data volume, then lists one row per application (covering every running instance) with its **Application** (and environment), **OpenTelemetry SDK versions**, **SDK policy**, **Instances**, **Status**, **Connection / last change**, and **Stored** count for the selected time range. Select an application to edit its SDK policy inline, inspect running instances, health, and instrumentations, check recent warnings and errors, rename it, or delete it.

![The SDKs tab table listing connected applications with their OpenTelemetry SDK versions, SDK policy, instance count, status, connection, and stored volume](../../../images/fleet/sdks.png)

## Try a policy change

1. On the **SDKs** tab, select your application to open its panel.
2. Under **Log levels and rate limits**, set **Minimum log level** to **Warn**.
3. Select **Review changes**, then **Publish and apply**.

Within seconds the application stops sending info logs to [Live View](../live.md), with no restart or deploy. Set it back to **Application controlled** and publish again to undo.

## Rotate an application's connection key

Fleet warns 14 days before an application's connection key expires, and can [send that warning to a channel](collectors.md#get-notified-about-key-problems). To rotate it without losing contact:

1. In **Fleet management**, select **Settings** and open the application's connection key (or open it from the application's panel).
2. Choose **Replacement expires after** (90 days, 180 days, or 1 year), select **Issue a replacement key**, and copy the new key (shown once).
3. Update `OTEL_OPAMP_HEADERS` to `Authorization=Bearer%20<new key>` in your secret manager and restart the application.
4. Return to the key panel and watch the live connection counts for **This key** and **Replacement** (select **Check again** to refresh). Once at least one instance connects with the replacement and zero instances remain on the old key, select **Revoke key** for a planned revocation of the old key.

!!! warning "Compromised keys"

    If a connection key is leaked, select **Revoke key now** (or **Revoke key** without issuing a replacement) instead of waiting for replacement connections. Connected instances using that key lose their Fleet connection right away; their telemetry write tokens keep working.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| The application never connects | Check that the Fleet package loads before your application starts, and that `OTEL_OPAMP_ENDPOINT` and `OTEL_OPAMP_HEADERS` (`Authorization=Bearer%20<key>`) are set in the application's environment. Check the application logs for HTTP 401 or 403 authentication errors. |
| Connected, but a policy stays **Pending** or reports **Failed** | Open the application on **SDKs**. Fleet withholds policies that override controls an instance does not support (for example, sampling, trace rate limit, or instrumentations for an application set up [in code](#in-code)), or reports which setting the client could not apply and why. |
| Connected, but health shows **Degraded** | Check **Overview** for a summary of recent SDK export counter errors (last 5 minutes), or open the application on **SDKs** to inspect each degraded instance's reported health errors and **Logs** (**Warnings and errors**). |
| A setting shows as unsupported | Not every SDK integration supports every control. Check the language's guide in `pydantic/opamp-clients` for supported controls. |
| No telemetry arrives | Fleet does not send telemetry. Check the application's write token (`LOGFIRE_TOKEN` or `OTEL_EXPORTER_OTLP_HEADERS`) and region settings. |
| Node.js prints `MetadataLookupWarning` at start | OpenTelemetry's Google Cloud (GCP) resource detector found no GCP metadata server, so it is harmless outside GCP. Set `OTEL_NODE_RESOURCE_DETECTORS=host,os,process,serviceinstance,container,env` (and add your cloud provider's detector when running in the cloud). |

## Next steps

- [Change policies](policies.md): edit sampling rules, data privacy, and exports, and preview rules on recent spans and logs before publishing.
- [Scrubbing](../../../how-to-guides/scrubbing.md): what Logfire redacts by default.
