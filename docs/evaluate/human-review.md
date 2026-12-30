---
title: "Review AI outputs by hand"
description: "Add human judgment to agent runs in Pydantic Logfire by reviewing runs directly or working through an annotation queue."
---

# Review AI outputs by hand

Review an agent run to record a trusted human verdict about whether the result was helpful, safe, or appropriate.

A **run annotation** is a deliberate verdict from someone you trust to judge quality, attached to one end-to-end agent invocation. It can record a pass, neutral, or fail verdict, plus a comment and tags that explain the decision. You can edit a saved annotation. Reviewers often apply a rubric: shared criteria for judging quality. Run annotations are human-review evidence and do not roll into experiment or Live Evaluation aggregates.

For end-user feedback, such as thumbs-up/down or satisfaction ratings, [record a score as a live evaluation result](live-evals.md#record-end-user-feedback). See [Choose annotations or scores](annotate-agent-runs.md#choose-annotations-or-scores) for the distinction.

## When to use human review

- Investigate production interactions where automated signals are missing or ambiguous.
- Identify failures worth preserving as cases in a repeatable [dataset](datasets-and-experiments.md).
- Apply a shared review criterion across a sample of agent runs.

## Choose direct review or a queue

### Review one run

Use direct review when you are investigating one run or a small sample. Open the run, inspect its messages, model calls, tool calls, and output, then save your judgment. Follow [Annotate an agent run](annotate-agent-runs.md) for the complete workflow.

!!! note "Run annotations are in Beta"

    The workflow may change while it is in Beta. On Logfire Cloud, you need the Team plan or above to add or edit an annotation. On the Personal plan, you can still read and delete existing annotations.

### Work through an annotation queue

Use an **annotation queue** to give reviewers a shared list of agent runs or other spans to inspect. A span records one operation, with a start time and a duration.

!!! note "Annotation queues are Experimental"

    Annotation queues are off by default. To turn them on in your browser, open the **Early access** settings page, select the flask icon (**Show experimental features**), and turn on **Annotation queues**.

The number of queues your organization can have depends on your plan:

| Plan | Annotation queues | Save annotations |
| --- | --- | --- |
| Personal | 1 | No |
| Team | 1 | Yes |
| Growth | 5 | Yes |
| Enterprise and self-hosted | Unlimited | Yes |

On the Personal plan, you can use the queue to find and inspect spans. To save a verdict, you need the Team plan or above.

#### Create and assign a queue

1. In your project, open **AI Evaluations** > **Annotation queues** and select **New queue**.
2. Name the queue. Choose **An agent's runs** and pick an agent, or choose **A query** to select specific completed spans.
3. To assign the queue, pick one or more project members under **Assigned reviewers (optional)**. Each reviewer needs permission to annotate.
4. Select **Create queue**.

Reviewers can find their work under **Assigned to me**. Other project members with review access can still review the queue. Use **Edit queue** to change the name, description, or reviewers. To change the source or query, create a new queue.

#### Write a queue query

Enter the Structured Query Language (SQL) condition that would follow `WHERE` in a query on the `records` table. Logfire applies the condition to completed spans and logs. A matching log adds its immediate parent if that parent is a completed span in the same trace. Multiple matches for the same span add one review item.

Add `kind = 'span'` to match only span records. For example, this condition selects completed exception spans from the `checkout` service.

```sql
kind = 'span' AND is_exception AND service_name = 'checkout'
```

Logfire validates the condition when you save. When you open the queue, the matching records and their parent spans must be in the last seven days and the selected deployment environments. Matching spans can appear even if they started before you created the queue. The queue shows up to 100 spans, ordered by when they started, newest first.

See the [SQL reference](../reference/sql.md#records-columns) for the available fields.

#### Queue runs with failed live evaluations

Live evaluations emit `gen_ai.evaluation.result` log events. To queue spans with a score labeled `fail`, paste this condition into **Query**. Replace `support_agent` with the target name you see in **AI Evaluations** > **Live monitoring**.

```sql
kind = 'log'
AND span_name = 'gen_ai.evaluation.result'
AND attributes->>'gen_ai.evaluation.score.label' = 'fail'
AND attributes->>'gen_ai.evaluation.target' = 'support_agent'
```

If the event is attached to a child operation, the queue shows that operation. To filter to one evaluator, add a condition on `attributes->>'gen_ai.evaluation.name'`. Use the score label your evaluator emits.

#### Verify and troubleshoot

Open the queue and select a matching span, then inspect it in the **Trace** tab. On the Team plan or above, save an annotation. The queue's personal progress increases when you save your first annotation on that span. On the Personal plan, you cannot save an annotation, so your progress does not change.

If the queue is empty, check the project and deployment environment. Confirm that the completed span started in the last seven days. For an evaluation-based queue, open the event's trace from **Recent events** and check that the event is attached to the span you want to review.

## Make the judgment reusable

Agree on one sentence that defines the criterion before reviewing. For example: "The answer resolves the customer's question without inventing details."

For each run:

1. Choose **Pass**, **Neutral**, or **Fail** using that criterion.
2. Add a comment that identifies the evidence behind the verdict.
3. Add tags such as `hallucination`, `tone`, or `tool-error` when they will help reviewers find related cases.

Use the resulting annotations as calibration data for automated evaluators or as leads for new dataset cases. Adding a failing production interaction to a dataset lets future offline experiments check that behavior again.

## Consequences to know

- **Run annotations are stored in Logfire.** A saved verdict, comment, and tags are sent to your Logfire project and remain visible to your team.
- **Comments can contain user data.** Treat comments like other production data. Do not copy sensitive information into them.

## Next steps

- [Annotate an agent run](annotate-agent-runs.md): review one interaction and save a verdict.
- [Manage datasets](manage-datasets.md): preserve reviewed failures as repeatable test cases.
- [Run an evaluation](evals-in-code.md): measure a fixed dataset with automated evaluators.
- [Live Evaluations](live-evals.md): monitor automated evaluator results from production traffic.
