from _typeshed import Incomplete
from datetime import datetime
from httpx import AsyncClient, Client, Response, Timeout
from httpx._client import BaseClient
from pyarrow import Table
from types import TracebackType
from typing import Any, Generic, Self, TypeVar, TypedDict

__all__ = ['QueryExecutionError', 'QueryRequestError', 'InfoRequestError', 'UnexpectedResponseError', 'QueryRateLimitedError', 'ReadTokenInfo', 'ColumnDetails', 'RowQueryResults', 'LogfireQueryClient', 'AsyncLogfireQueryClient']

class _ProblemDetailsMixin:
    """Additional details about an error response.

    The server sends an [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem detail body when the client
    asks for one. When the server sends a different body, `problem` is `None`, and the other attributes are
    `None` unless the response has a `Retry-After` header.
    """
    problem: dict[str, Any] | None
    problem_type: str | None
    retryable: bool | None
    retry_after: float | None

class QueryExecutionError(_ProblemDetailsMixin, RuntimeError):
    """Raised when the query execution fails on the server."""
class QueryRequestError(_ProblemDetailsMixin, RuntimeError):
    """Raised when the query request is invalid."""
class InfoRequestError(RuntimeError):
    """Raised when the request for read token info fails because of unavailable information."""
class UnexpectedResponseError(_ProblemDetailsMixin, RuntimeError):
    """Raised when the API responds with an unexpected status code, such as a `5xx` server error."""
class QueryRateLimitedError(UnexpectedResponseError):
    """Raised when the API responds with status code `429` because the request was rate limited.

    Use `retry_after` to find how long to wait before the next request.
    """

class ReadTokenInfo(TypedDict, total=False):
    """Information about the read token."""
    organization_name: str
    project_name: str

class ColumnDetails(TypedDict):
    """The details of a column in the row-oriented JSON-format query results."""
    name: str
    datatype: Any
    nullable: bool

class RowQueryResults(TypedDict):
    """The row-oriented results of a JSON-format query."""
    columns: list[ColumnDetails]
    rows: list[dict[str, Any]]
T = TypeVar('T', bound=BaseClient)

class _BaseLogfireQueryClient(Generic[T]):
    base_url: Incomplete
    read_token: Incomplete
    timeout: Incomplete
    client: T
    def __init__(self, base_url: str, read_token: str, timeout: Timeout, client: type[T], **client_kwargs: Any) -> None: ...
    def handle_response_errors(self, response: Response) -> None: ...

class LogfireQueryClient(_BaseLogfireQueryClient[Client]):
    """A synchronous client for querying Logfire data."""
    def __init__(self, read_token: str, base_url: str | None = None, timeout: Timeout = ..., **client_kwargs: Any) -> None: ...
    def __enter__(self) -> Self: ...
    def __exit__(self, exc_type: type[BaseException] | None = None, exc_value: BaseException | None = None, traceback: TracebackType | None = None) -> None: ...
    def info(self) -> ReadTokenInfo:
        """Get information about the read token."""
    def query_json_rows(self, sql: str, *, min_timestamp: datetime, max_timestamp: datetime | None = None, limit: int | None = None, timezone: str | None = None, environment: str | list[str] | None = None) -> RowQueryResults:
        """Query Logfire data and return the results as a row-oriented dictionary.

        Args:
            sql: The SQL `SELECT` query to execute.
            min_timestamp: The minimum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            max_timestamp: The maximum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            limit: The maximum number of rows to query. This value takes priority over the
                `LIMIT` clause in the `sql` query.
            timezone: Deprecated, has no effect. Queries always run in UTC. To get local times, use
                `AT TIME ZONE` in the `sql` query.
            environment: Restrict rows to the provided environment(s). To only query rows where no environment is set,
                use the empty string (`''`).

        Returns:
            A dictionary with two entries:
              * `columns`: A list of column details including the name, datatype and whether the column is nullable.
              * `rows`: The list of rows matching the query.
        """
    def query_arrow(self, sql: str, *, min_timestamp: datetime, max_timestamp: datetime | None = None, limit: int | None = None, timezone: str | None = None, environment: str | list[str] | None = None) -> Table:
        """Query Logfire data and return the results as a pyarrow Table.

        Note that pyarrow must be installed for this method to succeed.

        You can use `polars.from_arrow(result)` to convert the returned table to a polars DataFrame.

        Args:
            sql: The SQL `SELECT` query to execute.
            min_timestamp: The minimum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            max_timestamp: The maximum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            limit: The maximum number of rows to query. This value takes priority over the
                `LIMIT` clause in the `sql` query.
            timezone: Deprecated, has no effect. Queries always run in UTC. To get local times, use
                `AT TIME ZONE` in the `sql` query.
            environment: Restrict rows to the provided environment(s). To only query rows where no environment is set,
                use the empty string (`''`).
        """
    def query_csv(self, sql: str, *, min_timestamp: datetime, max_timestamp: datetime | None = None, limit: int | None = None, timezone: str | None = None, environment: str | list[str] | None = None) -> str:
        """Query Logfire data and return the results as a CSV-format string.

        Use `polars.read_csv(StringIO(result))` to convert the returned CSV to a polars DataFrame.

        Args:
            sql: The SQL `SELECT` query to execute.
            min_timestamp: The minimum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            max_timestamp: The maximum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            limit: The maximum number of rows to query. This value takes priority over the
                `LIMIT` clause in the `sql` query.
            timezone: Deprecated, has no effect. Queries always run in UTC. To get local times, use
                `AT TIME ZONE` in the `sql` query.
            environment: Restrict rows to the provided environment(s). To only query rows where no environment is set,
                use the empty string (`''`).
        """

