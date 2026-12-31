---
title: Guide to Exporting Logfire Data via Web API
description: "Use the Logfire web API to query data via SQL. Export logs & metrics and retrieve data in JSON, CSV, or Apache Arrow format."
---
**Logfire** provides a web API for programmatically running arbitrary SQL queries against the data in your **Logfire** projects.
This API can be used to retrieve data for export, analysis, or integration with other tools, allowing you to use
your data in a variety of ways.

The API endpoint expects a POST request and is available at:

* `https://logfire-us.pydantic.dev/v2/query` for the US [region](../reference/data-regions.md).
* `https://logfire-eu.pydantic.dev/v2/query` for the EU [region](../reference/data-regions.md).

It requires a **read token** for authentication, which can be generated from the Logfire web interface and provide secure access to your data.

The API can return data in various formats, including JSON, Apache Arrow, and CSV, to suit your needs.
See [here](#additional-configuration) for more details about the available response formats.

!!! note "Query limits"
    On Logfire Cloud, Logfire limits the queries that each organization can send with read tokens. There is a limit on the number of queries that run at the same time, and a daily budget. The limits depend on your plan. When too many queries run at the same time, Logfire puts new queries in a queue. When a query waits too long, or when the daily budget is used, the API sends back `429 Too Many Requests` and a `Retry-After` header. The header gives the number of seconds to wait. See [Query limits](../reference/query-limits.md).

## How to Create a Read Token

If you've set up Logfire following the [getting started guide](../index.md), you can generate read tokens either from
the Logfire web interface or via the CLI.

### Via Web Interface

To create a read token using the web interface:

1. Open the **Logfire** web interface at [logfire.pydantic.dev](https://logfire.pydantic.dev).
2. Select your project from the **Projects** section on the left-hand side of the page.
3. Select **Project settings** in the left sidebar.
4. Select **Security & access**, then the **Read tokens** tab.
5. Click on the **New read token** button.

After creating the read token, you'll see a dialog with the token value.
**Copy this value and store it securely, it will not be shown again.**

### Via CLI

You can also create read tokens programmatically using the Logfire CLI:

```bash
uvx logfire-cli token read
```

If you are not signed in, first run `uvx logfire-cli auth`. Run `uvx logfire-cli init` from your
application's directory to connect it to the project, then create the read token there.
The command prints the token once to stdout. Store it securely and keep it out of logs, commits, issues, and chats.

## Using the Read Clients

While you can [make direct HTTP requests](#making-direct-http-requests) to Logfire's querying API,
we provide Python clients to simplify the process of interacting with the API from Python.

Logfire provides both synchronous and asynchronous clients.
To use these clients, you can import them from the `query_client` module:

```python skip="true" skip-reason="incomplete"
from logfire.query_client import AsyncLogfireQueryClient, LogfireQueryClient
```

!!! note "Additional required dependencies"

    To use the query clients provided in `logfire.query_client`, you need to install [`httpx`](https://pypi.org/project/httpx/).

    If you want to retrieve Arrow-format responses, you will also need to install [`pyarrow`](https://pypi.org/project/pyarrow/).

### Client Usage Examples

The [`AsyncLogfireQueryClient`][logfire.query_client.AsyncLogfireQueryClient] allows for asynchronous interaction with
the Logfire API. If blocking I/O is acceptable and you want to avoid the complexities of asynchronous programming,
you can use the plain [`LogfireQueryClient`][logfire.query_client.LogfireQueryClient].

Here's an example of how to use these clients:

=== "Async"

    ```python skip-run="true" skip-reason="external-connection"
    from datetime import UTC, datetime, timedelta
    from io import StringIO

    import polars as pl

    from logfire.query_client import AsyncLogfireQueryClient


    async def main():
        query = """
        SELECT start_timestamp
        FROM records
        LIMIT 1
        """
        min_timestamp = datetime.now(tz=UTC) - timedelta(hours=2)

        async with AsyncLogfireQueryClient(read_token='<your_read_token>') as client:
            # Load data as JSON
            json_rows = await client.query_json_rows(sql=query, min_timestamp=min_timestamp)
            print(json_rows)
            """
            {
                "columns": [{'name': 'start_timestamp', 'datatype': {'Timestamp': ['Microsecond', 'UTC']}, 'nullable': False}],
                "rows":  [{'start_timestamp': '2026-05-27T13:16:36.517321Z'}]
            }
            """

            # Retrieve data in arrow format, and load into a polars DataFrame
            # Note that JSON columns such as `attributes` will be returned as
            # JSON-serialized strings
            df_from_arrow = pl.from_arrow(await client.query_arrow(sql=query, min_timestamp=min_timestamp))
            print(df_from_arrow)

            # Retrieve data in CSV format, and load into a polars DataFrame
            # Note that JSON columns such as `attributes` will be returned as
            # JSON-serialized strings
            df_from_csv = pl.read_csv(StringIO(await client.query_csv(sql=query, min_timestamp=min_timestamp)))
            print(df_from_csv)

            # Get read token info
            read_token_info = await client.info()
            print(read_token_info)


    if __name__ == '__main__':
        import asyncio

        asyncio.run(main())
    ```

=== "Sync"

    ```python skip-run="true" skip-reason="external-connection"
    from datetime import UTC, datetime, timedelta
    from io import StringIO

    import polars as pl

    from logfire.query_client import LogfireQueryClient


    def main():
        query = """
        SELECT start_timestamp
        FROM records
        LIMIT 1
        """
        min_timestamp = datetime.now(tz=UTC) - timedelta(hours=2)

        with LogfireQueryClient(read_token='<your_read_token>') as client:
            # Load data as JSON
            json_rows = client.query_json_rows(sql=query, min_timestamp=min_timestamp)
            print(json_rows)
            """
            {
              "columns": [{'name': 'start_timestamp', 'datatype': {'Timestamp': ['Microsecond', 'UTC']}, 'nullable': False}],
              "rows":  [{'start_timestamp': '2026-05-27T13:16:36.517321Z'}]
            }
            """

            # Retrieve data in arrow format, and load into a polars DataFrame
            # Note that JSON columns such as `attributes` will be returned as
            # JSON-serialized strings
            df_from_arrow = pl.from_arrow(client.query_arrow(sql=query, min_timestamp=min_timestamp))
            print(df_from_arrow)

            # Retrieve data in CSV format, and load into a polars DataFrame
            # Note that JSON columns such as `attributes` will be returned as
            # JSON-serialized strings
            df_from_csv = pl.read_csv(StringIO(client.query_csv(sql=query, min_timestamp=min_timestamp)))
            print(df_from_csv)

            # Get read token info
            read_token_info = client.info()
            print(read_token_info)


    if __name__ == '__main__':
        main()
    ```

## Export more than 10,000 records

Use `iter_records()` to download records across multiple requests without collecting the
whole result in memory. It returns all columns from the `records` table and fetches the
next page only when you finish consuming the current one.

Choose a fixed historical time window whose records have finished arriving and changing.
Pagination does not create a database snapshot. Records that arrive late or change while
you iterate can be missed, even with a fixed end time. This method is not a live data feed.

Set `LOGFIRE_READ_TOKEN` to a token from **Project → Settings → Read tokens**, then run:

```python skip-run="true" skip-reason="external-connection"
import json
import os
from datetime import UTC, datetime, timedelta

from logfire.query_client import LogfireQueryClient

# Replace these bounds with a completed historical period for your project.
end = datetime(2026, 1, 2, tzinfo=UTC)
start = end - timedelta(days=1)

with LogfireQueryClient(read_token=os.environ['LOGFIRE_READ_TOKEN']) as client:
    with open('records.jsonl', 'w') as output:
        count = 0
        for record in client.iter_records(
            min_timestamp=start,
            max_timestamp=end,
            page_size=1000,
            where="service_name = 'my-service'",
        ):
            output.write(json.dumps(record) + '\n')
            count += 1
        print(f'Wrote {count} records to records.jsonl')
```

`AsyncLogfireQueryClient` provides the same method: use `async with` for the client and
`async for record in client.iter_records(...)` for iteration.

Records are ordered by `start_timestamp`, `trace_id`, `span_id`, and `kind`. The iterator
uses the last record's values as a cursor (the position at which the next page starts),
so records with the same timestamp can span several pages. `page_size` controls each
request, not the total number of records. It accepts values from 1 to 10,000.

The optional `where` argument is a SQL condition without the `WHERE` keyword. Supply
trusted SQL, as with `query_json_rows`; do not interpolate unescaped user input.
`environment` works as it does for the other query methods.

### Verify the export

The script prints the number of records written. Check it against `SELECT count(*) FROM
records WHERE service_name = 'my-service'` using `query_json_rows` with the same time bounds
and environment. The counts should match while the underlying records remain unchanged.

### Troubleshoot incomplete exports

- **The counts differ:** check that records are no longer arriving or changing within the
  window, then repeat the export with identical filters and bounds.
- **A request fails partway through:** the iterator raises the query or network error;
  it does not silently return a successful partial export. Restart the export once the
  cause is resolved. Earlier records may already have been written to your output.
- **The API returns `429 Too Many Requests`:** each page counts as a query. See
  [query limits](../reference/query-limits.md) and respect the error's `retry_after` value.

## DB API 2.0 Interface

Logfire also provides a [PEP 249](https://peps.python.org/pep-0249/) (DB API 2.0) compatible interface via
`logfire.db_api`. This makes Logfire query data work out of the box with any tool that supports standard
Python database connections, including [pandas](https://pandas.pydata.org/docs/reference/api/pandas.read_sql.html),
[marimo SQL cells](https://docs.marimo.io/guides/working_with_data/sql/), and Jupyter `%%sql` magic.

### Basic Usage

```python skip-run="true" skip-reason="external-connection"
import logfire.db_api

conn = logfire.db_api.connect(read_token='<your_read_token>')
cursor = conn.cursor()
cursor.execute('SELECT start_timestamp, message FROM records LIMIT 10')
rows = cursor.fetchall()
print(rows)
conn.close()
```

The connection can also be used as a context manager:

```python skip-run="true" skip-reason="external-connection"
import logfire.db_api

with logfire.db_api.connect(read_token='<your_read_token>') as conn:
    cursor = conn.cursor()
    cursor.execute('SELECT start_timestamp, message FROM records LIMIT 10')
    print(cursor.fetchall())
```

### Using with pandas

```python skip-run="true" skip-reason="external-connection"
import pandas as pd

import logfire.db_api

conn = logfire.db_api.connect(read_token='<your_read_token>')
df = pd.read_sql('SELECT start_timestamp, message FROM records LIMIT 100', conn)
print(df)
conn.close()
```

!!! note "pandas warning about non-SQLAlchemy connections"

    You may see a warning from pandas:

    > `UserWarning: pandas only supports SQLAlchemy connectable (engine/connection) or database string URI or sqlite3 DBAPI2 connection. Other DBAPI2 objects are not tested. Please consider using SQLAlchemy.`

    This is safe to ignore. pandas uses the standard DB API 2.0 cursor interface under the hood and
    it works correctly with `logfire.db_api`. The warning just means pandas hasn't explicitly tested
    third-party DB API connections. If you do run into any issues, please
    [open an issue](https://github.com/pydantic/logfire/issues).

### Using with marimo

In a [marimo](https://marimo.io/) notebook, you can register the connection and then use SQL cells directly:

```python skip-run="true" skip-reason="incomplete"
import logfire.db_api

conn = logfire.db_api.connect(read_token='<your_read_token>')
# Register connection with marimo; now you can use SQL cells with the "logfire" connection
```

### Parameters

The DB API module supports `pyformat`-style parameters (`%(name)s` placeholders):

```python skip-run="true" skip-reason="external-connection"
import logfire.db_api

with logfire.db_api.connect(read_token='<your_read_token>') as conn:
    cursor = conn.cursor()
    cursor.execute(
        'SELECT message FROM records WHERE service_name = %(service)s LIMIT 10',
        {'service': 'my-app'},
    )
    print(cursor.fetchall())
```

### Row Limits

By default, the DB API module requests up to 10,000 rows per query.
If the number of returned rows equals the limit, a warning is emitted suggesting you add explicit
`LIMIT`/`OFFSET` clauses to your SQL. You can customize the default limit:

```python skip-run="true" skip-reason="external-connection"
import logfire.db_api

# Set a lower default limit
conn = logfire.db_api.connect(read_token='<your_read_token>', limit=1000)

# Or override per-cursor
cursor = conn.cursor()
cursor.limit = 500
```

### Timestamp Filtering

By default, the DB API module only queries data from the **last 24 hours**. This keeps queries fast and avoids
accidentally scanning large amounts of data. If you need to query older data, set `min_timestamp` explicitly:

```python skip-run="true" skip-reason="external-connection"
from datetime import timedelta

import logfire.db_api

# Query the last 7 days
conn = logfire.db_api.connect(read_token='<your_read_token>', min_timestamp=timedelta(days=7))
```

You can also override the timestamp filter per-cursor:

```python skip-run="true" skip-reason="external-connection"
from datetime import UTC, datetime, timedelta

import logfire.db_api

conn = logfire.db_api.connect(read_token='<your_read_token>')
cursor = conn.cursor()
cursor.min_timestamp = datetime.now(UTC) - timedelta(days=14)
cursor.execute('SELECT start_timestamp, message FROM records LIMIT 10')
```

## Making Direct HTTP Requests

If you prefer not to use the provided clients, you can make direct HTTP requests to the Logfire API using any HTTP
client library, such as [`requests`](https://pypi.org/project/requests/) in Python. Below are the general steps and an example to guide you:

### General Steps to Make a Direct HTTP Request

1. **Set the Endpoint URL**: The base URL for the Logfire API is `https://logfire-us.pydantic.dev` for accounts in the US region, and `https://logfire-eu.pydantic.dev` for accounts in the EU region.

2. **Add Authentication**: Include the read token in your request headers to authenticate.
   The header key should be `Authorization` with the value `Bearer <your_read_token_here>`.

3. **Define the SQL Query**: Write the SQL query you want to execute.

4. **Send the Request**: Use an HTTP POST request to the `/v2/query` endpoint with the SQL query in the JSON request body.

**Note:** You can provide additional body parameters to control the behavior of your requests.
You can also use the `Accept` header to specify the desired format for the response data (JSON, Arrow, or CSV).

### Example: Using Python `requests` Library

```python skip-run="true" skip-reason="external-connection"
from datetime import UTC, datetime, timedelta

import requests

# Define the base URL and your read token
base_url = 'https://logfire-us.pydantic.dev'  # or 'https://logfire-eu.pydantic.dev' for EU accounts
read_token = '<your_read_token_here>'

# Set the headers for authentication
headers = {'Authorization': f'Bearer {read_token}'}

# Define your SQL query
query = """
SELECT start_timestamp
FROM records
LIMIT 1
"""

# Prepare the body for the POST request
min_timestamp = datetime.now(tz=UTC) - timedelta(hours=2)
body = {'sql': query, 'min_timestamp': min_timestamp.isoformat()}

# Send the POST request to the Logfire API
response = requests.post(f'{base_url}/v2/query', json=body, headers=headers)

# Check the response status
if response.status_code == 200:
    print('Query Successful!')
    print(response.json())
else:
    print(f'Failed to execute query. Status code: {response.status_code}')
    print(response.text)
```

### Additional Configuration

The Logfire API supports various response formats and body parameters to give you flexibility in how you retrieve your data:

- **Response Format**: Use the `Accept` header to specify the response format. Supported values include:
    - `application/json`: Returns the data in JSON format, with two entries:
      - `schema`: Information about the result schema. This is an object with a `fields` entry, listing column details including the name,
      datatype and whether the column is nullable (e.g. `{"schema": {"fields": [{"name": "service_name", "data_type":  "Utf8", "nullable": false}]}}`).
      - `data`: The list of rows matching the query (e.g. `[{"service_name": "backend"}]`).
    - `application/x-ndjson`: Returns the data in NDJSON format, in a streaming fashion (see format of messages below).
    - `application/vnd.apache.arrow.stream`: Returns the data in Apache Arrow format, suitable for high-performance data processing.
    - `text/csv`: Returns the data in CSV format, which is easy to use with many data tools.
    - If no `Accept` header is provided, the default response format is JSON.
- **Body Parameters**:
    - **`sql`**: The SQL query to execute. This parameter is required.
    - **`min_timestamp`**: An ISO-format timestamp to filter records with `start_timestamp` greater than this value for the `records` table
      or `recorded_timestamp` greater than this value for the `metrics` table. The same filtering can also be done manually within the query itself.
      This parameter is required.
    - **`max_timestamp`**: Similar to `min_timestamp`, but serves as an upper bound for filtering `start_timestamp` in the `records` table or `recorded_timestamp` in the `metrics` table. The same filtering can also be done manually within the query itself.
    - **`limit`**: An optional parameter to limit the number of rows returned by the query. If not specified, **the default limit is 100**. The maximum allowed value is 10,000.
    - **`timezone`**: Deprecated. The API ignores this parameter and runs every query in UTC. See [Query in a local time zone](#query-in-a-local-time-zone).
    - **`deployment_environment`**: Restrict rows to one or more [environments](environments.md). Accepts a list of environment name strings (the Python client's `environment` argument also accepts a single string). To only match rows where no environment is set, use the empty string (`""`).
    - **`explain`**: Whether to explain the query or not.

All body parameters besides `sql` and `min_timestamp` are optional and can be used in any combination to tailor the API response to your needs.

### Query in a local time zone

Every query runs in UTC (Coordinated Universal Time), so timestamps come back in UTC and a day starts at midnight UTC.
To work in another time zone, convert the timestamp in the SQL with `AT TIME ZONE` and a time zone name such as `Europe/Paris`.
For example, this query counts records per day in Paris:

```sql
SELECT
    date_trunc('day', start_timestamp AT TIME ZONE 'Europe/Paris') AS day,
    count(*) AS records
FROM records
GROUP BY date_trunc('day', start_timestamp AT TIME ZONE 'Europe/Paris')
ORDER BY day
```

The converted timestamps are local times without a UTC offset, such as `2026-07-01T00:00:00`.

The `timezone` argument of the Python query clients is deprecated and has no effect. The clients emit a `DeprecationWarning` when you set it.

### NDJSON Response Format

When you request the `application/x-ndjson` response format, the response body is streamed as
[newline-delimited JSON](https://github.com/ndjson/ndjson-spec): each line is a self-contained JSON object
terminated by a newline (`\n`). Every object has a `type` field that identifies the kind of message, allowing
you to process results incrementally as they arrive rather than waiting for the full response.

The following message types may be emitted:

#### `schema`

Describes the columns of the result set. It is emitted before any data rows.

| Field    | Type   | Description                                                                                                              |
| -------- | ------ | ------------------------------------------------------------------------------------------------------------------------ |
| `type`   | string | Always `"schema"`.                                                                                                       |
| `schema` | object | The result schema. Has a `fields` entry listing each column's `name`, `data_type`, and whether it is `nullable`. |

```json
{"type": "schema", "schema": {"fields": [{"name": "service_name", "data_type": "Utf8", "nullable": false}]}}
```

#### `explain`

Emitted only when the `explain` body parameter is set to `true`. Carries the query plans.

| Field           | Type   | Description                              |
| --------------- | ------ | ---------------------------------------- |
| `type`          | string | Always `"explain"`.                      |
| `logical_plan`  | any    | The logical query plan.                  |
| `physical_plan` | any    | The physical query plan.                 |

#### `data`

Carries a batch of result rows. Multiple `data` messages may be emitted for a single query, each containing a
chunk of the overall result.

| Field  | Type             | Description                                                               |
| ------ | ---------------- | ------------------------------------------------------------------------- |
| `type` | string           | Always `"data"`.                                                          |
| `rows` | array of objects | A batch of result rows, where each row maps column names to their values. |

```json
{"type": "data", "rows": [{"service_name": "backend"}, {"service_name": "frontend"}]}
```

#### `progress`

Reports how far a running query has got. Zero or more `progress` messages may be emitted after the `schema` and
`explain` messages and before `end`, including between `data` messages. You can ignore them.

| Field             | Type    | Description                                                                              |
| ----------------- | ------- | ---------------------------------------------------------------------------------------- |
| `type`            | string  | Always `"progress"`.                                                                     |
| `bytes_processed` | integer | The number of bytes the query has processed so far.                                      |
| `total_bytes`     | integer | The number of bytes the query plans to process. `0` means that the total is not known.   |
| `elapsed_ms`      | integer | The time since the query started, in milliseconds.                                       |
| `max_duration_ms` | integer | The longest time the query is allowed to run, in milliseconds.                           |

```json
{"type": "progress", "bytes_processed": 1048576, "total_bytes": 8388608, "elapsed_ms": 6000, "max_duration_ms": 60000}
```

#### `error`

Emitted if an error occurs while executing the query. An `end` message always follows an `error` message.

| Field     | Type   | Description                          |
| --------- | ------ | ------------------------------------ |
| `type`    | string | Always `"error"`.                    |
| `message` | string | A human-readable error description.  |

```json
{"type": "error", "message": "Invalid SQL: ..."}
```

#### `end`

The final message of every stream. After an `error` message, it closes the failed stream. Otherwise, it signals that all data has been sent.

| Field                        | Type    | Description                                                                            |
| ---------------------------- | ------- | -------------------------------------------------------------------------------------- |
| `type`                       | string  | Always `"end"`.                                                                        |
| `row_count`                  | integer | The total number of rows returned across all `data` messages.                          |
| `physical_plan_with_metrics` | any     | *(Optional)* The physical query plan annotated with execution metrics, when available. |

```json
{"type": "end", "row_count": 2}
```
