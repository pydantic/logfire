---
title: "AI Gateway"
description: "Route LLM calls through a single Logfire-managed endpoint with built-in spending limits, fallbacks, and usage tracking."
---

# AI Gateway

The Logfire AI Gateway lets you route LLM calls through a single endpoint with built-in spending limits, fallbacks, and usage tracking. Instead of scattering provider API keys across your applications, you point your existing SDKs (OpenAI, Anthropic, Google GenAI, Pydantic AI, or plain HTTP) at the gateway and authenticate with a gateway API key that you manage in Logfire.

!!! note
    The gateway is for **routing** your model calls. If you only want to **see and debug** the calls you already make, you don't need it: [instrument a framework](../../../integrations/llms/index.md) instead.

The gateway gives you:

- **One endpoint, many providers**: call OpenAI, Anthropic, Google, AWS Bedrock, Groq, Mistral, and more through provider-compatible endpoints, using the SDKs you already have.
- **Key management**: project-scoped and personal API keys with per-key spending limits and expiry, managed in the Logfire UI.
- **Cost controls**: included per-key limits and an organization-wide budget, plus project and member limits.
- **Failover and load balancing**: gateway endpoints route requests across one or more providers, using priorities and weights.
- **Observability**: every gateway request is traced into the Logfire project that owns the API key. The exception is a request whose `traceparent` header marks the trace as not sampled.

The gateway is configured per **organization** and is available on the Personal, Team, Growth, and Enterprise Cloud plans, and on self-hosted Logfire.

## Getting started

For the shortest path to a working call, follow [Send your first Gateway request](first-request.md). It covers the provider choice, credential, Connect snippet, and a check that the request arrived. Then add only the controls you need:

- [Add your own provider](byok-providers.md) to use an existing upstream account.
- [Route across providers](endpoints.md) for traffic sharing or failover behind one URL.
- [Protect request data](protect-data.md) with prebuilt or custom Guardrails.
- [Optimize requests](optimizations.md) with endpoint-scoped instructions.
- [Control spending](spending-policies.md) with included key and organization limits, or advanced spending policies.
- [Control model access and pricing](model-access.md) to choose which models each provider serves and set custom prices for BYOK providers.

### Plan availability

You do not need a paid plan to send Gateway requests or set basic spending limits. Some configuration options require a higher plan or Early Access:

| Feature | Availability |
|---------|--------------|
| Connect, endpoint priorities and weights, and key, organization, project, and member spending limits | All Gateway plans, including Personal. |
| BYOK providers | Up to 3 on Personal, 5 on Team, and 20 on Growth; unlimited on Enterprise and self-hosted Logfire. |
| Built-in providers | Team, Growth, Enterprise, or self-hosted Logfire. A Personal organization that already set up Gateway billing or received Gateway credit keeps access. |
| Custom provider base URLs and custom OpenAI- or Anthropic-compatible providers | Team, Growth, Enterprise, or self-hosted Logfire. |
| Prebuilt and custom-pattern Guardrails | In Beta. The **Observe** action is on all Gateway plans. **Flag response**, **Redact**, and **Block** require Enterprise or self-hosted Logfire. |
| Model access and custom BYOK prices | All Gateway plans, in Beta. |
| Optimizations | In Beta on Growth, Enterprise, or self-hosted Logfire. |
| Spending policies | Early Access, enabled in **Settings → Early access**. Creating or changing a policy requires Enterprise or self-hosted Logfire. Not required for the included spending limits. |
| Presidio protections | Enterprise Cloud or self-hosted Logfire, with Guardrails enabled. |

