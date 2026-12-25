---
title: "Route AI Gateway requests across providers"
description: "Create a Gateway endpoint and configure provider traffic sharing and fallbacks."
---

# Route requests across providers

A Gateway endpoint gives your application one route while you change its upstream providers in Logfire. Start with a single provider; add another only when you need traffic sharing or a fallback. You need organization-admin access to edit endpoints.

Endpoint priorities and weights are included on every Gateway plan. Your plan's [BYOK provider limit](byok-providers.md) still applies when adding providers to use in a route.

[Adding a bring-your-own-key (BYOK) provider](byok-providers.md) normally creates an endpoint with the same route name. You can use that endpoint as-is or create a separate one:

1. Open [**AI Inference → Gateway → Endpoints**](https://logfire.pydantic.dev/-/redirect/default-org/-/gateway/endpoints), check the selected organization, and click **New endpoint**.
2. Enter a **Name**, such as `production-chat`. It becomes the endpoint's slug, the URL segment after `/proxy/`.
3. Under **Provider**, choose a configured provider. To describe the endpoint, click **Add a description**. Click **Create endpoint**, and the endpoint opens on **Routing**.
4. To add a second provider, click **Add provider**, choose the provider, and leave **Available for routing** on. Then choose whether it should share a group or be a fallback. **Routing priority** uses higher numbers first. Providers with the same priority share a group; **Traffic weight** sets their relative share within that group. A weight of `0` makes a provider fallback-only within its group. A lower-priority group is tried after higher-priority providers return retryable errors.

   <div align="center">

   [![The routing editor showing priority, weight, availability, and the first-attempt preview for a sample provider](../../../images/guide/ai-gateway/routing-priority-weight.png)](../../../images/guide/ai-gateway/routing-priority-weight.png)

   *Routing controls for one provider in the first-choice group.*

   </div>

5. Click **Connect** on the endpoint and copy the generated snippet: your application's URL uses the endpoint slug, not a provider slug. Send a test request. Inspect its trace in the project that owns the API key to confirm which provider handled it.

Before combining providers, confirm they support the request format and model identifier your application sends. Failover does not translate an unsupported model or API format into one another. A paused provider stays configured but receives no requests.

## See whether an endpoint is in use

The **Endpoints** list shows each endpoint's requests in the last 24 hours and when it was last used. Check this before you change or delete an endpoint.

Open an endpoint to see its **Overview** tab, for the last day or the last 7 days:

- **Requests** shows successful and failed requests over time. You can filter by provider and by outcome. A request that falls back to another provider counts once, by its final result. When you filter by one provider, the chart counts the attempts that provider received.
- The API keys that called the endpoint. If no key called it in the selected time, the tab lists the keys that called it earlier, from up to 90 days of history.
- The current routing, with **Edit routing** to change it.

An endpoint with no provider opens on **Routing** instead. On self-hosted Logfire, usage shows only if Gateway request tracking is turned on.

## Verify it worked

The endpoint's **Routing** tab shows each provider's priority, weight, and availability. The routing preview in **Add provider** or **Edit routing** shows its expected share of first attempts; it is not a guarantee of exact distribution in a small sample.

## Troubleshooting

- **No providers assigned:** add one on **Routing** before using the endpoint.
- **No active providers:** turn on **Available for routing** for at least one assigned provider and confirm the provider itself is active.
- **Fallback not used:** check the priority order and the error returned by the first provider. Fallback is for retryable failures, not every unsuccessful response.
- **Unexpected model error:** test the model on each provider you put into a shared or fallback path.

Once routing works, [set included spending limits](spending-policies.md). [Data protections](protect-data.md), [optimizations](optimizations.md), and advanced spending policies have separate [plan and Early Access requirements](index.md#plan-availability).
