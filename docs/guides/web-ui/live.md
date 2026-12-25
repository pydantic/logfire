---
title: "Logfire: Live View - Monitor Spans & Traces in Real Time"
description: "Use Logfire Live View to watch traces and logs in real time. Pivot into the SQL search pane to deep-dive and explore your traces."
---
# Live View

The <OpenInLogfire path="" variant="inline" label="live view" /> is the focal point of **Logfire**, where you can see traces arrive in real-time.

The live view is useful for watching what's going on within your application in real-time (as the name suggests). You can also explore historical data in the **search pane**.

## SQL search pane

To search the live view, click **Search & filter with SQL…** (keyboard shortcut `/`), this opens the search pane:

![Search box](../../images/guide/live-view-search.png)

### SQL Search

For confident SQL users, write your queries directly here. For devs who want a bit of help,
you can [describe what you want in your own words](#ask-in-language-get-sql) instead.
You can also start from a ready-made filter in the **Quick** tab or the **Examples** list, see more on this below.

**WHERE clause**
You're searching inside the `WHERE` clause of a SQL query on the `records` table.
It has auto-complete & schema hints, so try typing something to get a reminder. The query runs shortly after you stop typing. To run it immediately, click **Run query** or use the
keyboard shortcut `cmd+enter` (or `ctrl+enter` on Windows/Linux).

Note: you can run more complex queries in [SQL Workbench](explore.md).

The records table fields are documented in the [SQL reference](../../reference/sql.md).

To filter on a common field without typing it, select a pill under **Add filter…** below the editor:

![Search box reference](../../images/guide/live-view-reference.png)

If you're not sure where to start, select **Examples** for ready-made queries.

![Search box start here](../../images/guide/live-view-start-here.png)

### Ask in Language, Get SQL

When your organization has turned on **Proactive AI enabled** in its settings, type what you want in the query editor, in your own words, and Logfire suggests the SQL as you type. Press `Tab` to accept a suggestion, or `Escape` to dismiss it.

![Search box natural language](../../images/guide/live-view-natural-language.png)

This is useful if you're not confident with SQL and/or can't quite remember how to format more complicated clauses. If you have some SQL already, select **Suggest an update** and describe the change you want, or select **Explain query** for a summary of what the query does. These options appear when AI features are enabled for your organization.

Under the hood this feature uses an LLM running with [Pydantic AI](https://github.com/pydantic/pydantic-ai).

### Quick, Recent, and Saved

Three tabs below the editor help you build and reuse queries:

- **Quick**: suggested filters based on the records in view. Clicking one adds it to the SQL editor.
- **Recent**: the queries you ran recently.
- **Saved**: your [saved searches](saved-searches.md).

Clicking several filters adds them to your query with a SQL `AND`. If you'd like something other than an `AND`, you
can replace it with alternative SQL operators like `OR`, or `NOT`.

## Details panel closed

![Logfire live view collapsed](../../images/guide/live-view-collapsed-annotated.png)

This is what you'll see when you come to the live view of a project with some data.

1. **Organization and project labels:** In this example, the organization is `christophergs`, and
   the project is `docs-app`. You can click the organization name to go to the organization overview page;
   the project name is a link to this page.

2. **Environment:** In the above screenshot, this is set to `all envs`.
   See the [environments docs](../../how-to-guides/environments.md) for details.

3. **Timeline:** This shows a histogram of the counts of spans matching your query over time. The blue-highlighted section corresponds to the time range currently visible in the scrollable list of traces below. You can click at points on this line to move to viewing logs from that point in time.

4. **Status label:** This shows **Live** while you are receiving live data, and **Paused** when you pause the live tail. Other states include **Connecting**, **Reconnecting**, **Disconnected**, and **Error**. If you have a syntax error in your query, the search button shows **Search error**.

5. **Level, Service, scope, and tags visibility filters:** Here you can control whether certain spans are displayed based on their level, service, scope, or tags. Important note: this only filters data **currently on the screen**.

6. **A collapsed trace:** The `+` symbol to the left of the span message indicates that this span has child spans, and can be expanded to view them by clicking on the `+` button.

7. **Scope label:** This pill contains the `otel_scope_name` of the span. This is the name of the OpenTelemetry scope that produced the span. Generally, OpenTelemetry scopes correspond to instrumentations, so this generally gives you a sense of what library's instrumentation produced the span. This will be logfire when producing spans using the logfire APIs, but will be the name of the OpenTelemetry instrumentation package if the span was produced by another instrumentation. You can hover to see version info.

[//]: # 'note we rely on the sane_lists markdown extension to "start" a list from 17!'

## Details panel open

![Logfire OpenAI Image Generation](../../images/guide/live-view-details-panel-open-annotated.png)

When you click on a span in the Traces Scroll, it will open the details panel, which you can see here.

1. **Level icon:** This icon represents the highest level of this span and any of its descendants.

2. **Details panel orientation toggle, and other buttons:** The second button copies a link to view this specific span. The X closes the details panel for this span.

3. **Exception warning:** This exception indicator is present because an exception bubbled through this span. You can see more details in the Exception Traceback details tab.

4. **Pinned span attributes:** This section contains some details about the span. The link icons on the "Trace ID" and "Span ID" pills can be clicked to take you to a view of the trace or span, respectively.

5. **Details tabs:** These tabs include more detailed information about the span. Some tabs, such as the Exception Details tab, will only be present for spans with data relevant to that tab.

6. **Arguments panel:** If a span was created with one of the logfire span/logging APIs, and some arguments were present, those arguments will be shown here, displayed as a Python dictionary.

7. **Attributes:** Full span attributes panel - when any attributes are present, this panel will show the full list of OpenTelemetry attributes on the span.

## Check the health of a span's service

When a span looks slow or failed, find out whether only this request had the problem or the whole service has it. Click the span. The details panel shows the health of the span's service under the pinned span attributes.

![Service health in the Live View details panel](../../images/guide/live-view-service-health.png)

The panel covers the time range of the Live View and shows:

- **Requests, Error rate, Latency p50, and Latency p95** for the service, each with a trend line. p50 is the median latency. p95 is the latency that 95% of requests stay under. A dashed line on each trend marks when this span ran.
- Links to the traces behind the numbers. Select the **Error rate** value to filter Live View to the failed spans of the service, or the **Latency p95** value to filter to its slowest spans.
- **Top operations**: the operations of the service, sorted by **Calls**, **Error rate**, or **p95**. The operation of this span has a highlight. Each row has links to an example span and to the slowest span or the latest error.
- **Open service**. This link opens the service on the [Services](services.md) page.

Click the service name to collapse the panel to one line with its request count, error rate, and p95 latency. Logfire remembers your choice in this browser.

The panel shows only for spans that name a service. A span names its service in the `service.name` resource attribute. Logfire does not show the panel for the OpenTelemetry default `unknown_service`, or on [public trace links](public-traces.md).
