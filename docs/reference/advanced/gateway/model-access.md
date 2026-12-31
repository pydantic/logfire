---
title: "Control AI Gateway model access and pricing"
description: "Choose which models each of your provider keys can use through AI Gateway, and set custom per-model prices."
---

# Control Gateway model access and pricing

Choose which models your applications can call through each [bring-your-own-key (BYOK) provider](byok-providers.md), and track costs at your own rates. Each key has a **Models** setting that decides which models it allows, and a **Custom prices** setting that overrides the price Gateway uses to calculate cost.

You do not need to change either setting to send requests: a key allows every model until you change it. Access settings apply to every request routed through that key, whichever Gateway API key or [gateway endpoint](endpoints.md) the request uses. You need organization-admin access to change them.

!!! note "Model access and pricing is in Beta"
    **Models** and **Custom prices** are available to every organization that can add its own provider, and the workflow may change while they are in Beta.

## Allow or block models

1. Open [**AI Inference → Gateway → Providers**](https://logfire.pydantic.dev/-/redirect/default-org/-/gateway/providers), check the selected organization, click a company, and click the key to open it.
2. Under **Models**, choose one:
    - **All** allows every model, including models the provider adds later. This is the default.
    - **Only these** allows the models you list and blocks everything else.
    - **All except** blocks the models you list and allows everything else, including models the provider adds later.
3. For **Only these** or **All except**, click **+ Model** and pick models from the list. Click the **×** on a model to take it off the list.
4. Click **Save changes** at the top of the page. Nothing changes for your applications until you save.

   <div align="center">

   [![An OpenAI key with Models set to Only these and three allowed models](../../../images/guide/ai-gateway/model-access-models.png)](../../../images/guide/ai-gateway/model-access-models.png)

   *This key allows three models and blocks the rest.*

   </div>

!!! warning "Switching to Only these rejects requests for every other model"
    After you save, requests for models that aren't on the list fail, including models your applications already use. Add every model you need before you save.

A request for a blocked model fails with `403` and the error code `model_not_allowed`. The message says why. When the model is on an **All except** list:

```
Model `gpt-5.4-mini` is blocked for this provider. An organization admin can change this under Gateway → Providers → Models.
```

When the key uses **Only these** and the model isn't on the list:

```
This provider only allows listed models, and `gpt-5.4-mini` isn't listed. An org admin can add it in Gateway → Providers → Models.
```

## Add a fine-tuned or unlisted model

If the provider doesn't list a model, such as your own fine-tuned model, use its ID. In any **+ Model** list, type the ID exactly as your application sends it, for example `ft:gpt-4.1-mini-2025-04-14:acme::support-v2`, and select it.

- With **Only these**, add the model under **Models** to allow it.
- With **All** or **All except**, the model is already allowed. Don't add it under **All except**, because that list blocks models.

Then add the model under [**Custom prices**](#set-custom-prices-on-a-byok-provider). Without a price, Gateway can't calculate its cost.

## Set custom prices on a BYOK provider

Gateway calculates each request's cost from its token counts and a price in USD per million tokens. By default it uses the **catalog price** from Gateway's model catalog. That cost counts toward [spending limits and policies](spending-policies.md). A custom price replaces the catalog price for one model on one key. Use it when you pay a negotiated rate or when the catalog has no price for the model. It changes only the cost Gateway records; your provider still bills you directly.

1. Open the key and expand **Advanced options**.
2. Under **Custom prices**, click **+ Model** and pick a model. The list shows only models that the key allows. If the model has a catalog price, the fields start with it; otherwise they start empty.
3. Enter **Input** and **Output** prices. **Cache read** and **Cache write** price tokens served from or written to the provider's prompt cache; they are optional, and empty values use the input price.
4. Click **Save changes** at the top of the page.

   <div align="center">

   [![The Custom prices list of a key with input, output, and cache prices for several models](../../../images/guide/ai-gateway/model-access-prices.png)](../../../images/guide/ai-gateway/model-access-prices.png)

   *Custom prices in USD per million tokens.*

   </div>

If the provider answers with a dated version of the model you requested, such as `gpt-5.4-mini` answered as `gpt-5.4-mini-2026-03-17`, a custom price on `gpt-5.4-mini` also applies. If both names have a custom price, the dated name's price applies. On a Bedrock provider whose base URL is Bedrock Mantle (`https://bedrock-mantle.<region>.api.aws`), a custom price on an `anthropic.` model also applies when the response drops that prefix, such as `anthropic.claude-opus-4-7` answered as `claude-opus-4-7`. For any other name in the response, Gateway uses the custom price of the model in the response, or its catalog price if it has none.

To return to the catalog price, remove the model from **Custom prices** and click **Save changes**. Built-in providers always use the catalog price.

## Requests for a model with no price

Gateway refuses a request before it reaches the provider when it needs a price for the model and has none.

| Provider | When | Status |
| --- | --- | --- |
| Built-in | The catalog has no price for the model | `404` |
| BYOK with **Require pricing data** turned on | The model has no catalog price and no custom price | `400` |

A built-in provider answers:

```
No cost data available for model `my-model`. If you expected this to work, please let us know on Slack: https://pydantic.dev/docs/logfire/join-slack/
```

A BYOK provider answers:

```
Cost estimates are currently required but there is no cost data available for `my-model`. Disable required cost estimates to use this model.
```

Built-in providers are billed through Logfire, so Gateway never forwards a built-in request that it can't price. A BYOK provider forwards an unpriced request when **Require pricing data** is off, and Gateway records no cost for it.

!!! note "A `404` with this message is not a wrong URL"
    The route and the provider exist. Check the model ID first. If the ID is correct, the catalog has no price for that model yet.

## Verify it worked

Open **Playground** from the sidebar, choose the provider and model, and send a short message. The Playground needs a project API key; if it shows **project key required**, click **Create project key** first.

- An allowed model answers. A blocked model still appears in the model list, but the request returns the `403` error above.
- For a custom price, check the cost shown under the reply. It should match your price, not the catalog price.

### Custom prices in traces

When you call Gateway from your code, the cost Gateway calculates, including your custom price, is recorded as `operation.cost` on the model request span. This needs one of:

- [Pydantic AI](https://ai.pydantic.dev/) 2.68 or later.
- The Logfire SDK 6.0 or later, with [`instrument_openai`](../../../integrations/llms/openai.md), [`instrument_anthropic`](../../../integrations/llms/anthropic.md), or [`instrument_google_genai`](../../../integrations/llms/google-genai.md). For Google, use `google-genai` 1.69.0 or later, below 3.0: earlier versions record no Gateway cost for streamed requests, and 3.0 and later aren't instrumented yet.

If a response has no cost from Gateway, the Logfire SDK's OpenAI and Anthropic integrations record an estimate from catalog prices instead, which doesn't include your custom price, and the Google GenAI integration records no cost.

## Troubleshooting

- **A model is rejected unexpectedly:** check the key's **Models** setting. With **Only these**, every model that isn't on the list is rejected, including newly released ones.
- **A blocked model still works:** check which provider handled the request. Settings are per key, so an endpoint can still reach the model through another provider.
- **No pricing data error:** on a BYOK provider, **Require pricing data** is turned on under the key's **Advanced options** and the model has no price. Set a custom price, or turn that setting off. On a built-in provider, the catalog has no price for the model, so check the model ID. See [Requests for a model with no price](#requests-for-a-model-with-no-price).
- **Batch or file requests fail with `403`:** on a BYOK provider that blocks any model, Gateway rejects requests whose model it can't read, such as requests it passes through without parsing.
- **A custom price is ignored:** check which model the response reports. The Playground shows it under each reply. If it is not the model you requested or a dated version of it, set the price on the reported model ID.
- **Costs look wrong:** prices are per **million** tokens. Check whether cache prices are set; empty ones use the input price.

To cap what the allowed models can spend, [set spending limits](spending-policies.md).
