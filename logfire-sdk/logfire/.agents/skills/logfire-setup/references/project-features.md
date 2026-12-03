# Configure a feature in a Logfire project

Use the instance, organization, and project the user selected. Inspect existing settings before creating a resource. Use an authorized project session for changes. An SDK write token only sends telemetry. If you cannot access the page, give the user the remaining steps and identify what you could verify. An empty time window does not establish that a feature is unused.

## Service levels

1. Under **Reliability**, open **SLOs**. On the introduction, select **Choose a service**, then **Add SLO** on the service row. On the populated list, **New SLO** offers a service or an LLM provider. For a service, pick a template such as **Availability**.
2. Agree on the population, bad events, target percentage, rolling window, environments, and notification channels for the generated burn-rate alerts. For example, an availability target could measure the fraction of checkout requests that succeed over 30 days. For a record-based target, review the live backtest before choosing **Create SLO**. For a metric target, check its burn-rate history after saving. Starting notification channels are optional.
3. Reopen the saved SLO and verify its scope, target, and window. The burn rate can still be unknown until enough data arrives. [Service levels](https://pydantic.dev/docs/logfire/observe/service-levels/)

## Feature flags

1. Choose a flag name, type, and code default that preserve the application's existing behavior. For a Python application, install `logfire[variables]`, call `logfire.configure()`, and declare the flag with `logfire.var()`.
2. Use a project API key with `project:read_variables` where the application resolves the flag. An authorized writer can create the remote flag and publish the requested value. Keep the existing traffic split unless the user requested a change.
3. Exercise the code default and a targeted read. For Python, compare `resolved.value` with the expected flag value inside `with flag.get(targeting_key=...) as resolved:`. Choose a test context where the remote value differs from the default so a fallback cannot pass as a successful remote read. [Managed variables](https://pydantic.dev/docs/logfire/manage/managed-variables/)

## Error tracking

1. Open **Error tracking**. Select **Set up error tracking** on the introduction, or **Enable Issues** on the disabled issues page. Review the filters and channels, then select **Enable Issue Tracking**. If the user wants in-app tracking only, leave channels empty and choose **Enable anyway**.
2. Open an existing grouped exception and its trace. To verify new grouping, exercise a controlled exception in a test service and environment included by the active filters, then allow time for grouping. If no suitable test request is available, keep the filters and verify the saved configuration. A plain error-level log lacks the exception data needed to form an issue.
3. Report the issue and trace you observed. If you could only confirm that tracking is enabled, say so. [Error tracking](https://pydantic.dev/docs/logfire/observe/issues/)

## Alerts

1. Open **Alerts** and choose a template or a custom query. The **HTTP 5xx errors** template matches individual server errors. Add a service filter if needed and choose **Preview results**.
2. Confirm **Check every**, **Look at rows from**, **Notify on**, and the intended recipients. Leave channels empty for an in-app alert. Reopen the saved alert and verify those settings.
3. Inspect its run history if a check has completed. A quiet alert can be configured correctly. Sending a test notification is a separate action. [Alerts](https://pydantic.dev/docs/logfire/observe/alerts/)

## Reports

1. The Reports introduction offers **Use this report template**, which opens **Slowest endpoints** with the template already selected. It ranks routes by p95 latency. From the reports list, choose **New report** for another template or a custom query.
2. Preview the query with the service filter and reporting period. Set the schedule and timezone. In **Delivery**, choose a channel if requested, or leave channels empty to keep results on the report page. Under **Review**, check the name and choose **Schedule report**.
3. Reopen the saved report and confirm the query, schedule, and delivery settings. Claim delivery only when a delivery record or the recipient confirms it.

## Product experiments

1. Open **Product Experiments**, choose **New experiment**, and select a feature flag with two variants sharing 100% of traffic and no targeting overrides. If a flag is ineligible, report the reason shown. Do not change a running rollout just to qualify it.
2. Select the **Control variant**. The other variant becomes the treatment. For **Successful outcome span**, enter the exact span name the app emits when the action succeeds. Start the experiment only when those choices are settled.
3. Reopen the experiment and verify its flag, variants, and outcome span. Report observed exposures or results separately. The saved experiment shows the control, treatment, and outcome even before it has exposures.

## Annotation queues

1. Open **Annotation queues** and choose **New queue**. Select **An agent's runs** for one agent. For **A query**, enter a filter such as `kind = 'span' AND is_exception AND service_name = 'checkout'` to review failed checkout spans. If your filter also selects logs, a matching log adds its immediate parent only when that parent is a completed span in the same trace. If the project lacks access to queues, tell the user.
2. Name the queue and apply any requested reviewer assignments. Reopen it and verify the source and reviewers.
3. When matching records exist, check one against the selection criteria. Leave the verdict to the reviewer. An empty queue can still have the correct source and assignments. [Human review](https://pydantic.dev/docs/logfire/evaluate/human-review/)
