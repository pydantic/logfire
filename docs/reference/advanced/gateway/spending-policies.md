---
title: "Control AI Gateway spending"
description: "Set included per-key and organization-wide spending limits, or use advanced spending policies through Early Access."
---

# Control Gateway spending

Every Gateway plan, including Personal, includes **per-key**, **organization-wide**, **per-project**, and **per-member** spending limits. You do not need spending policies or Early Access to use them. Start with a key or organization limit to control one application's usage or your organization's combined usage.

These limits apply to requests routed through Gateway, not calls made directly to your provider. Built-in providers also draw from a prepaid balance; adding balance does not raise a spending limit, and raising a limit does not add balance.

## Limit a specific API key

1. Open [**AI Inference → Gateway → API keys**](https://logfire.pydantic.dev/-/redirect/default-org/-/gateway/api-keys), check the selected organization, and select the key you want to limit.
2. Click **Edit**. Under **Spending limits**, enter a **Daily**, **Weekly**, **Monthly**, or **Total** limit in whole US dollars, then click **Save changes**. You can also set these limits when creating a key.
3. Return to the key's details and check **Usage & Spending Limits** to confirm the saved values and current spending.

Leave a field empty for no limit at that level. A limit of `0` blocks requests; it does not mean unlimited. The total limit covers the key's lifetime and does not reset with a new day, week, or month. Admins can manage project keys; members can manage their own personal keys.

## Set a global limit for your organization

You need organization-admin access to change organization-wide limits.

1. Open [**AI Inference → Gateway → Spending**](https://logfire.pydantic.dev/-/redirect/default-org/-/gateway/spending), check the selected organization, and stay on **Overview**.
2. Under **Usage and limits**, click **Edit limits**. Enter a **Daily**, **Weekly**, or **Monthly** limit in whole US dollars and click **Save limits**.
3. Check **Usage and limits** to confirm the saved limits alongside the organization's current spending.

This budget is shared across the organization, not granted separately to each key. For example, a $100 monthly organization limit and a $20 monthly key limit restrict that key to $20 while it also contributes to the shared $100 budget. Reaching either applicable limit blocks further requests until that window resets or an admin changes the limit.

For finer control without spending policies, set per-project and per-member limits on the same **Spending** page. Open **Projects** or **Members**, then click **Edit limits** on a row. You can also select a project and use **Edit limits** under **Usage and limits**. Both offer daily, weekly, and monthly limits.

## Create and attach an advanced spending policy

!!! note "Early Access: Enterprise or self-hosted"
    Spending policies provide reusable, provider- and model-specific budgets beyond the included limits above. Creating or changing a policy requires an Enterprise organization or a self-hosted deployment. To see them, open [**Settings → Early access**](https://logfire.pydantic.dev/settings/early-access) and turn on **AI Gateway spending policies**. This choice applies to your account in this browser.

A **spending policy** does nothing until you **attach** it to an organization, project, member, or API key. A limit that you create on this page blocks requests after it is reached. An existing limit in **Track only** mode records an overage without stopping requests. Policies work alongside the included limits; they do not replace them, upstream quotas, or the built-in balance.

You need organization-admin access to manage spending policies.

1. Open [**AI Inference → Gateway → Spending policies**](https://logfire.pydantic.dev/-/redirect/default-org/-/gateway/spending-policies) and check the selected organization. **Spending** is a separate page with usage charts.
2. Under **What do you want to limit?**, select **Organization**, **Project**, **Member**, or **API key**, then pick the project, member, or key.
3. Under **How do you want to count the spend?**, select **One shared budget**, **A budget for each teammate**, or **A budget for each API key**, where available. A shared organization budget is different from the same dollar limit granted independently to every key.
4. If the organization already has a policy, select **Create a new policy**. Give the policy a name. Under **Limits**, choose a **Provider** and **Model**, or leave them at **All providers** and **All models**. Enter at least one **Daily**, **Weekly**, or **Monthly** dollar limit. Click **Add limit** only when a different provider or model needs a different limit.

   <div align="center">

   [![A sample monthly $20 blocking budget in the New spending policy form](../../../images/guide/ai-gateway/spending-policy-budget.png)](../../../images/guide/ai-gateway/spending-policy-budget.png)

   *A $20 monthly budget in Block mode, before attaching the policy.*

   </div>

5. Click **Create and attach**. To reuse a policy on another target, repeat steps 2 and 3, select **Use an existing policy**, pick the policy, and click **Attach policy**.

   <div align="center">

   [![Attaching a spending policy to a project with a separate budget per API key](../../../images/guide/ai-gateway/spending-policy-attachment.png)](../../../images/guide/ai-gateway/spending-policy-attachment.png)

   *This project attachment gives each key its own budget. A shared budget would pool their spending instead.*

   </div>

New keys and members under an attached target can inherit its policy. Review any exceptions you configure for an organization or project attachment.

### Verify the policy

Back on **Spending policies**, select the policy and confirm its target. Send a small test request, then inspect **Spending** usage for the relevant project, member, or key. For a blocking rule, test with a deliberately low limit in a non-production environment and confirm that subsequent requests are rejected; restore the intended limit afterward.

## Watch the advanced spending controls tutorial

{{ video("0d17a4f999744cae4bafd7ce2dac8e7e", 30, 56) }}

[Watch the advanced AI Gateway spending controls tutorial](https://customer-nmegqx24430okhaq.cloudflarestream.com/0d17a4f999744cae4bafd7ce2dac8e7e/watch).

## Troubleshooting

- **Policy has no effect:** confirm it is attached to the right target and that the provider, model, time window, and budget split match the request.
- **Requests still succeed over budget:** check whether the limit is **Track only** rather than **Block**, and which target's budget the request uses.
- **Requests stop before the policy limit:** check key, member, project, and organization limits, other attached policies, upstream quotas, and (for built-in providers) the prepaid balance.

To set up the first route and credential, return to [your first Gateway request](first-request.md).
