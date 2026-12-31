---
title: "Integrations: instrument the libraries you already use"
description: "Browse Logfire integrations for LLM clients, AI frameworks and platforms, web frameworks, databases, and more."
---
# Integrations

Instrument the libraries you already use (your web framework, database driver, HTTP client, LLM SDK) and their work shows up in Logfire automatically, as **spans** (one unit of work: a single operation, with a name, a start, and a duration) nested inside the request that triggered them. You don't add logging by hand; you turn on the integration once and get the **traces** (the full journey of one request, made of nested spans) for free.

Most integrations are a single `logfire.instrument_<package>()` call, made once after [`logfire.configure()`][logfire.configure]. For example, to instrument FastAPI and HTTPX:

```python
from fastapi import FastAPI

import logfire

app = FastAPI()

logfire.configure()
logfire.instrument_fastapi(app)
logfire.instrument_httpx()

# ... your application code here ...
```

Some platforms send OpenTelemetry data directly, without installing the Logfire SDK. See the setup guides for [OpenTelemetry eBPF Instrumentation](obi.md), [Codex](codex.md), [no-code platforms](no-code/index.md), and [OpenRouter Broadcast](llms/openrouter.md).

If a package you are using is not listed in this documentation, please let us know on our [Slack][slack]!

## Documented integrations

**Logfire** has documented integrations with many technologies, including:

- _LLM Clients and AI Frameworks_: Pydantic AI, OpenAI, Anthropic, OpenRouter, LangChain, LlamaIndex, Mirascope, LiteLLM, Magentic, Pixeltable ([grouped under AI](llms/index.md))
- _AI Agent Frameworks_ (Python, TypeScript, Go, Rust, .NET): CrewAI, AutoGen, Google ADK, smolagents, Strands, Agno, Haystack, Semantic Kernel, Vercel AI SDK, Mastra, Rig, and more. See [Agent Frameworks](agent-frameworks/index.md).
- _No-code AI and workflow platforms_: Dify, Flowise, Goose, Langflow, LobeChat, n8n, and Open WebUI ([setup guides](no-code/index.md))
- _Web Frameworks_: FastAPI, Django, Flask, Starlette, AIOHTTP, ASGI, WSGI
- _Database Clients_: Psycopg, SQLAlchemy, Asyncpg, PyMongo, MySQL, SQLite3, Redis, BigQuery, Elasticsearch, Snowflake
- _HTTP Clients_: HTTPX, HTTPX2, Requests, urllib3, AIOHTTP
- _Task Queues and Schedulers_: Airflow, FastStream, Celery
- _Logging Libraries_: Standard Library Logging, Loguru, Structlog
- _Testing_: Pytest
- _Sandboxed code execution_: Pydantic Monty
- and more, such as Stripe, AWS Lambda, asyncio, and system metrics.

The below table lists these integrations and any corresponding `logfire.instrument_<package>()` calls:

