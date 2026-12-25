---
title: "Logfire Alerts: Status Monitoring & Error Notifications"
description: "Learn how to create alerts based on SQL query conditions (e.g., error count threshold). Use Logfire to track status changes and send notifications to Slack."
---
With **Logfire**, use <OpenInLogfire path="alerts" variant="inline" label="Alerts" /> to notify you when certain conditions are met.

![Logfire alerts screen](../../images/guide/browser-alerts-full.png)

## Create an alert

Let's see in practice how to create an alert.

1. Go to the **Alerts** section in the left sidebar.
2. Click the **New alert** button. You'll land on a picker offering three starting points:
    - **Custom query**: start from a blank SQL editor (use this if your scenario isn't covered below).
    - **SLO**: define a service level objective (SLO) and Logfire wires up the burn-rate alerts automatically. Best when you have a clear contract (uptime, latency, error budget).
    - **Templates**: ready-to-tune alerts for common cases: exceptions, HTTP 5xx, slow database queries, LLM errors, queue backlog, and more. Each one prefills the name, description, query, and evaluation timing. You tune the threshold and pick a channel. For Kubernetes clusters, see [Alert on Kubernetes problems](kubernetes.md#alert-on-kubernetes-problems).

![New alert picker](../../images/guide/browser-alerts-new.png)

Click **Customize** on any template (or **Start** on the custom-query card) to open the create form.

![Create alert form](../../images/guide/browser-alerts-create.png)

The **Query** field is where you define the conditions that will trigger the alert.
For example, you can set up an alert to notify you when the number of errors in your logs exceeds a certain threshold.

On our example, we're going to set up an alert that will trigger when an exception occurs in the `api` service
and the route is `/members/{user_id}`.

```sql
SELECT trace_id, exception_type, exception_message FROM records  -- (1)!
WHERE
    is_exception and
    service_name = 'api' and
    attributes->>'http.route' = '/members/{user_id}'  -- (2)!
```

1. The `SELECT ... FROM records` statement is the base query that will be executed. The **records** table contains the spans and logs data. `trace_id` links to the trace in the live view when viewing the alert run results in the web UI.
2. The `attributes` field is a JSON field that contains additional information about the record. In this case, we're using the `http.route` attribute to filter the records by route.

The **When it fires** section controls the evaluation in one sentence: a **Check every** cadence, a **Look at rows from** lookback window, and a **Notify** condition (see [Notification modes](#notification-modes) below). Select **More options** to read what the chosen condition sends. Your plan sets the shortest **Check every** interval and the longest lookback window. See [Plan limits](#plan-limits).

The **Send notifications to** section is where you pick one or more notification channels. Without a channel the alert still evaluates and shows up on the Alerts page. It just won't notify anyone outside Logfire. The channel types you can add depend on your plan. See [Notification channels for each plan](#notification-channels-for-each-plan).

After filling in the form, click **Create alert**. And... Alert created! :tada:

## Notification modes

The **Notify** setting controls when you receive notifications. There are four modes. Each section below names the options to select:

### The query has any results

Select **on every check with rows**. This is the default mode. You'll receive a notification **every time** the alert runs and the query returns one or more rows. This is useful for simple threshold alerts where you always want to be notified.

**Example use case:** Alert me every 10 minutes if there are any 5xx errors.

### The query starts or stops having results

Select **when rows first match**, then **and when it recovers**. You'll receive a notification when the query **transitions** between having results and not. If your query is written so that rows indicate a problem (e.g., selecting error spans), this means you'll be notified both when the issue starts and when it resolves.

**Example use case:** Alert me when my API starts experiencing high latency (over 1 second), and again when it recovers.

### The query starts having results

Select **when rows first match**, then **but not when it recovers**. Same as above, but you'll **only** be notified on the transition from no rows to rows, not the other direction. If rows indicate a problem, this means you'll hear about the onset but not the resolution.

**Example use case:** Alert me when my service starts throwing exceptions, but don't notify me when it stops. I'll check resolution on my own schedule.

### The query's results change

Select **on any change to the rows**. You'll receive a notification whenever the **actual data** returned by the query changes between consecutive runs. This is more granular than the previous mode. It detects changes in the result set itself, not just whether there are results.

**Example use case:** Detect when a service goes down by querying for health check spans and [using a `CASE` expression](../../how-to-guides/detect-service-is-down.md) to return `'up'` or `'down'`. You'll be notified when the status changes in either direction.

## Mention people in Slack

To notify a specific person when an alert posts to Slack, put their Slack mention code in the alert's **Description**:

```text
Checkout errors are above the threshold. <@U012ABCDEF> please take a look.
```

Replace `U012ABCDEF` with the person's member ID. To find it, open their profile in Slack, click the **More** button, then choose **Copy member ID**. Typing `@name` does not work: Slack needs the ID. The person must already be a member of the channel, or Slack does not notify them.

Slack also has codes for groups of people:

| Code | Who it mentions |
| --- | --- |
| `<!subteam^S012ABCDEF>` | A user group. The ID is in the URL that Slack shows when you view the group's profile. |
| `<!here>` | The active members of the channel. |
| `<!channel>` | All members of the channel. |

See [Slack's formatting reference](https://docs.slack.dev/messaging/formatting-message-text/) for details of each code.

Before you add a mention, note where the description appears:

- **Every Slack message that includes the description mentions the person again.** This includes the message that says the query has no more matches, and the message that says the query failed.
- **Burn-rate alerts are different.** The alerts that a [Service Level Objective](service-levels.md) generates do not show a description in Slack App messages, so a code there mentions no one.
- **The codes work only in Slack**, through the [Slack App](../../how-to-guides/slack-app.md) or a [Slack incoming webhook](../../how-to-guides/setup-slack-alerts.md). Other channels, such as PagerDuty and Opsgenie, show the code as plain text if they include the description.

## The Alerts overview

After creating an alert, you'll land on the Alerts overview page. The top of the page shows:

- **State tiles**: Alerting, Flapping, OK, Snoozed, No data, Disabled. Click a tile to filter the table to just those alerts. Hover any tile for a definition (e.g. Flapping: *Switching between alerting and clear too often. The threshold may be too sensitive.*).
- **Alert activity**: a stacked bar chart of how many alerts were firing during each one-hour bucket. The y-axis is floored at 0–10 so a quiet day with a single firing doesn't look like an incident.

The list below has one row per alert with:

- **State**: a colored dot + label (`• Alerting`, `• OK`, `• Snoozed`, `• Flapping`, `• No data`, `• Disabled`).
- **Activity**: a per-row sparkline of recent firings. Hover any bar to see whether the bucket was clear, snoozed, before the alert existed, or the alert was disabled during it.
- **Channels**, **Last run**, **Next run**: when the alert last ran and when it's scheduled next. For a disabled alert this reads *disabled*; for a snoozed one it shows when notifications resume (e.g. *after 23 minutes*).

Group the list by state, channel, or snooze status with the **Group by** dropdown, or filter by name with the search input.

## Snoozing

Use the **Snooze** action on a row to mute notifications until a deadline you pick (30m, 1h, 4h, 1d, 3d, 1w, or a custom timestamp). Evaluation keeps running on the normal cadence (the timeline and Runs history record what fired during the mute), but the worker drops the notification. Snoozed alerts appear in the list with a `• Snoozed` pill and a *Next run after X* timestamp, and notifications resume automatically when the snooze expires.

You can also select multiple rows with the checkboxes and snooze them together. A floating action bar appears at the bottom of the screen with **Snooze selected** and **Clear**.

## Edit an alert

Click an alert's name to open the detail page. The header shows the current state next to the alert name (e.g. *Alerting • 1 match* or *Snoozed • until Jun 27, 14:30*) and surfaces the right action (**End snooze** when snoozed, **Snooze** otherwise).

Below the status callout, a **Setup** card shows the firing condition, schedule, notification channels, environment filter, and the SQL query (collapsed by default). A **Runs history** list at the bottom shows every run in the selected time window. Expand a row to see the matched rows.

Use the **Edit alert** button in the header to change the query, channels, or evaluation timing. Toggle the **Active** switch in the edit form to disable the alert without deleting it.

## Plan limits

Your organization's plan sets how many alerts you can have, how often an alert can run, and which notification channels you can add. These limits apply to Logfire Cloud. To compare plans, see [pricing](https://pydantic.dev/pricing).

### Alerts and schedules for each plan

| Limit | Personal | Team | Growth | Enterprise |
| --- | --- | --- | --- | --- |
| Alerts in the organization | 10 | 50 | 250 | 1,000 |
| Shortest **Check every** interval | 10 minutes | 5 minutes | 5 minutes | 1 minute |
| Longest **Look at rows from** window | 4 times the interval | 4 times the interval | 4 times the interval | 4 times the interval (warning only) |

The alert count is for the whole organization, across all of its projects. These alerts count toward it:

- Each alert that you create from a custom query or a template.
- Each [Issues](issues.md) alert other than the default issue notifications of a project.

These alerts do not count:

- The burn-rate alerts that a [Service Level Objective](service-levels.md) generates.
- The alerts that an [integration](integrations.md) installs.
- The default issue notifications of a project.

The window rule ties how far an alert looks back to how often it runs. For example, an alert that checks every 10 minutes can look at rows from the last 40 minutes at most. The longest interval is 1 day, so the longest window is 4 days. On the Enterprise plan, Logfire shows a warning for a longer window and still saves the alert.

Logfire checks these limits only when you create or change an alert:

- At the alert limit, you cannot create another alert. Delete an alert or upgrade your plan to create more.
- Logfire refuses a schedule outside your plan, and the error message names the interval or window that your plan allows. The one exception is the window rule on the Enterprise plan, where Logfire shows a warning and saves the alert.
- An existing alert keeps running on its current schedule, even if the schedule is outside your plan. For example, this can happen after a downgrade. You can still edit the alert, but you cannot move its schedule further outside the plan.

If you need higher limits than your plan gives, [contact us](../../help.md).

### Notification channels for each plan

| Channel type | Personal | Team | Growth | Enterprise |
| --- | --- | --- | --- | --- |
| Email (organization members) | ✓ | ✓ | ✓ | ✓ |
| [Slack App](../../how-to-guides/slack-app.md) | - | ✓ | ✓ | ✓ |
| Webhook, including a [Slack incoming webhook](../../how-to-guides/setup-slack-alerts.md) | - | ✓ | ✓ | ✓ |
| Opsgenie | - | ✓ | ✓ | ✓ |
| [PagerDuty](../../how-to-guides/pagerduty.md) | - | ✓ | ✓ | ✓ |
| Push (organization members) | - | ✓ | ✓ | ✓ |
| Email (custom addresses) | - | - | ✓ | ✓ |

On the Personal plan, alerts and issue notifications can email the members of your organization. The other channel types appear locked in the channel form, with a link to the plans. You cannot:

- Create a channel of a locked type.
- Change an existing channel to a locked type.
- Add a channel of a locked type to an alert or to issue notifications.

Channels and alerts that already exist are not affected. A channel of a locked type keeps delivering, an alert keeps the channels it already has, and you can still edit the channel as long as its type stays the same.

The same rules apply when you create channels and alerts with the [public API](../../reference/advanced/use-api-keys.md) or the [MCP server](../../how-to-guides/mcp-server.md).

Self-hosted deployments can use every channel type.

[Slack format]: https://api.slack.com/reference/surfaces/formatting
