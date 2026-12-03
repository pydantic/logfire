# Configure a feature in a Logfire project

Use the instance, organization, and project the user selected. Inspect existing settings before creating a resource. Use an authorized project session for changes. An SDK write token only sends telemetry. If you cannot access the page, give the user the remaining steps and identify what you could verify. An empty time window does not establish that a feature is unused.

## Service levels

1. Open the project's SLO list and choose the service or LLM provider the user wants to track. For a service, choose an availability, latency, or custom target. For a provider, open its SLO settings.
2. Agree on the population, bad events, target percentage, rolling window, environments, and notification channels for the generated burn-rate alerts. For example, an availability target could measure the fraction of checkout requests that succeed over 30 days. Preview matching records for a record-based target.
3. Reopen the saved SLO and verify its scope, target, and window. The burn rate can still be unknown until enough data arrives. [Service levels](https://pydantic.dev/docs/logfire/observe/service-levels/)

## Feature flags

1. Choose a flag name, type, and code default that preserve the application's existing behavior. For a Python application, install `logfire[variables]`, call `logfire.configure()`, and declare the flag with `logfire.var()`.
2. Use a project API key with `project:read_variables` where the application resolves the flag. An authorized writer can create the remote flag and publish the requested value. Keep the existing traffic split unless the user requested a change.
3. Exercise the code default and a targeted read. For Python, read the resolved value inside `with flag.get(targeting_key=...) as resolved:`. Choose a test context where the remote value differs from the default so a fallback cannot pass as a successful remote read. [Managed variables](https://pydantic.dev/docs/logfire/manage/managed-variables/)

## Error tracking

1. Open **Error tracking**. Enable tracking if needed and preserve the requested filters and notification channels. Channels are optional.
2. Open an existing grouped exception and its trace. To verify a new setup end to end, exercise a controlled exception in an instrumented development request and allow time for grouping. A plain error-level log lacks the exception data needed to form an issue.
3. Report the issue and trace you observed. If you could only confirm that tracking is enabled, say so. [Error tracking](https://pydantic.dev/docs/logfire/observe/issues/)

## Alerts

1. Open **Alerts** and choose a template or a custom query. For example, preview an HTTP 5xx template against the intended service before picking a threshold.
2. Confirm the firing condition, lookback, evaluation frequency, and recipients. Reopen the saved alert and verify those settings.
3. Inspect its run history if a check has completed. A quiet alert can be configured correctly. Sending a test notification is a separate action. [Alerts](https://pydantic.dev/docs/logfire/observe/alerts/)

## Reports

1. Open **Reports** and choose **New report**. Select the requested template or query. For a latency summary, **Slowest endpoints** ranks routes by p95 latency.
2. Preview the query with the service filter and reporting period. Set the delivery schedule, timezone, and notification channel. Review the settings and choose **Create report**.
3. Reopen the saved report and confirm the query, schedule, and destination. Claim delivery only when a delivery record or the recipient confirms it.

## Product experiments

1. Open **Product Experiments** and choose a feature flag with two variants sharing 100% of traffic and no targeting overrides. If a flag is ineligible, report the reason shown. Do not change a running rollout just to qualify it.
2. Identify the control and treatment. Choose the successful outcome span with the user, such as a completed checkout. Start the experiment only when those choices are settled.
3. Reopen the experiment and verify its flag, variants, and outcome span. Report observed exposures or results separately. A saved experiment with no exposures has no measured winner.

## Annotation queues

1. Open **Annotation queues** and choose **New queue**. Select **An agent's runs** for one agent or **A query** for specific completed spans. If the project lacks access to queues, tell the user.
2. Name the queue and apply any requested reviewer assignments. Reopen it and verify the source and reviewers.
3. When matching records exist, check one against the selection criteria. Leave the verdict to the reviewer. An empty queue can still have the correct source and assignments. [Human review](https://pydantic.dev/docs/logfire/evaluate/human-review/)
