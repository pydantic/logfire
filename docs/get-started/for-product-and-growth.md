---
title: "For product and growth"
description: "A starting path for product and growth: turn features on and off without a redeploy, target changes to specific users, run experiments, and tie behavior back to real usage data."
---

# For product and growth

You want to change how the product behaves without waiting for an engineering release: flip a feature on for beta users, try a new prompt on 10% of traffic, or roll something back the moment it looks wrong. In Logfire, the tool for this is **feature flags** (Logfire calls them **managed variables**): configuration you define once in code but control from the Logfire UI, without redeploying.

Each link says why it's here.

## Your path

1. **[Feature flags](../reference/advanced/managed-variables/index.md)**: define a value once in your code with a sensible default, then change it live from the Logfire UI. A flag can be a simple on/off switch: turn a feature on or off, or target it to a specific group (beta opt-ins, internal users, a single customer) using your existing trace attributes as the targeting rules; or it can hold richer configuration such as a prompt.

2. **[Feature flags for web and mobile apps](../how-to-guides/client-side-feature-flags.md)**: serve those same flags to browser, mobile, and edge clients through the OpenFeature Remote Evaluation Protocol (OFREP), an open standard for reading feature flags from any client, so any OpenFeature-compatible app can read them without the Python SDK.

3. **Tie changes back to usage**: every managed-variable resolution is recorded in your traces. That means you can correlate a flag or prompt change directly with what happened next (the basis for A/B tests and online experiments) using the same data your app already sends. See [Explore](../guides/web-ui/explore.md) to query that data in SQL and [Dashboards](../guides/web-ui/dashboards.md) to watch it over time.

4. **[Monitor your frontend](../guides/web-ui/frontend.md)**: see page loads, Core Web Vitals (loading, responsiveness, and visual stability), slow API calls, heavy resources, and browser errors across real user traffic.

!!! note "Session replay"
    [Session replay](../guides/web-ui/session-replays.md) is in early access. On the Growth and Enterprise plans, turn on **Session replays** under **Settings → Early access**. On the Team plan, [contact Pydantic](https://pydantic.dev/contact).

## No code required

You don't have to write code to get value from Logfire's AI features — these run entirely in the UI:

- **[Manage prompts in the UI](../reference/advanced/prompt-management/ui.md)**: edit, version, and manage prompts from Logfire's UI without a redeploy.
- **[Prompt Playground](../guides/web-ui/prompt-playground.md)**: try a prompt against real models and compare outputs side by side, no SDK needed.
- **[Review experiment results](../evaluate/review-experiments.md)**: read and compare evaluation runs to see whether a change actually improved quality.
- **[Human review](../evaluate/human-review.md)**: score and annotate agent runs by hand to build a labeled set your team agrees on.

## Try the full journey

- **[Roll out a prompt safely](../cookbook/roll-out-a-prompt-safely.md)**: change a live prompt for some traffic, watch the effect in your data, and roll it back if it gets worse.