| Package                                   | Type                    | Logfire Instrument Call / Notes                                                                                                                                        |
| ----------------------------------------- | ----------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [Pydantic Validation](pydantic.md)        | Data Validation         | [`logfire.instrument_pydantic()`][logfire.Logfire.instrument_pydantic]                                                                                                 |
| [Pydantic AI](llms/pydanticai.md)         | AI                      | [`logfire.instrument_pydantic_ai()`][logfire.Logfire.instrument_pydantic_ai]                                                                                           |
| [Pydantic Monty](monty.md)                | Sandboxed Code Execution | [`logfire.instrument_monty()`][logfire.Logfire.instrument_monty]                                                                                                      |
| [AIOHTTP](http-clients/aiohttp.md)        | HTTP Client             | [`logfire.instrument_aiohttp_client()`,][logfire.Logfire.instrument_aiohttp_client] [`logfire.instrument_aiohttp_server()`][logfire.Logfire.instrument_aiohttp_server] |
| [Airflow](event-streams/airflow.md)       | Task Scheduler          | N/A (built in, config needed)                                                                                                                                          |
| [Anthropic](llms/anthropic.md)            | AI                      | [`logfire.instrument_anthropic()`][logfire.Logfire.instrument_anthropic]                                                                                               |
| [Agno](llms/agno.md)                      | AI Agent Framework      | N/A (OpenInference instrumentor)                                                                                                                                       |
| [AutoGen](llms/autogen.md)                | AI Agent Framework      | [`logfire.instrument_openai()`][logfire.Logfire.instrument_openai] plus native OpenTelemetry                                                                           |
| [CrewAI](llms/crewai.md)                  | AI Agent Framework      | N/A (OpenInference instrumentor)                                                                                                                                       |
| [Google ADK](llms/google-adk.md)          | AI Agent Framework      | N/A (native OpenTelemetry support)                                                                                                                                     |
| [Haystack](llms/haystack.md)              | AI Framework            | N/A (native OpenTelemetry via `opentelemetry-haystack`)                                                                                                                |
| [Instructor](llms/instructor.md)          | AI                      | [`logfire.instrument_openai()`][logfire.Logfire.instrument_openai]                                                                                                     |
| [LangGraph](llms/langgraph.md)            | AI Agent Framework      | N/A (built-in OpenTelemetry support)                                                                                                                                   |
| [Letta](llms/letta.md)                    | AI Agent Framework      | N/A (OpenTelemetry Collector)                                                                                                                                          |
| [Semantic Kernel](llms/semantic-kernel.md) | AI Agent Framework     | N/A (native OpenTelemetry support)                                                                                                                                     |
| [smolagents](llms/smolagents.md)          | AI Agent Framework      | N/A (OpenInference instrumentor)                                                                                                                                       |
| [Strands Agents](llms/strands.md)         | AI Agent Framework      | N/A (native OpenTelemetry support)                                                                                                                                     |
| [ASGI](web-frameworks/asgi.md)            | Web Framework Interface | [`logfire.instrument_asgi()`][logfire.Logfire.instrument_asgi]                                                                                                         |
| [Asyncio](asyncio.md)                    | Async Runtime           | [`logfire.instrument_asyncio()`][logfire.Logfire.instrument_asyncio]                                                                                                   |
| [AWS Lambda](aws-lambda.md)               | Cloud Function          | [`logfire.instrument_aws_lambda()`][logfire.Logfire.instrument_aws_lambda]                                                                                             |
| [Asyncpg](databases/asyncpg.md)           | Database                | [`logfire.instrument_asyncpg()`][logfire.Logfire.instrument_asyncpg]                                                                                                   |
| [BigQuery](databases/bigquery.md)         | Database                | N/A (built in, no config needed)                                                                                                                                       |
| [Boto3](boto3.md)                         | AWS API Client          | [`logfire.instrument_botocore()`][logfire.Logfire.instrument_botocore]                                                                                                 |
| [Celery](event-streams/celery.md)         | Task Queue              | [`logfire.instrument_celery()`][logfire.Logfire.instrument_celery]                                                                                                     |
| [Django](web-frameworks/django.md)        | Web Framework           | [`logfire.instrument_django()`][logfire.Logfire.instrument_django]                                                                                                     |
| [Elasticsearch](databases/elasticsearch.md) | Database              | N/A (native OpenTelemetry support in the client)                                                                                                                       |
| [FastAPI](web-frameworks/fastapi.md)      | Web Framework           | [`logfire.instrument_fastapi()`][logfire.Logfire.instrument_fastapi]                                                                                                   |
| [FastStream](event-streams/faststream.md) | Task Queue              | N/A (built in, config needed)                                                                                                                                          |
| [Flask](web-frameworks/flask.md)          | Web Framework           | [`logfire.instrument_flask()`][logfire.Logfire.instrument_flask]                                                                                                       |
| [HTTPX](http-clients/httpx.md)            | HTTP Client             | [`logfire.instrument_httpx()`][logfire.Logfire.instrument_httpx]                                                                                                       |
| [HTTPX2](http-clients/httpx2.md)          | HTTP Client             | [`logfire.instrument_httpx()`][logfire.Logfire.instrument_httpx]                                                                                                       |
| [LangChain](llms/langchain.md)            | AI Framework            | N/A (built-in OpenTelemetry support)                                                                                                                                   |
| [LlamaIndex](llms/llamaindex.md)          | AI Framework            | N/A (requires LlamaIndex OpenTelemetry package)                                                                                                                        |
| [LiteLLM](llms/litellm.md)                | AI Gateway              | N/A (requires LiteLLM callback setup)                                                                                                                                  |
| [Loguru](loguru.md)                       | Logging                 | See documentation                                                                                                                                                      |
| [Magentic](llms/magentic.md)              | AI Framework            | N/A (built-in Logfire support)                                                                                                                                         |
| [Mirascope](llms/mirascope.md)            | AI Framework            | N/A (use mirascope `@with_logfire` decorator)                                                                                                                          |
| [MySQL](databases/mysql.md)               | Database                | [`logfire.instrument_mysql()`][logfire.Logfire.instrument_mysql]                                                                                                       |
| [OpenAI](llms/openai.md)                  | AI                      | [`logfire.instrument_openai()`][logfire.Logfire.instrument_openai]                                                                                                     |
| [Pixeltable](llms/pixeltable.md)          | AI Framework            | N/A (native OpenTelemetry via `opentelemetry-instrumentation-pixeltable`)                                                                                              |
| [Psycopg](databases/psycopg.md)           | Database                | [`logfire.instrument_psycopg()`][logfire.Logfire.instrument_psycopg]                                                                                                   |
| [Pytest](pytest.md)                       | Testing                 | N/A (built-in plugin, use `pytest --logfire`)                                                                                                                          |
| [PyMongo](databases/pymongo.md)           | Database                | [`logfire.instrument_pymongo()`][logfire.Logfire.instrument_pymongo]                                                                                                   |
| [Redis](databases/redis.md)               | Database                | [`logfire.instrument_redis()`][logfire.Logfire.instrument_redis]                                                                                                       |
| [Requests](http-clients/requests.md)      | HTTP Client             | [`logfire.instrument_requests()`][logfire.Logfire.instrument_requests]                                                                                                 |
| [urllib3](http-clients/urllib3.md)        | HTTP Client             | [`logfire.instrument_urllib3()`][logfire.Logfire.instrument_urllib3]                                                                                                   |
| [SQLAlchemy](databases/sqlalchemy.md)     | Database                | [`logfire.instrument_sqlalchemy()`][logfire.Logfire.instrument_sqlalchemy]                                                                                             |
| [SQLite3](databases/sqlite3.md)           | Database                | [`logfire.instrument_sqlite3()`][logfire.Logfire.instrument_sqlite3]                                                                                                   |
| [Snowflake](databases/snowflake.md)       | Database                | [`logfire.instrument_snowflake()`][logfire.Logfire.instrument_snowflake]                                                                                               |
| [Standard Library Logging](logging.md)    | Logging                 | See documentation                                                                                                                                                      |
| [Starlette](web-frameworks/starlette.md)  | Web Framework           | [`logfire.instrument_starlette()`][logfire.Logfire.instrument_starlette]                                                                                               |
| [Litestar](web-frameworks/litestar.md)    | Web Framework           | [`logfire.instrument_litestar()`][logfire.Logfire.instrument_litestar]                                                                                                 |
| [Stripe](stripe.md)                       | Payment Gateway         | N/A (requires other instrumentations)                                                                                                                                  |
| [Structlog](structlog.md)                 | Logging                 | See documentation                                                                                                                                                      |
| [System Metrics](system-metrics.md)       | System Metrics          | [`logfire.instrument_system_metrics()`][logfire.Logfire.instrument_system_metrics]                                                                                     |
| [WSGI](web-frameworks/wsgi.md)            | Web Framework Interface | [`logfire.instrument_wsgi()`][logfire.Logfire.instrument_wsgi]                                                                                                         |

