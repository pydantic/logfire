---
title: "Score production traffic with hosted scorers"
description: "Have Logfire judge your recorded agent runs and spans on a schedule, with an AI judge or a SQL expression, and write a score for each one."
---

# Score production traffic with hosted scorers

Find out how good your agent's answers are in production without adding evaluator code to your application. A **hosted scorer** is a check that Logfire runs for you: on a schedule, it finds new records that match a filter you choose, judges each one, and writes the result back into your project next to the record it judged.

A scorer (the thing that judges an output and produces an evaluator result) can judge in two ways:

- **AI judge**: an **LLM-as-a-judge** (a language model that scores another model's output) reads the recorded run and applies judging instructions that you write, such as "Pass when the response answers the user's actual question." The model runs through your organization's [AI Gateway](../reference/advanced/gateway/index.md).
- **SQL check**: a SQL expression over the fields the record already contains, such as `NOT is_exception` or `duration < 10`. No model is called.

Each result is a pass/fail verdict, a number on a scale you set, or one of the category labels you define. This is **online evaluation** (scoring real production traffic as it happens, like monitoring), so results arrive continuously rather than in one experiment run.

!!! note "Early Access"
    Hosted scorers are in Early Access. To turn them on, open [**Settings → Early access**](https://logfire.pydantic.dev/settings/early-access) and enable **Hosted scorers** in the **AI Agent Optimization** section. Early-access choices apply to your account in this browser, so each teammate who wants to see the pages turns it on for themselves. Hosted scorers may change while in Early Access.

    Turning the option off only hides the pages. Scorers that already exist keep running, and AI judges keep using your AI Gateway. To stop scoring, pause or delete the scorer.

## When to use hosted scorers

Use a hosted scorer when you want a quality signal on traffic that already reaches Logfire and you don't want to change or redeploy your application to get it. Because it runs on recorded telemetry, it works for any service that sends data to Logfire, whatever language or framework produced it.

Use a different tool when:

- You want to test a change **before** you ship it against a fixed set of cases. Run an [offline evaluation](datasets-and-experiments.md) instead.
- You want an evaluator to run **inside your process**, for example with access to objects that never reach telemetry. Use [Pydantic AI online evaluation](https://pydantic.dev/docs/ai/evals/online-evaluation/), whose results also appear in [Live Evals](live-evals.md).

## Before you start

- **Permissions.** Anyone who can read the project can see scorers and their results. Creating, editing, testing, enabling, and deleting a scorer requires the **Change project info** project permission.
- **For an AI judge**, you also need:
    - the AI Gateway enabled for your organization, with a route (a provider connection that requests go through) that [your plan can use for scorers](#choose-the-judge-model). See [AI Gateway](../reference/advanced/gateway/index.md).
    - **Enable AI features** turned on in your organization settings. Automatic AI scoring also needs **Proactive AI enabled**.
    - to be a project or organization admin with permission to use the AI Gateway. Only an admin can save, enable, or test an AI judge, because its model calls are paid from a project key rather than from a member's own budget (see [What it costs](#what-it-costs)).

A SQL check needs none of the AI requirements.

## Create a scorer

1. Open <OpenInLogfire path="scorers" variant="inline" label="Hosted scorers" /> under **AI Runtime** in the project sidebar, and select **Add scorer**. To score one agent, you can instead open the agent from the **Agents** page, select its **Scorers** tab, and select **Add scorer** there. The agent is then filled in for you.
2. Choose a starting point. Under **Start from scratch**, choose **AI judge** or **SQL check**. Under **Library**, choose a ready-made check, such as **Answers the request**, **Grounded in evidence**, or **Completed without an error**. A check from the library fills in the form, and you can edit everything before saving.
3. Enter a **Scorer name**. Logfire derives a **Result key** from it, which identifies the scores in the telemetry. Select the edit icon beside the key to change it.
4. Under **What to score**, set **Find records by** to **Agent** and pick the agent, or to **SQL filter** and enter a `WHERE` condition on the `records` table, such as `service_name = 'support-api'`. A SQL filter can match any span or log, not only AI runs. When you start from an agent's **Scorers** tab, the agent is already set. To score only some deployment environments, choose them under **Environments**. Empty means every environment.
5. Describe the judgment.
    - For an AI judge, fill in **What the judge looks for**. Say what a good run looks like, what fails, and when the judge should return not applicable.
    - For a SQL check, fill in **What the check computes** with a SQL expression. For **Pass / fail** it returns true or false, for **Rating** a number within the range you set, and for **Category** one of your labels.
6. Pick the **Score type**: **Pass / fail**, **Rating** (with **Minimum**, **Maximum**, and an optional **Passing threshold**), or **Category** (2 to 20 labels, which can also [count as a pass, a warning, or a fail](#grade-category-labels)).
7. Choose how much the scorer reads, and for an AI judge, its model (see [Choose the judge model](#choose-the-judge-model)).
8. Check the **Schedule** summary. Select **Edit** to change how long it waits for a conversation to end and how much it judges (see [Control what gets scored](#control-what-gets-scored)).
9. Select **Create and start** to save the scorer and start scoring, or **Create paused** to save it without scoring. The first check for new records runs 1 to 6 minutes later (see [When scoring runs](#when-scoring-runs)).

!!! warning "An enabled AI judge spends money continuously"
    While automatic scoring is on, an AI judge sends recorded content from each scored record to the model behind your chosen gateway route, and every judgment is a paid model request. It continues until you pause or delete the scorer. Test the scorer and check its estimate before you save it with scoring on.

## Test a scorer before you save it

The editor lets you try the current form on real records without saving anything. A test writes no scorer and no score.

1. In **Test on a recorded span** (or **Test on a recorded run**, for an agent), choose **Last hour** or **Last 24 hours**, then select **Find matching spans** (or **Find matching runs**). The table lists up to 20 recent matches. Open a record's name to see it in the Live view in a new tab.
2. Select a record. For an AI judge, the **Judge input** tab shows what the model would read. Reading it does not call the model, so it costs nothing.
3. Select **Run test**. The **Test result** shows the verdict and the judge's explanation. For a SQL check you can select up to 20 records and test them together.
4. Under **Volume and cost**, select **Estimate**. It counts the matches from the last 24 hours and shows the judgments a day that the schedule would make and an **Estimated cost**. The estimate does not include your plan's [limit on judge requests](#limits), so on a busy target the scorer can make fewer judgments than it shows. The info icon beside **Estimated cost** shows the breakdown.

Change the instructions or expression and test again until the verdicts match your own judgment of those records. Changing the judging settings clears the previous result but keeps your selected records.

Testing an AI judge calls the model through your gateway route, and is billed like any other gateway request. An AI judge tests one record at a time.

## Grade category labels

A **Category** scorer can only sort results into labels, or it can also grade them. For each label, choose what it counts as:

- **Pass**: a good result.
- **Warning**: a result to look at. A warning is not a pass and not a fail.
- **Fail**: a bad result.

As soon as one label counts as **Pass** or **Warning**, the scorer grades its results, and every label that you did not change counts as **Fail**. Until then, the labels read **Not graded**, and the results show only the label.

The pass rate of a graded scorer is the number of passes divided by all passes, warnings, and fails. A warning therefore lowers the pass rate, but it is counted separately from the fails.

## Choose the judge model

For an AI judge, the **Judge model** section shows a gateway route and a model, chosen the same way as in the [Prompt Playground](../guides/web-ui/prompt-playground.md). When your organization has the built-in Anthropic route, the editor preselects it with a Claude Haiku model.

Which routes you can choose depends on your plan:

- **Personal, Team, and Growth**: only the built-in routes, where Logfire supplies the provider credentials. Hosted scorers can't use a route that has your own provider credentials.
- **Enterprise**: the built-in routes and your organization's own routes.

You don't create or choose an API key. When an admin saves an AI judge, Logfire creates or reuses one managed gateway key for the project, and every AI judge in the project uses it. You can't view, edit, or revoke that key, but its spend appears as **Hosted scorers** in your gateway usage and cost views, and the gateway's [spending limits](../reference/advanced/gateway/spending-policies.md) apply to it.

**Judgments per run** can be 1, 3, or 5. More than one judgment of the same record shows how often the judge agrees with itself, at that many times the cost.

### Where the judge's input goes

The judge's input contains recorded content from your telemetry, such as the user's request, the agent's response, and tool results. Logfire sends it to the provider behind the route you choose, so that provider's data handling terms apply. On an Enterprise plan, if you need specific terms, for example zero data retention, configure a route to a provider that offers them and choose that route. On the other plans, use a SQL check if recorded content must not go to the built-in providers.

### What the judge reads

**What the judge reads** decides how much the judge sees: only the scored record (**Agent run span** when the scorer finds records by **Agent**, **Matching span** when it uses a **SQL filter**) or the **Whole trace** (also the related spans in the same trace, such as tool calls; a trace is the full record of one request, made up of the spans for each step). Clear **Include recorded inputs** to judge only the AI response of the scored record.

The judge's input has a size budget, about 16,000 tokens (a token is the unit models read and bill by, a few characters of text). When the input is larger, Logfire shortens it to fit. It shortens the agent's instructions and long tool calls and results, and reduces the surrounding trace to a one-line outline per record. It keeps the final answer, the user's request, and error information, and shortens those only as a last resort. The **Judge input** tab of a test marks a shortened input with a **Condensed** badge, shows the estimated size of the full input, and puts a marker at each cut. On long agent runs, **Whole trace** can leave the judge with little more than that outline. If the judge needs a detail that was cut, choose **Agent run span** or **Matching span**.

## Control what gets scored

The **Schedule** section shows in one sentence what the scorer does, for example "Logfire scores every conversation after it has been idle for 15 minutes, up to 600 scores per hour." Select **Edit** to change it:

| Setting | What it does | Default |
| --- | --- | --- |
| **Score after idle for** | How long a conversation must go without a new agent run before it is scored: 5 minutes, 15 minutes, 1 hour, or 1 day. Shown only when the scorer finds records by **Agent** and the judge reads the **Whole trace**. | 15 minutes |
| **Sample rate** | The percentage of matches to score. Lower it to reduce cost on a busy target. | 100% |
| **Max scores per hour** | The most scores the scorer makes in an hour, from 1 to 6,000. Repeat scores count toward this limit. | 600 |

Logfire spreads the hourly limit over the hour. With the default of 600, a scorer makes at most 50 scores in each five-minute check, which is 14,400 a day. Check the **Estimate** in the editor before you raise the limit on an AI judge, because every judgment is a paid model request.

### What gets one score

What the scorer finds and what the judge reads decide what gets a score, and when:

| Find records by | What the judge reads | What gets a score | When |
| --- | --- | --- | --- |
| **Agent** | **Whole trace** | Each conversation, on its latest matching run | After the conversation has been idle for the time you chose |
| **Agent** | **Agent run span** | Each run | Shortly after the run finishes |
| **SQL filter** | **Whole trace** | Each trace, on its latest matching record | After about a minute with no new spans in the trace |
| **SQL filter** | **Matching span** | Each matching span or log | Shortly after it finishes |

Logfire groups agent runs into a conversation by the conversation ID in their telemetry. A run without a conversation ID is scored once for its trace, after about a minute with no new spans. For a conversation, the judge reads the trace of the latest matching run. It sees earlier turns only if that run recorded them, for example as message history.

### Conversations that continue after a score

When an **Agent** scorer's judge reads the **Whole trace**, a conversation is never scored before its wait ends, so a conversation that never goes idle for that long gets no score. A trace that is not part of a conversation is different: if it stays active, it is scored about once an hour.

If a conversation continues after it was scored, or more spans arrive in a scored trace, Logfire scores it again after the next quiet period. The new score replaces the old one in the results and pass rates. For an AI judge, each repeat score is another paid model request. A longer **Score after idle for** means fewer repeat scores in slow conversations.

Logfire can only see telemetry that it has received. If your application exports a run late, the conversation can look idle and be scored, and then be scored again when the run arrives.

### When scoring runs

Each scorer checks for new records every five minutes. Scorers do not all check in the same minute. Logfire also waits one minute so that recently received records are available to query. So the first check runs 1 to 6 minutes after you create or enable a scorer, and a conversation is scored up to several minutes after its wait ends.

A scorer judges only records that arrive after you create or enable it. Records from before that moment are never scored. Changing the target, the environments, or the sample rate starts again in the same way.

Some records never get a score:

- Conversations that are still waiting when you pause the scorer, or when you save a change to its target, environments, sample rate, or judging settings.
- Records that a scorer reaches after the [daily budget](#set-a-daily-budget-for-ai-judges) or a gateway spending limit is used up.
- Agent runs and spans that take longer than about an hour, or that reach Logfire more than about an hour after they started.
- Records that an AI judge with the **Rating** or **Category** score type can't judge, for example because the content it needs is missing or [scrubbed](../how-to-guides/scrubbing.md). A **Pass / fail** judge records these as `not_applicable` instead.

### Limits

Three limits apply to hosted scorers:

- **Scorers in a project.** A project can have at most 100 hosted scorers, on every plan. Paused scorers count.
- **Enabled scorers in an organization.** Your plan sets how many scorers can have automatic scoring on at the same time, counted across all the projects of the organization. Paused scorers do not count.
- **Judge requests per minute in an organization.** Your plan sets how many judgments your scorers can start in one minute, counted across all the projects of the organization. SQL checks count too. A scorer with three **Judgments per run** uses three for each record. Logfire divides the limit equally between your enabled scorers, and each scorer can use its share once in every five-minute check. For example, the only enabled scorer of an organization on the Personal plan can make at most 10 judge requests in each check, or 120 an hour, even when its **Max scores per hour** is higher.

| Plan | Enabled scorers per organization | Judge requests per minute per organization |
| --- | --- | --- |
| Personal | 5 | 10 |
| Team | 15 | 30 |
| Growth | 50 | 100 |
| Enterprise | 250 | 300 |

When you create a scorer with scoring on, or enable a paused one, and that would take the organization over its limit, Logfire refuses the change with this message (the number is your organization's limit):

```text
You've hit your service limit. Contact support. This organization can have at most 15 enabled hosted scorers.
```

To continue, pause or delete a scorer you no longer need, or save the new scorer paused. If you need a higher limit, contact [support](../help.md). Support can raise the limit for your organization.

## Turn scoring on and off

A scorer's page has two tabs: **Results** and **Configuration**. On **Configuration**, the **Automatic scoring** panel shows **Enabled** or **Paused**. Select **Enable scoring** to start it. The confirmation shows the schedule, the share of records, and, for an AI judge, that recorded context will be sent to the model. Select **Pause scoring** to stop it. A judgment that is already in progress can still finish.

### When Logfire pauses scoring

Logfire staff can pause hosted scoring for one organization or for a whole region, for example during an incident. The scorer pages then show a **Hosted scoring is paused by Logfire** notice, and a scorer that is switched on shows **Paused by Logfire**. While the pause lasts:

- Scorers do not judge new records, and tests that use an AI judge are turned off.
- Your scorers and the scores they already wrote are kept. You can still edit a scorer and test a SQL check.
- A scorer that you create is saved with scoring off.
- You can't enable a scorer. A request to enable one is refused with a message that Logfire has paused hosted scoring. This also applies when a [coding agent manages your scorers](#manage-scorers-from-a-coding-agent).

A pause is not caused by your settings, and you can't lift it yourself. If it lasts longer than you expect, contact [support](../help.md).

When the pause ends, scorers that are switched on start again automatically. They catch up on about the last hour of records, so records from a longer pause stay unscored. A scorer that you created during the pause does not start by itself: select **Enable scoring**.

### Edit and delete

On the **Configuration** tab, select **Edit** beside the group of settings that you want to change. When you change how results are judged (the instructions or expression, score type, labels, context, model, judgments per run, or result key), the button reads **Save as new version**, and Logfire starts a new version. New scores are recorded under the new version, and earlier scores stay under the version that made them. Logfire does not judge old records again. Renaming a scorer, or changing its target or schedule, doesn't start a new version.

To see the settings of an older version, choose it in the **Judging version** picker on the **Configuration** tab.

**Delete scorer** removes the scorer. Scores it already wrote stay in your project as telemetry.

## Find your scores

Results appear in several places:

- **The scorer's Results tab** shows the pass rate, average, or label counts, a chart over time, and a table of results (see [Explore a scorer's results](#explore-a-scorers-results)).
- **The Hosted scorers list** shows each scorer's target, whether automatic scoring is on, and a summary of its results from every version.
- **[Live Evals](live-evals.md)** lists hosted results next to the online evaluations your own code reports. The target is the scorer's agent, or the scorer's name when it uses a SQL filter. Live Evals counts every result, including repeat scores of the same conversation, and it averages the values of a graded category scorer. Its numbers can therefore differ from the scorer's page.
- **The Live view and trace view** show each result as a log under the record it judged. Its row shows the verdict, and the target icon opens the scorer that produced it.

### Explore a scorer's results

The **Results** tab opens on the current version. To see earlier scores, choose another version or **All versions**.

- **Filter** the results by result (passed, warning, or failed), category, or environment. You can also select a verdict or a label in the table, or a bar in the chart.
- **Group by** result, category, or environment to compare them.
- Select an explanation, or **Show conversation**, to read the full explanation beside the conversation that was judged.
- Select **Open scored record in Live view** to open the record that was judged. **Open in Live view** above the table shows the results themselves as raw records.

### Query scores with SQL

Each result is an OpenTelemetry [`gen_ai.evaluation.result`](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-events.md#event-gen_aievaluationresult) log event, stored like any other record, so you can query, chart, and alert on it. The useful attributes are:

| Attribute | Contains |
| --- | --- |
| `gen_ai.evaluation.name` | The scorer's **Result key** |
| `gen_ai.evaluation.score.label` | `pass`, `fail`, `not_applicable`, or a category label |
| `gen_ai.evaluation.score.value` | The number: `1` or `0` for pass/fail, the score for numeric scorers, and `1` (pass), `0.5` (warning), or `0` (fail) for a graded category. Missing for `not_applicable` and for categories that are not graded. |
| `gen_ai.evaluation.explanation` | The judge's explanation |
| `gen_ai.evaluation.evaluator.version` | The scorer's version |
| `gen_ai.evaluation.id` | A unique ID for the result |
| `logfire.scorer.id` and `logfire.scorer.name` | The scorer that wrote the result |
| `logfire.scorer.score_type` | `pass_fail`, `numeric`, or `categorical` |
| `logfire.scorer.target_id` | What was scored. Repeat scores of the same conversation or trace have the same value. |
| `logfire.scorer.observed_at` | The time of the latest activity that the score covers |

The result's `trace_id` and `parent_span_id` point to the record it judged.

A conversation or trace that is [scored again](#conversations-that-continue-after-a-score) has more than one result. The older results stay in your telemetry. The queries below keep only the latest result for each target, as the scorer's page does. This means that a pass rate for an earlier time can change when a conversation is scored again, because the new score replaces the old one. To add up what scoring cost, count every result instead.

This query, run in [Explore](../guides/web-ui/explore.md), lists recent failures with their explanations:

```sql
WITH results AS (
  SELECT
    start_timestamp,
    attributes->>'logfire.scorer.name' AS scorer,
    attributes->>'gen_ai.evaluation.score.label' AS label,
    attributes->>'gen_ai.evaluation.explanation' AS explanation,
    trace_id,
    parent_span_id AS scored_span_id,
    row_number() OVER (
      PARTITION BY
        attributes->>'logfire.scorer.id',
        coalesce(attributes->>'logfire.scorer.target_id', attributes->>'gen_ai.evaluation.id')
      ORDER BY attributes->>'logfire.scorer.observed_at' DESC, created_at DESC
    ) AS position
  FROM records
  WHERE span_name = 'gen_ai.evaluation.result'
    AND kind = 'log'
    AND attributes->>'logfire.scorer.id' IS NOT NULL
)
SELECT start_timestamp, scorer, explanation, trace_id, scored_span_id
FROM results
WHERE position = 1
  AND label = 'fail'
ORDER BY start_timestamp DESC
LIMIT 50
```

This [dashboard](../guides/web-ui/dashboards.md) time series charts each pass/fail scorer's pass rate. Not-applicable results have no value, so `AVG` leaves them out:

```sql
WITH results AS (
  SELECT
    start_timestamp,
    attributes->>'logfire.scorer.name' AS scorer,
    json_get_float(attributes, 'gen_ai.evaluation.score.value') AS score,
    row_number() OVER (
      PARTITION BY
        attributes->>'logfire.scorer.id',
        coalesce(attributes->>'logfire.scorer.target_id', attributes->>'gen_ai.evaluation.id')
      ORDER BY attributes->>'logfire.scorer.observed_at' DESC, created_at DESC
    ) AS position
  FROM records
  WHERE span_name = 'gen_ai.evaluation.result'
    AND kind = 'log'
    AND attributes->>'logfire.scorer.score_type' = 'pass_fail'
)
SELECT
  time_bucket($resolution, start_timestamp) AS x,
  scorer,
  AVG(score) AS pass_rate
FROM results
WHERE position = 1
GROUP BY x, scorer
ORDER BY x
```

To be notified when quality drops, create an [alert](../guides/web-ui/alerts.md) whose query returns a row only when there is a problem. This query returns each pass/fail scorer whose pass rate is below 80% in the alert's **Look at rows from** window. Set that window to a period with enough results, such as the last hour, and change the threshold to suit the scorer:

```sql
WITH results AS (
  SELECT
    attributes->>'logfire.scorer.name' AS scorer,
    json_get_float(attributes, 'gen_ai.evaluation.score.value') AS score,
    row_number() OVER (
      PARTITION BY
        attributes->>'logfire.scorer.id',
        coalesce(attributes->>'logfire.scorer.target_id', attributes->>'gen_ai.evaluation.id')
      ORDER BY attributes->>'logfire.scorer.observed_at' DESC, created_at DESC
    ) AS position
  FROM records
  WHERE span_name = 'gen_ai.evaluation.result'
    AND kind = 'log'
    AND attributes->>'logfire.scorer.score_type' = 'pass_fail'
)
SELECT
  scorer,
  AVG(score) AS pass_rate,
  COUNT(*) AS results
FROM results
WHERE position = 1
GROUP BY scorer
HAVING AVG(score) < 0.8
```

For a graded category scorer, filter on `attributes->>'logfire.scorer.score_type' = 'categorical'` and count the values instead of averaging them, because a warning is stored as `0.5`. For example, `COUNT(*) FILTER (WHERE score = 0)` counts the fails.

In rare cases, a retried delivery writes the same result twice. Both copies share the same `gen_ai.evaluation.id`, so count distinct IDs when you need an exact count of every score. The queries above already leave out the extra copy.

## What it costs

During Early Access, you pay only for the model calls of AI judges. Every judgment, including each repeat score, is a normal request through your organization's AI Gateway on the route you chose. It is billed and limited the same way as your other gateway spend, and it appears under **Hosted scorers** in your gateway usage. A SQL check makes no model calls.

Logfire does not charge a fee for the scores themselves during Early Access. The **Estimate** in the editor can show a **Hosted-score fee** as part of the estimated cost. You are not billed for it. Pricing may change.

### Set a daily budget for AI judges

Each project has a daily budget for the AI judge spend of its hosted scorers. On Logfire Cloud it starts at $50 a day. When the day's spend goes over the budget, the gateway refuses further judge requests until 00:00 UTC, and the **Configuration** tab of the affected scorers shows **Scoring needs attention**. Records that the scorer reaches before the reset are not scored later. Requests that are already in progress still finish, so the spend can end slightly above the budget.

To change it, a project or organization admin who can use the AI Gateway opens the **Hosted scorers** page and selects **Daily budget**. The dialog shows today's spend. Enter a new amount under **Budget in US dollars a day**, or clear **Limit daily spend** to remove the budget. A change applies to the next judge request.

The budget covers AI inference only, and it is separate from your organization and project [spending limits](../reference/advanced/gateway/spending-policies.md), which also apply. When one scorer's maximum daily cost is above the budget, the **Estimate** shows a warning before you save.

## Manage scorers from a coding agent

The [Logfire MCP server](../how-to-guides/mcp-server.md) (MCP is the Model Context Protocol, a standard way for AI tools to call external services) includes tools to manage hosted scorers, so a coding agent such as Claude Code can set up scorers for you:

| Tool | What it does |
| --- | --- |
| `scorer_list` | List the project's scorers. |
| `scorer_get` | Get one scorer's configuration. |
| `scorer_apply` | Create or update several scorers in one call. |
| `scorer_update` | Change existing scorers, including renaming a result or changing a target. |
| `scorer_delete` | Delete scorers. |

The schedule settings have the same defaults and limits as in the UI: `sample_rate`, `max_per_hour`, and `conversation_idle_seconds` (300, 900, 3600, or 86400). The [limits](#limits) on scorers also apply, and a refused call returns the same message.

`scorer_apply` is declarative. It identifies a scorer by its target and result name, creates the scorer if it doesn't exist, and otherwise replaces its whole configuration, so a field you leave out returns to its default. One declaration can list several agents to create one scorer for each. A call writes at most 50 scorers, and it is atomic: if one item is invalid, nothing is saved, and the error names the item. Pass `validate_only` to check a call without saving it.

The reading tools need an API key with `project:read`, and the writing tools need `project:write`. To create an AI judge, enable one, or change how one judges, you must be a project or organization admin, and the connection also needs the `project:gateway_proxy` permission:

- **API key**: use a key that has the `project:gateway_proxy` scope.
- **Browser sign-in**: on the consent page, choose one project and select the AI Gateway permission, which is off by default. If your agent is already connected, authorize it again to add the permission.

An AI judge that your agent saves keeps running after you disconnect the agent. It spends from the project's [daily budget](#set-a-daily-budget-for-ai-judges), not from a limit on the agent's own key.

## Verify it worked

After you save a scorer with scoring on, send it some matching traffic, because it scores only records that arrive after you save. Its first check runs 1 to 6 minutes later (see [When scoring runs](#when-scoring-runs)). If it scores whole conversations, also allow for the time in **Score after idle for**. Then:

1. Open the scorer. The **Results** tab shows a count of results and a pass rate, average, or label counts.
2. Select **Open scored record in Live view** on one result. The Live view opens the judged record, with the result as a child log that shows the verdict.

If nothing appears, check that **Automatic scoring** shows **Enabled** and not **Paused by Logfire**, that the filter matches recent records (use **Find matching spans** in the editor), and that the selected time range and environment include them.

## Troubleshooting

When automatic scoring fails, the scorer's **Configuration** tab shows **Scoring needs attention**. When a run only reached its record limit, the heading is **Some records were not scored**. The messages are:

| Message | What to do |
| --- | --- |
| Your AI Gateway is disabled. Ask an organization admin to enable it. | An organization admin must [enable the AI Gateway](../reference/advanced/gateway/index.md#enable-the-gateway). |
| Spending limit reached: the hosted scorer daily budget, or a project or organization AI Gateway limit. ... | The hosted scorer daily budget resets at 00:00 UTC. A project or organization limit resets at the end of its own period (daily, weekly, or monthly), and a total limit does not reset. Wait for the reset, or raise the [daily budget](#set-a-daily-budget-for-ai-judges) on the **Hosted scorers** page or the [spending limit](../reference/advanced/gateway/spending-policies.md) in the AI Gateway settings. |
| Gateway spending limit reached. Check your organization, project and provider spending settings. ... | A spending policy blocked the request, or the gateway has no credit left. Raise the [spending limit](../reference/advanced/gateway/spending-policies.md) or add credit. Scoring resumes after that. |
| This scorer is not connected to your AI Gateway yet. A project admin needs to save it to connect it. | A project or organization admin opens the scorer's **Configuration** tab, selects **Edit**, and saves the scorer. This creates the project's managed gateway key. |
| Your AI Gateway rejected the hosted scorer credentials. Check the provider credentials, then ask a project admin to save the scorer. | Fix the provider credentials on the gateway route, then have an admin save the scorer again. |
| Model blocked by your gateway. Check the route, allowed models and provider credentials. | Allow the model on the route, or choose another model and save. |
| The selected gateway model is unavailable. Choose a route and model in the scorer settings, then save the scorer. | The route was removed or the model is unavailable. Choose another and save. |
| The latest run reached its limit of ... records, so some matching records have no score. ... | Narrow the filter, lower **Sample rate**, or raise **Max scores per hour**. |
| Scoring took too long to finish. ... | Narrow the filter or lower **Max scores per hour**. |
| You've hit your service limit. ... This organization can make at most ... hosted scorer judge requests a minute, ... | Your scorers reached your plan's [limit on judge requests](#limits). Pause scorers you don't need, lower **Sample rate** or **Judgments per run**, or contact [support](../help.md). |
| The SQL expression returned an invalid score. ... | Make the expression return the type the score type expects, and test it on a record. |

If Logfire refuses to create or enable a scorer with **You've hit your service limit**, your organization already has as many enabled scorers as its plan allows (see [Limits](#limits)).

If you can't enable an AI judge, the scorer page says why. **AI features are disabled for this organization** and **Proactive AI is disabled for this organization** both mean an organization admin must turn on the matching option in the organization settings.

## Next steps

- [Monitor all your online evaluation results in Live Evals](live-evals.md).
- [Build a dataset from runs that failed](datasets-and-experiments.md), so you can test a fix before you ship it.
- [Learn how evaluations fit together](overview.md).