[**Settings → Early access**](https://logfire.pydantic.dev/settings/early-access) is available when your account belongs to an eligible organization. Its feature choices apply to your account in this browser, not automatically to every member. Individual guides explain which option to enable. For pricing and Enterprise contract details, see [Logfire plans](https://pydantic.dev/pricing).

### Enable the gateway

1. Open [**AI Inference → Gateway**](https://logfire.pydantic.dev/-/redirect/default-org/-/gateway) and check the selected organization.
2. Click **Enable recommended setup**.

The recommended setup enables the gateway, checks built-in providers, turns on telemetry for a project, installs recommended guardrails, and creates your first API key (named **Quick Start**). If built-in providers require a paid plan or a payment method, setup can finish without activating them. Upgrade your plan, add a payment method, or [bring your own provider](byok-providers.md) before sending a request. When a route is ready, open **Connect** for a working snippet.

If you prefer to wire things up yourself, **Manual setup** just turns the gateway on and leaves providers, telemetry, and keys to you.

!!! note "Prerequisites"
    - You need to be an **organization admin** to enable the gateway and manage providers, gateway endpoints, and spending. Non-admin members see only the **Connect** and **API keys** pages.
    - The organization needs at least one **project**: API keys and telemetry are scoped to a project.
    - Built-in providers require a paid plan or self-hosted Logfire, except for some existing Personal organizations (see [Plan availability](#plan-availability)). They draw from a prepaid balance. Activation may require a payment method and set up auto-recharge; an eligible promotional credit can provide balance-backed access without a saved payment method. Review the amounts and terms shown during activation. You can instead add your own provider credentials (see [Providers](#providers)). On the Personal plan, your own credentials must be for a supported vendor at its permitted endpoint; custom endpoints require a paid plan.

Once enabled, the Gateway sidebar has pages for **Connect**, **Endpoints**, **Providers**, **API keys**, **Spending**, and **Settings**. Other pages, including **Guardrails**, **Optimizations**, and **Spending policies**, appear when available to your organization.

Gateway links open your default organization in the hosted app. Switch organizations if needed before changing settings. On self-hosted Logfire, use the same navigation in your own deployment.

### Connect an SDK

The [**Connect** page](https://logfire.pydantic.dev/-/redirect/default-org/-/gateway/connect) generates ready-to-run snippets: choose a route, get or select a project API key, then copy the snippet for your SDK (curl, Pydantic AI, Python or TypeScript OpenAI SDK, Python Anthropic SDK, Google GenAI SDKs). You can change the model under **Customize connection** or click **Try in playground** to test the same configuration in the Logfire Playground. See the [step-by-step Connect guide](first-request.md) for payment, credential, verification, and troubleshooting paths.

The gateway base URL depends on your Logfire region:

| Region | Gateway base URL |
|--------|------------------|
| US | `https://gateway-us.pydantic.dev/proxy` |
| EU | `https://gateway-eu.pydantic.dev/proxy` |
| Self-hosted | `https://<your-logfire-host>/proxy` |

Requests are addressed to `<gateway-base-url>/<route>`, where `<route>` is a provider slug from the **Providers** page or a gateway endpoint slug from the **Endpoints** page. Authenticate the request with an `Authorization: Bearer` header carrying your gateway API key.

For example, with an OpenAI-compatible provider whose slug is `openai`, in the US region:

=== "curl"

    ```bash
    curl https://gateway-us.pydantic.dev/proxy/openai/chat/completions \
      -H "Authorization: Bearer <YOUR_GATEWAY_API_KEY>" \
      -H "Content-Type: application/json" \
      -d '{
        "model": "gpt-5.2",
        "messages": [{"role": "user", "content": "Hello!"}]
      }'
    ```

=== "Python (OpenAI SDK)"

    ```python skip-run="true" skip-reason="external-connection"
    from openai import OpenAI

    client = OpenAI(
        api_key='<YOUR_GATEWAY_API_KEY>',
        base_url='https://gateway-us.pydantic.dev/proxy/openai',
    )

    response = client.chat.completions.create(
        model='gpt-5.2',
        messages=[{'role': 'user', 'content': 'Hello!'}],
    )
    print(response.choices[0].message.content)
    ```

=== "Pydantic AI"

    ```python skip-run="true" skip-reason="external-connection"
    import os

    from pydantic_ai import Agent

    os.environ['PYDANTIC_AI_GATEWAY_API_KEY'] = '<YOUR_GATEWAY_API_KEY>'
    os.environ['PYDANTIC_AI_GATEWAY_BASE_URL'] = 'https://gateway-us.pydantic.dev/proxy'

    agent = Agent('gateway/openai:gpt-5.2')
    print(agent.run_sync('Hello!').output)
    ```

Anthropic-type providers expose the Anthropic Messages API instead: the same pattern with the Anthropic SDK:

```python skip-run="true" skip-reason="external-connection"
from anthropic import Anthropic

client = Anthropic(
    api_key='<YOUR_GATEWAY_API_KEY>',
    base_url='https://gateway-us.pydantic.dev/proxy/anthropic',
)

response = client.messages.create(
    model='claude-opus-4-8',
    max_tokens=1024,
    messages=[{'role': 'user', 'content': 'Hello!'}],
)
print(response.content[0].text)
```

Use the **Connect** page as the source of truth for your organization: it substitutes your actual provider slugs, a model the provider supports, your region's gateway URL, and (for keys created in your session) the plaintext API key.

## Concepts

### Providers

A provider is an upstream LLM service the gateway can forward requests to. Each provider has a **slug** which becomes the route segment in your request URL. There are two kinds:

- **Built-in providers** are managed by Logfire: no upstream account or API key needed. They require a paid plan or self-hosted Logfire, except for some existing Personal organizations (see [Plan availability](#plan-availability)). Usage draws from your organization's prepaid gateway balance. Activation is separate from enabling Gateway; it may require a payment method, while eligible promotional credit can allow activation without one. Auto-recharge is configurable when a payment method is on file.
- **Bring-your-own-key (BYOK) providers** use credentials you supply on the **Providers** page. The current provider picker includes OpenAI, Anthropic, Google AI Studio, Google Vertex AI, Azure Foundry, AWS Bedrock, Groq, Hugging Face, Mistral, Ollama, Doubleword, Modal, TypeSafe AI, and custom OpenAI- or Anthropic-compatible endpoints. Upstream usage is billed directly by your provider.

!!! note "Custom endpoints require a paid plan or self-hosted Logfire"
    On the Team, Growth, and Enterprise plans, and on self-hosted Logfire, you can point a BYOK provider at any HTTPS endpoint, including your own OpenAI- or Anthropic-compatible server.

    On the Personal plan, each BYOK provider must use its vendor's endpoint. Vendors with a single public API, such as OpenAI, Anthropic, or Groq, use that API's standard base URL. Vendors with per-account endpoints, such as Azure Foundry, Google Vertex AI, and AWS Bedrock, accept only that vendor's own endpoint hosts. Custom OpenAI- and Anthropic-compatible providers are not available.

### API keys

Gateway API keys authenticate requests to the gateway. Keys are scoped to a project and come in two flavors, both managed on the **API keys** page:

- **Project keys** are created and managed by admins, for shared or production use.
- **Personal keys** belong to an individual member (useful for local development); regular members can create and reveal their own.

Each key can have an expiry date and its own **spending limits**: daily, weekly, monthly, and total. The recommended setup creates a first project key named **Quick Start**.

The **API keys** page shows when each key was last used. Open a key and select **Change history** to see who changed its settings, and when.

### Gateway endpoints

A gateway endpoint routes requests across one or more providers under a single slug. Manage gateway endpoints on the **Endpoints** page. Higher-priority provider groups are tried first; weights share traffic within a group. Use the endpoint's slug in place of a provider slug in your request URL. See [Route across providers](endpoints.md) for the setup steps.

### Spending limits and balance

The **Spending** page shows usage analytics for the organization, broken down by project, member, and API key. Every Gateway plan includes these limits:

- **Per-key limits**: daily, weekly, monthly, and total caps set on each API key.
- **Organization-wide limits**: a shared daily, weekly, or monthly budget across the organization, set in **Gateway → Spending → Overview**.
- **Per-project limits**: daily, weekly, and monthly caps for each project, set in **Gateway → Spending → Projects**.
- **Per-member limits**: daily, weekly, and monthly caps for individual organization members, set in **Gateway → Spending → Members**.

**Spending policies** add reusable provider- and model-scoped budgets attached to an organization, project, member, or API key. They are in Early Access, and creating or changing a policy requires Enterprise or self-hosted Logfire. They are not required to limit spending. See [Control Gateway spending](spending-policies.md) for both included limits and advanced policy setup.

Separately, built-in provider usage draws from a **prepaid balance**. You can enable auto-recharge with a threshold and a top-up target. Auto-recharge adds funds; it does not increase your configured spending limits.

### Telemetry

The gateway records every request as a span (one unit of work, with a start and a duration) in the Logfire project that owns the API key, so you can see your LLM traffic next to the rest of your telemetry: models, latency, token usage, cost, and conversation content. No setting turns these spans off (see [Request spans have no off switch](data-retention.md#request-spans-have-no-off-switch)). The Gateway exports no span for a request whose `traceparent` header marks the trace as not sampled. You can change whether a project's traces include prompts and responses in **Gateway → Settings**, under **Telemetry**.

!!! note
    Turning on **Include messages** stores prompts, responses, and system instructions in your project. With it off, traces still show usage, cost, model, status, and timing. Existing traces are kept.

To make a Gateway span part of the trace that your app already records, and to copy your own attributes onto it, see [Gateway requests in your app's trace](telemetry.md).

## Use the gateway with AI coding tools

The standalone Logfire CLI can launch an AI coding tool through a temporary local proxy. From your application's directory, sign in and connect a Logfire project, then launch Claude Code:

```bash
uvx logfire-cli auth
uvx logfire-cli init
uvx logfire-cli --beta agent proxy launch claude
```

Skip `auth` if you are already signed in. The proxy passes a temporary local credential to Claude Code while keeping your Gateway credential in the proxy process. The same command supports `codex`, `copilot`, and `opencode`; Copilot and OpenCode also require `--model`. Run `uvx logfire-cli --beta agent proxy serve` to configure a tool manually, or `uvx logfire-cli --beta agent gateway configure` to install persistent Gateway settings for Codex or Claude Code. These agent commands are in beta.

For self-hosted Logfire, set `LOGFIRE_BASE_URL` to your Logfire URL. If the Gateway uses a different URL, pass it explicitly when launching the proxy:

```bash
uvx logfire-cli --beta agent proxy launch --gateway-url "https://<your-gateway-host>/proxy" claude
```

The same `--gateway-url` option works with `agent proxy serve`.

## See also

- [Embeddings](embeddings.md): discover and call embedding models through the gateway.
- [Prompt Management: Access and Prerequisites](../prompt-management/plan-requirements.md): prompt runs execute through the gateway and spend gateway budget.
- [Cost & Usage](../../../logfire-costs.md): plan tiers and how usage is billed.
