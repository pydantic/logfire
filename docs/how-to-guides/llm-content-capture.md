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

## LangChain and LangGraph

To turn off prompt and response capture for [LangChain](../integrations/llms/langchain.md) or [LangGraph](../integrations/llms/langgraph.md) with the `LANGSMITH_*` variables, set `LANGSMITH_HIDE_INPUTS=true` and `LANGSMITH_HIDE_OUTPUTS=true` before you import `langchain` or `langgraph`:

```bash
LANGSMITH_HIDE_INPUTS=true
LANGSMITH_HIDE_OUTPUTS=true
```

LangSmith then sends each chain, model, and tool span with empty inputs and outputs.

## OpenInference instrumentors

To turn off prompt and response capture for an OpenInference instrumentor, pass `config=TraceConfig(hide_inputs=True, hide_outputs=True)` to its `instrument()` call. This applies to `AgnoInstrumentor` ([Agno](../integrations/llms/agno.md)), `CrewAIInstrumentor` ([CrewAI](../integrations/llms/crewai.md)), `SmolagentsInstrumentor` ([smolagents](../integrations/llms/smolagents.md)), and `LangChainInstrumentor` ([LangChain](../integrations/llms/langchain.md#show-your-agents-on-the-agents-page)).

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

## Verify it worked

Run your application once with test data that is safe to send. Open the **Live** view in your project and click a model call span. The span shows its duration, and the prompt and the response are empty.

Do this check before you send real data. A setting that is misspelled, or set after the library is imported, has no effect and gives no error.

## What these settings do not remove

- **Model parameters.** Values that you pass when you create the model can still appear as span attributes.
- **Span metadata and tags** that your code adds.
- **Your own spans and logs.** A `logfire.info()` call that includes a prompt still sends it.
- **Exception messages.** An error that quotes the input still sends that text.

Use [scrubbing](scrubbing.md) for values that can appear in these places.

## Next steps

- [Scrub sensitive data](scrubbing.md): redact passwords, tokens, and other values by pattern.
- [Delete data that already reached Logfire](data-deletion.md): remove content that you sent before you changed these settings.
