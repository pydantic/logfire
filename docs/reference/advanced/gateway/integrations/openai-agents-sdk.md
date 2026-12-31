---
title: "Connect OpenAI Agents SDK to the AI Gateway"
description: "Send OpenAI Agents SDK model requests through the Logfire AI Gateway."
---

# Connect OpenAI Agents SDK to the AI Gateway

Send requests from your OpenAI Agents SDK agents through the Logfire AI Gateway.

The [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/) builds systems where agents collaborate, hand off tasks, and call tools. Both examples configure its model provider with an OpenAI-compatible gateway route.

## Before you start

- Complete the [AI Gateway prerequisites](index.md#before-you-start), including setting `LOGFIRE_GATEWAY_API_KEY` in your terminal.
- Use an existing OpenAI Agents SDK project with the packages imported by your chosen example installed.

!!! note "Model data passes through Logfire"
    This configuration sends prompts, tool inputs, and model responses through the Logfire AI Gateway and the selected model provider. Logfire stores the conversation content in the project that owns the key, unless [**Include messages**](../data-retention.md#turn-off-message-capture) is off for that project. Calls to built-in providers count toward your gateway spend.

## TypeScript

Set `apiKey` to your gateway key and `baseURL` to the OpenAI-compatible gateway route. Copy the route and a supported model name from the Gateway **Connect** page.

```typescript title="openai-agents-sdk-gateway.mts" hl_lines="11-12 21-24" skip-run="true" skip-reason="external-connection"
import { Agent, OpenAIProvider, Runner } from '@openai/agents';
import { z } from 'zod';

const envSchema = z.object({
  LOGFIRE_GATEWAY_API_KEY: z.string(),
});

const env = envSchema.parse(process.env);

const provider = new OpenAIProvider({
  apiKey: env.LOGFIRE_GATEWAY_API_KEY,
  baseURL: 'https://gateway-us.pydantic.dev/proxy/openai',
});

const runner = new Runner({ modelProvider: provider });

const agent = new Agent({
  name: 'Weather Agent',
  instructions: 'You are a concise weather assistant.',
  model: 'gpt-5.4-mini',
  modelSettings: {
    store: false,
    providerData: { include: ['reasoning.encrypted_content'] },
  },
});

const result = await runner.run(agent, 'What is the weather in London?');

console.log(result.finalOutput);
```

The TypeScript SDK uses the OpenAI Responses API by default. When an agent calls a tool, the SDK sends the model's reasoning items back on the next turn. A [built-in OpenAI provider](../data-retention.md#built-in-openai-providers-never-store-a-response) stores nothing, so it refuses reasoning items that have no `encrypted_content`. The `modelSettings` above ask OpenAI for the encrypted reasoning, so the SDK can send it back. Don't pass `previousResponseId` or `conversationId` to `run` on a built-in provider.

## Python

Pass the same key and route to `AsyncOpenAI`. The example disables the Agents SDK's own tracing; gateway telemetry still records the model request.

```python title="openai-agents-sdk-gateway.py" hl_lines="8-9" skip-run="true" skip-reason="external-connection"
import asyncio
import os

from agents import Agent, OpenAIChatCompletionsModel, Runner, set_tracing_disabled
from openai import AsyncOpenAI

client = AsyncOpenAI(
    api_key=os.environ['LOGFIRE_GATEWAY_API_KEY'],
    base_url='https://gateway-us.pydantic.dev/proxy/openai',
)

agent = Agent(
    name='Weather Agent',
    instructions='You are a concise weather assistant.',
    model=OpenAIChatCompletionsModel(
        model='gpt-5.4-mini',
        openai_client=client,
    ),
)


async def main() -> None:
    set_tracing_disabled(True)
    result = await Runner.run(agent, 'What is the weather in London?')
    print(result.final_output)


if __name__ == '__main__':
    asyncio.run(main())
```

## Verify it worked

Run either example from your terminal. It prints the agent's final response. That confirms the client reached the gateway. Organization admins can also open **AI Inference** > **Gateway** > **Spending** to see usage for the key. Open the **Live** view of the project that owns the key to inspect the request trace.

## Troubleshooting

- **The example cannot read `LOGFIRE_GATEWAY_API_KEY`:** set the environment variable in the same terminal where you run the example.
- **A later turn returns `400` with `not available with Logfire-managed OpenAI credentials`:** set the `modelSettings` shown in the TypeScript example, and don't pass `previousResponseId` or `conversationId`.
- **The request returns an authentication or model error:** copy the URL and model name again from the Gateway **Connect** page, and confirm that the selected route supports the OpenAI request format.
