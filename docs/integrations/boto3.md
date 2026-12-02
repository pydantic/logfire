---
title: "Track AWS API calls from Boto3"
description: "Record Boto3 API calls as spans in Logfire, including the service, operation, duration, and errors."
integration: otel
---
# Boto3

See which Amazon Web Services (AWS) calls your application makes with [Boto3][boto3], how long they
take, and whether they fail. Each API call becomes a **span** (one operation with a start and a
duration), nested in the **trace** (the journey of a request) that triggered it.

## What you'll capture

- The AWS service and operation, such as `S3.ListBuckets`
- The region, duration, and errors for each API call
- Model and token-usage attributes for supported Amazon Bedrock model calls, plus input/output
  token measurements in the `gen_ai.client.token.usage` metric

!!! note "AWS request details are sent to Logfire"
    Operation names, resource identifiers, and error details can be recorded as span attributes and
    stored in Logfire. Use [scrubbing](../how-to-guides/scrubbing.md) to redact values that match its
    rules before they leave your application.

{{ before_you_start() }}

## Installation

Install `logfire` with the `botocore` extra:

{{ install_logfire(extras=['botocore']) }}

This extra installs the OpenTelemetry instrumentor, not Boto3 itself. If Boto3 isn't already a
project dependency, install it too:

```bash
uv add boto3
```

## Usage

Configure [AWS credentials][credentials] before running this example. For local development, you can
use an AWS CLI profile and select it with the `AWS_PROFILE` environment variable. In a deployed
application, use its AWS role.
The example needs permission to list S3 buckets and explicitly selects the `us-east-1` region.
Don't put AWS access keys in your source code.

Call [`logfire.instrument_botocore()`][logfire.Logfire.instrument_botocore] once, after
`logfire.configure()` and before making AWS API calls. Botocore is the library Boto3 uses to make
those calls, so the same integration covers both libraries.

```py title="main.py" hl_lines="5-6" skip-run="true" skip-reason="external-connection"
import boto3

import logfire

logfire.configure()
logfire.instrument_botocore()

s3 = boto3.client('s3', region_name='us-east-1')
response = s3.list_buckets()
print([bucket['Name'] for bucket in response['Buckets']])
```

Run it with `python main.py`.

## Verify it worked

Open [Live view](../guides/web-ui/live.md) and look for the `S3.ListBuckets` span. Expand it to see
the AWS service, operation, and region. A failed AWS API call records an error on its span and still
raises the original exception in your application.

## Amazon Bedrock

Choose the integration for the library your application uses:

- **Boto3 or Botocore:** use `logfire.instrument_botocore()` for calls through a
  `bedrock-runtime` client, as well as other AWS services such as S3. This instruments all
  synchronous Botocore clients in the process; it cannot be limited to a single client.
- **Anthropic SDK:** use [`logfire.instrument_anthropic(client)`](llms/anthropic.md#amazon-bedrock)
  with `anthropic.AnthropicBedrock` or `anthropic.AsyncAnthropicBedrock` for Claude model calls.
  These clients send their own HTTP requests; Botocore instrumentation does not trace them.
- **Pydantic AI:** use the [Pydantic AI integration](llms/pydanticai.md) to record agent runs,
  model calls, and tool calls, including agents using Bedrock models.

For supported Bedrock models and instrumentor versions, OpenTelemetry adds `gen_ai.*` attributes
to `Converse` and `InvokeModel` spans, including the model and input/output token counts. Enable
`instrument_botocore()` before using your `bedrock-runtime` client.

Bedrock message content is off by default. Set the environment variable
`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` to record prompts and responses as log
events through this Logfire instance. They can contain sensitive data. Review your
[scrubbing configuration](../how-to-guides/scrubbing.md) before sending them to a Logfire project.

## Troubleshooting

- **No AWS spans:** check that the `botocore` extra is installed in the environment running your app,
  and enable instrumentation before the first API call. Check that other Logfire spans reach Live
  view too, so you can distinguish an instrumentation problem from an export problem.
- **Credentials or permissions errors:** follow Boto3's [credentials guide][credentials] and check the
  AWS principal's permissions. Instrumentation doesn't grant access to AWS resources.
- **Upload or download spans lose their parent:** Boto3's `upload_file()` and `download_file()` use
  background threads. Install `opentelemetry-instrumentation-threading` with
  `uv add opentelemetry-instrumentation-threading`, then enable the [threading instrumentor][threading]
  before Botocore instrumentation:

  ```py
  from opentelemetry.instrumentation.threading import ThreadingInstrumentor

  import logfire

  logfire.configure()
  ThreadingInstrumentor().instrument()
  logfire.instrument_botocore()
  ```
- **Async clients aren't traced:** this integration covers synchronous Botocore clients. Aiobotocore
  has a separate instrumentor in the [same OpenTelemetry package][otel].

## Reference

[`instrument_botocore()`][logfire.Logfire.instrument_botocore] accepts the options below and additional
keyword arguments supported by the [OpenTelemetry instrumentor's API][otel-api].
Omitted options use upstream defaults, which may change between versions.

### Request and response hooks

Use `request_hook` or `response_hook` to add attributes to an AWS span. Both default to no hook.

- `request_hook(span, service_name, operation_name, api_params)` runs before the request.
  `span` is the OpenTelemetry span, `service_name` is a string such as `s3`,
  `operation_name` is a string such as `ListBuckets`, and `api_params` is the request parameter dictionary.
- `response_hook(span, service_name, operation_name, result)` runs after the request, including
  when it fails. `result` is the response dictionary, or `None` when no response is available.

Logfire logs exceptions raised by these hooks and allows the AWS call to continue.
Hook failures do not replace exceptions raised by the AWS call.

### Trace context propagation

Trace-context headers let another service connect its work to the caller's trace. See
[distributed tracing](../how-to-guides/distributed-tracing.md) for how Logfire connects work across services.
The `propagator` option controls how this integration writes those headers on outgoing AWS requests. The default is
`opentelemetry.propagators.aws.aws_xray_propagator.AwsXRayPropagator`, which writes the
`X-Amzn-Trace-Id` header understood by AWS services.

Advanced users can pass another OpenTelemetry `TextMapPropagator`. AWS services require the
X-Ray header to continue the trace, so replacing the default can prevent that connection.

The `distributed_tracing` option of `logfire.configure()` controls **incoming** context extraction.
It does not disable outgoing AWS trace headers, even when set to `False`. See
[unintentional distributed tracing](../how-to-guides/distributed-tracing.md#unintentional-distributed-tracing)
for when to accept incoming context.

[boto3]: https://docs.aws.amazon.com/boto3/latest/index.html
[credentials]: https://docs.aws.amazon.com/boto3/latest/guide/credentials.html
[otel]: https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/botocore/botocore.html
[otel-api]: https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/botocore/botocore.html#api
[threading]: https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/threading/threading.html