If you are using Logfire with a web application, we also recommend reviewing
our [Web Frameworks](web-frameworks/index.md)
documentation.

## OpenTelemetry Integrations

Since **Logfire** is [OpenTelemetry][opentelemetry] compatible, it can be used with any OpenTelemetry
instrumentation package. You can find the list of all OpenTelemetry instrumentation packages
[here](https://opentelemetry-python-contrib.readthedocs.io/en/latest/).

Many of the integrations documented in the previous section are based upon the OpenTelemetry instrumentation packages
with first-class support built into **Logfire**.

## Creating custom integrations

If you are a maintainer of a package and would like to create an integration for **Logfire**, you can do it!

We've created a shim package called `logfire-api`, which can be used to integrate your package with **Logfire**.

The idea of `logfire-api` is that it doesn't have any dependencies. It's a very small package that matches the API of **Logfire**.
We created it so that you can create an integration for **Logfire** without having to install **Logfire** itself.

You can use `logfire-api` as a lightweight dependency of your own package.
If `logfire` is installed, then `logfire-api` will use it. If not, it will use a no-op implementation.
This way users of your package can decide whether or not they want to install `logfire`, and you don't need to
check whether or not it's installed.

Here's how you can use `logfire-api`:

```python
import logfire_api as logfire

logfire.info('Hello, Logfire!')
```

!!! note
    You generally _don't_ want to call `logfire_api.configure()`, it's up to your users to call
    `logfire.configure()` if they want to use the integration.

All the **Logfire** API methods are available in `logfire-api`.

[slack]: https://pydantic.dev/docs/logfire/join-slack/
[opentelemetry]: https://opentelemetry.io/
