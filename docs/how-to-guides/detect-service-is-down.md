---
title: "Logfire: Detect Service Is Down - Status Monitoring"
description: Guide for creating alerts to notify you when a log message is not received for a certain amount of time to detect if a service is down.
---
For now, **Logfire** doesn't have a built-in way to detect if a service is down, in the sense that we don't ping
services via HTTP or any other protocol to check if they are up or down.

??? info "For now we don't have it, but..."
    If you would like to see this feature in **Logfire**, [let us know]!

    It's useful for us to understand the use cases and requirements for this feature.

However, you can create alerts to notify you when a log message is not received for a certain amount of time.
This can be used to detect if a service is down.

Let's say you have a [FastAPI application] that has a health check endpoint at `/health`.

```py
from fastapi import FastAPI

import logfire

logfire.configure(service_name='backend')
app = FastAPI()
logfire.instrument_fastapi(app)


@app.get('/health')
async def health():
    return {'status': 'ok'}
```

You probably have this endpoint because you have a mechanism that restarts the service if it's down.
In this case, you can use **Logfire** to send you an alert if the health check endpoint is not called
for a certain amount of time.

## Create the Alert

Go to [your alerts tab](https://logfire.pydantic.dev/-/redirect/latest-project/alerts/) and click on "New Alert".
Then add the following query to the alert:

```sql
SELECT
    CASE
        WHEN COUNT(*) = 0 THEN 'backend is down'
        ELSE 'backend is up'
    END AS message
FROM
    records
WHERE
    service_name = 'backend' and span_name = 'GET /health';
```


This query will return `backend is down` if the `/health` endpoint on the `'backend'` service is not called.

Under **When this alert fires**, we want to be notified as soon as possible. So set **Check every** to the shortest interval
that your plan allows, set **Look at rows from** to the same length of time, and set **Fire when** to **the query's results change**.
The shortest interval is 10 minutes on the Personal plan, 5 minutes on Team and Growth, and 1 minute on Enterprise.

Then you need to set up a channel to send this notification. On the Personal plan, this is an email to the members of your
organization. On the Team plan and above, it can also be a Slack channel or a webhook.
See [Plan limits](../guides/web-ui/alerts.md#plan-limits) in the alerts documentation.

[FastAPI application]: ../integrations/web-frameworks/fastapi.md
[let us know]: ../help.md
