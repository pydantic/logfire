---
title: "Keep prompts and responses out of Logfire"
description: "Turn off the capture of LLM prompts, responses, and tool content for the instrumentation that sends your AI spans to Logfire."
---

# Keep prompts and responses out of Logfire

Send AI traces to **Logfire** with their timing and errors, but without the text that your application sends to a model or gets back from it.

Use this page when that text must never leave your systems. [Scrubbing](scrubbing.md) is a different tool: it redacts values that match a pattern, and it does not stop the capture of this content.

The setting belongs to the library that records your AI spans, not to the agent framework. Find that library in the headings below. The integration page for your framework names it in the install command.

!!! warning "You can't read conversations in Logfire after this"
Logfire still shows each model call and tool call as a **span** (one unit of work: a single operation, with a name, a start, and a duration). It no longer shows what was said, and you can't recover that text later.

## Pydantic AI

To turn off prompt and response capture for [Pydantic AI](../integrations/llms/pydanticai.md), pass `include_content=False`:

```python skip-run="true" skip-reason="external-connection"
import logfire

logfire.configure()
logfire.instrument_pydantic_ai(include_content=False)
```

If your agent calls Grok through `XaiModel`, change the [xAI SDK](#xai-sdk) setting too. That SDK records the same prompts and responses in its own spans, and `include_content=False` does not reach them.

## xAI SDK

The [xAI SDK](https://github.com/xai-org/xai-sdk-python#telemetry--observability) for Python records its own spans, with prompts and responses, as soon as you call `logfire.configure()`. You don't need to turn on an instrumentation for this to happen.

To keep the spans but turn off prompt and response capture, set this environment variable before your application starts:

```bash
export XAI_SDK_DISABLE_SENSITIVE_TELEMETRY_ATTRIBUTES=true
```

This setting also removes the token counts from the SDK's chat spans. It does not hide the names of collections and documents on the spans of the SDK's collections client (checked with `xai-sdk` 1.21.0).

If you use Pydantic AI, its own spans already record each model call and its token counts. Turn the SDK's spans off instead, so that each call appears once:

```bash
export XAI_SDK_DISABLE_TRACING=true
```

The SDK reads `XAI_SDK_DISABLE_TRACING` when `xai_sdk` is imported. If you set it later, it has no effect and gives no error.

## LangChain and LangGraph

To turn off prompt and response capture for [LangChain](../integrations/llms/langchain.md) or [LangGraph](../integrations/llms/langgraph.md) with the `LANGSMITH_*` variables, set `LANGSMITH_HIDE_INPUTS=true` and `LANGSMITH_HIDE_OUTPUTS=true` before you import `langchain` or `langgraph`:

```bash
LANGSMITH_HIDE_INPUTS=true
LANGSMITH_HIDE_OUTPUTS=true
```

LangSmith then sends each chain, model, and tool span with empty inputs and outputs.

## OpenInference instrumentors

To turn off prompt and response capture for an OpenInference instrumentor, pass `config=TraceConfig(hide_inputs=True, hide_outputs=True)` to its `instrument()` call. This applies to `AgnoInstrumentor` ([Agno](../integrations/llms/agno.md)), `CrewAIInstrumentor` ([CrewAI](../integrations/llms/crewai.md)), `SmolagentsInstrumentor` ([smolagents](../integrations/llms/smolagents.md)), and `LangChainInstrumentor` ([LangChain](../integrations/llms/langchain.md#show-your-agents-on-the-agents-page)).

If you instrument LangChain with OpenInference instead of the LangSmith export, use this setting.

```python skip-run="true" skip-reason="external-connection"
from openinference.instrumentation import TraceConfig
from openinference.instrumentation.langchain import LangChainInstrumentor

import logfire

logfire.configure()
LangChainInstrumentor().instrument(config=TraceConfig(hide_inputs=True, hide_outputs=True))
```

## LlamaIndex

To turn off prompt and response capture for [LlamaIndex](../integrations/llms/llamaindex.md) with `LlamaIndexInstrumentor`, set the environment variable `TRACELOOP_TRACE_CONTENT=false` before your application starts:

```bash
TRACELOOP_TRACE_CONTENT=false
```

This setting hides prompts, responses, and tool results. It does not hide tool arguments. When an agent calls a tool, the agent span still records the arguments in the `tool.arguments` attribute (checked with `opentelemetry-instrumentation-llamaindex` 0.63.1). If your tools can receive sensitive values, this setting is not sufficient on its own.

## Verify it worked

Run your application once with test data that is safe to send. If your application uses tools, include a tool call. Open the **Live** view in your project and click an AI span, such as a model, agent, chain, or tool span. The span shows its duration, and its input and output content are empty.

Do this check before you send real data. A setting that is misspelled, or set after the library is imported, has no effect and gives no error.

## What these settings do not remove

- **Model parameters.** Values that you pass when you create the model can still appear as span attributes.
- **Span metadata and tags** that your code adds.
- **Your own spans and logs.** A `logfire.info()` call that includes a prompt still sends it.
- **Exception messages.** An error that quotes the input still sends that text.
- **Model instrumentation that you add separately.** `logfire.instrument_openai()` and `logfire.instrument_anthropic()` record the full conversation, and they have no setting to turn that off. If prompts and responses must stay out of Logfire, do not add them next to the instrumentation for your framework.

Use [scrubbing](scrubbing.md) for values that can appear in these places.

## Next steps

- [Scrub sensitive data](scrubbing.md): redact passwords, tokens, and other values by pattern.
- [Delete data that already reached Logfire](data-deletion.md): remove content that you sent before you changed these settings.