class AsyncLogfireQueryClient(_BaseLogfireQueryClient[AsyncClient]):
    """An asynchronous client for querying Logfire data."""
    def __init__(self, read_token: str, base_url: str | None = None, timeout: Timeout = ..., **async_client_kwargs: Any) -> None: ...
    async def __aenter__(self) -> Self: ...
    async def __aexit__(self, exc_type: type[BaseException] | None = None, exc_value: BaseException | None = None, traceback: TracebackType | None = None) -> None: ...
    async def info(self) -> ReadTokenInfo:
        """Get information about the read token."""
    async def query_json_rows(self, sql: str, *, min_timestamp: datetime, max_timestamp: datetime | None = None, limit: int | None = None, timezone: str | None = None, environment: str | list[str] | None = None) -> RowQueryResults:
        """Query Logfire data and return the results as a row-oriented dictionary.

        Args:
            sql: The SQL `SELECT` query to execute.
            min_timestamp: The minimum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            max_timestamp: The maximum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            limit: The maximum number of rows to query. This value takes priority over the
                `LIMIT` clause in the `sql` query.
            timezone: Deprecated, has no effect. Queries always run in UTC. To get local times, use
                `AT TIME ZONE` in the `sql` query.
            environment: Restrict rows to the provided environment(s). To only query rows where no environment is set,
                use the empty string (`''`).

        Returns:
            A dictionary with two entries:
              * `columns`: A list of column details including the name, datatype and whether the column is nullable.
              * `rows`: The list of rows matching the query.
        """
    async def query_arrow(self, sql: str, *, min_timestamp: datetime, max_timestamp: datetime | None = None, limit: int | None = None, timezone: str | None = None, environment: str | list[str] | None = None) -> Table:
        """Query Logfire data and return the results as a pyarrow Table.

        Note that pyarrow must be installed for this method to succeed.

        You can use `polars.from_arrow(result)` to convert the returned table to a polars DataFrame.

        Args:
            sql: The SQL `SELECT` query to execute.
            min_timestamp: The minimum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            max_timestamp: The maximum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            limit: The maximum number of rows to query. This value takes priority over the
                `LIMIT` clause in the `sql` query.
            timezone: Deprecated, has no effect. Queries always run in UTC. To get local times, use
                `AT TIME ZONE` in the `sql` query.
            environment: Restrict rows to the provided environment(s). To only query rows where no environment is set,
                use the empty string (`''`).
        """
    async def query_csv(self, sql: str, *, min_timestamp: datetime, max_timestamp: datetime | None = None, limit: int | None = None, timezone: str | None = None, environment: str | list[str] | None = None) -> str:
        """Query Logfire data and return the results as a CSV-format string.

        Use `polars.read_csv(StringIO(result))` to convert the returned CSV to a polars DataFrame.

        Args:
            sql: The SQL `SELECT` query to execute.
            min_timestamp: The minimum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            max_timestamp: The maximum timestamp to use when querying data. If the provided
                [`datetime`][datetime.datetime] doesn't have a timezone set, it is assumed to
                be UTC.
            limit: The maximum number of rows to query. This value takes priority over the
                `LIMIT` clause in the `sql` query.
            timezone: Deprecated, has no effect. Queries always run in UTC. To get local times, use
                `AT TIME ZONE` in the `sql` query.
            environment: Restrict rows to the provided environment(s). To only query rows where no environment is set,
                use the empty string (`''`).
        """
