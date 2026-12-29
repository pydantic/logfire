---
title: "Add your own provider to AI Gateway"
description: "Connect an upstream model provider with your own credentials and test it before sending Gateway requests."
---

# Add your own provider to AI Gateway

Use an existing model-provider account with Gateway. Your provider bills you directly; you do not need to activate Logfire's built-in providers.

!!! note "Plan availability"
    Each organization can have up to **3 bring-your-own-key (BYOK) providers** on Personal, **5** on Team, and **20** on Growth. Enterprise and self-hosted Logfire have no BYOK provider-count limit. Built-in providers don't count toward the limit.

    Custom base URLs and custom OpenAI- or Anthropic-compatible providers require **Team, Growth, Enterprise, or self-hosted Logfire**. On Personal, supported vendors must use their own permitted endpoint hosts. For example, an Azure or Vertex account-specific vendor endpoint can be valid, but an arbitrary proxy URL is not.

## Add a provider

You need organization-admin access and a credential for a supported provider. Set any access and spending limits you want at that provider; Logfire stores the credential to forward requests.

1. Open [**AI Inference → Gateway → Providers**](https://logfire.pydantic.dev/-/redirect/default-org/-/gateway/providers) and check the selected organization. From an empty **Connect** page, you can also click **Add your own provider**. It opens **Providers**, and returns you to **Connect** after you save the key.
2. Under **Bring your own provider keys (BYOK)**, click the company whose key you want to add. Companies you already use are at the top, and the rest are under **Available**. Use a named company when possible; choose a custom OpenAI- or Anthropic-compatible provider only if your plan permits custom endpoints.

   <div align="center">

   [![The Providers page with configured companies and their key counts at the top, and other companies under Available](../../../images/guide/ai-gateway/providers-list.png)](../../../images/guide/ai-gateway/providers-list.png)

   *Each company has one page that holds all of its keys.*

   </div>

3. For a company you haven't used yet, the new key form opens right away. Otherwise, click **Add key**.
4. Enter a **Name**. It becomes the route name (slug), the URL segment after `/proxy/`. Then enter the credential and any vendor-specific endpoint details. If your plan permits a different base URL, set it here for custom providers or under **Advanced options** for the others.
5. Click **Test**. This asks the provider for its models using the supplied configuration. A successful check confirms this connection test, not that every model or future request will work. If the check is unsupported or unavailable, you can still save; verify the route with a real request afterward.
6. Gateway creates an endpoint with the same name as the key. If an endpoint with providers already has that name, choose another name for the key. An endpoint left empty by a deleted key is reused. After you save, you can also [add the key to an endpoint you already have](endpoints.md). To limit which models the key can use from the start, set [**Models**](model-access.md) before you save.
7. Click **Save changes** at the top of the page. Then open **Connect**, select the new route, and [send a test request](first-request.md).

The provider's credential is different from the **Gateway API key** that your application sends to Logfire. Never put the upstream provider credential in a Gateway request or a public client.

## Change a key

Click a company on **Providers**, then click a key to open it. You can edit its credential, [models and prices](model-access.md), endpoints, and advanced options in one place. **Save changes** saves every key you edited on the page.

If you change the base URL, enter the credential again before you save. Logfire keeps the saved credential only when you change the URL back to the provider's standard one.

Under **Endpoints**, click **+ Endpoint** to create an endpoint for the key. To add the key to an endpoint you already have, choose that endpoint in the list. Its [**Routing** tab](endpoints.md) opens, where you click **Add provider** and set the key's priority. To remove the last active key of an endpoint, add another key to that endpoint first.

## Verify it worked

On **Providers**, open the company and confirm that the new key is listed with its endpoint. On **Endpoints → your endpoint → Routing**, confirm that it is assigned and **Available for routing**. The route's **Connect** snippet should then target its slug.

## Troubleshooting

- If the connection test fails, check that you added the key under the right company, then recheck the base URL, credential permissions, and the provider's own model-listing API. A credential can be valid but lack permission to list models. If you changed the base URL, run the check again.
- If the test passes but inference fails, check the model identifier, upstream account quota, and the provider's error. **Test** is not an inference test.
- If **Connect** says the endpoint has no active providers, confirm that the provider is **Available for routing** on the endpoint's **Routing** tab.
- If a model is unavailable because pricing is required, [set a custom price](model-access.md#set-custom-prices-on-a-byok-provider) for it, or see [first-request troubleshooting](first-request.md#troubleshooting).
- If a model is rejected with `403`, check the key's [**Models** setting](model-access.md).

For one stable URL across multiple providers, [configure an endpoint](endpoints.md).
