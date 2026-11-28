from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

MAX_QUERY_MESSAGE_LENGTH = 80


def message_from_db_statement(attributes: Mapping[str, Any], message: str | None, span_name: str) -> str | None:
    """Try to construct a useful span message from OTel db statement.

    Returns: A new string to use as span message or None to keep the original message.
    """
    # `db.query.text` and `db.namespace` are the stable semantic convention names
    # for `db.statement` and `db.name`, e.g. with `OTEL_SEMCONV_STABILITY_OPT_IN=database`.
    db_statement = attributes.get('db.statement', attributes.get('db.query.text'))
    if not isinstance(db_statement, str):
        # covers `None` and anything any other unexpected type
        return None

    if message is not None and message != span_name:
        # if the message attribute is set and is different from the span name
        # return None and thereby use the message attribute
        return None

    db_statement = db_statement.strip()
    if db_statement.startswith(('{', '[')):
        # A JSON query body, e.g. from Elasticsearch's native instrumentation, not SQL.
        return None
    if isinstance(message, str):
        db_name = attributes.get('db.name', attributes.get('db.namespace'))
        if db_name and isinstance(db_name, str) and message.endswith(db_name):
            operation = message[: -len(db_name) - 1]
        else:
            operation = message
        if operation not in db_statement:
            # operation is not in the db_statement, message is custom so avoid custom behavior
            return None
        if not re.fullmatch(r'\S+', operation):
            # operation is not a simple word, avoid custom behavior
            return None

    return summarize_query(db_statement)


# we don't use \S here since that includes "(" which is not valid in a table name
TABLE_RE = '[\\w."\'`-]+'
SELECT_RE = re.compile(rf'SELECT (.+?) FROM ({TABLE_RE})', flags=re.I | re.DOTALL)
# The subquery alias is found with a separate search because a single regex retries every later 'FROM (' when the
# alias is missing, which is quadratic in the length of the query.
SELECT_SUBQUERY_RE = re.compile(r'SELECT (.+?) FROM \(', flags=re.I | re.DOTALL)
SUBQUERY_ALIAS_RE = re.compile(rf'\) AS ({TABLE_RE})', flags=re.I)
INSERT_RE = re.compile(rf'INSERT INTO ({TABLE_RE}) (\(.+?\)) VALUES (\(.+?\))', flags=re.I)
AS_RE = re.compile(r'AS\b', flags=re.I)


def summarize_query(db_statement: str) -> str | None:
    """Summarize a database statement, specifically SQL queries.

    Args:
        db_statement: The database statement to summarize.

    Returns: A new string to use as span message or None to keep the original message.

    """
    db_statement = db_statement.strip()
    if len(db_statement) <= MAX_QUERY_MESSAGE_LENGTH:
        return db_statement

    # remove comments
    db_statement = re.sub(r'^[ \t]*--.*', '', db_statement, flags=re.MULTILINE)

    # collapse white spaces to a single space, warning - this can break/change string literals
    # but I think that's okay in this scenario
    db_statement = re.sub(r'\s+', ' ', db_statement).strip()
    if len(db_statement) <= MAX_QUERY_MESSAGE_LENGTH:
        return db_statement

    if (select_match := SELECT_SUBQUERY_RE.match(db_statement)) and (
        alias_match := SUBQUERY_ALIAS_RE.search(db_statement, select_match.end() + 1)  # the subquery can't be empty
    ):
        subquery = db_statement[select_match.end() - 1 : alias_match.start() + 1]
        return select(
            select_match.group(1),
            alias_match.group(1),
            match_end=alias_match.end(),
            db_statement=db_statement,
            sub_query=subquery,
        )
    elif select_match := SELECT_RE.match(db_statement):
        return select(*select_match.groups(), match_end=select_match.end(), db_statement=db_statement)
    elif cte_match := match_cte_select(db_statement):
        ctes, expr, table, match_end = cte_match
        return select(expr, table, match_end=match_end, db_statement=db_statement, ctes=ctes)
    elif insert_match := INSERT_RE.match(db_statement):
        table, columns, values = insert_match.groups()
        suffix = f' {truncate(columns, 25)} VALUES {truncate(values, 25)}'
        # the table gets whatever length is left over because this is the best identifier of the query
        table = truncate(table, MAX_QUERY_MESSAGE_LENGTH - len('INSERT INTO ') - len(suffix))
        return f'INSERT INTO {table}{suffix}'
    else:
        return fallback(db_statement)


def match_cte_select(s: str) -> tuple[str, str, str, int] | None:
    """Match a WITH ... SELECT ... FROM <table> query without matching inner CTE SELECTs."""
    if s[:5].upper() != 'WITH ':
        return None
    depth = 0
    quote: str | None = None
    for i in range(5, len(s)):
        char = s[i]
        if quote:
            if char == quote:
                quote = None
        elif char in '\'"`':
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')' and depth > 0:
            depth -= 1
            if depth == 0:
                rest_start = i + 1
                while rest_start < len(s) and s[rest_start] == ' ':
                    rest_start += 1
                if s[rest_start : rest_start + 1] == ',' or AS_RE.match(s, rest_start):
                    continue
                if select_match := SELECT_RE.match(s, rest_start):
                    expr, table = select_match.groups()
                    return s[5 : i + 1], expr, table, select_match.end()
                return None
    return None


def select(
    expr: str, table: str, *, match_end: int, db_statement: str, ctes: str | None = None, sub_query: str | None = None
) -> str:
    expr = truncate(expr, 20)

    if sub_query:
        summary = f'SELECT {expr} FROM {truncate(sub_query, 25)} AS {truncate(table, 15)}'
    else:
        # 25 for table because this is the best identifier of the query
        summary = f'SELECT {expr} FROM {truncate(table, 25)}'

    if ctes:
        # Only search outside parentheses so that aliases in CTE bodies aren't counted as CTEs,
        # and long literals in the bodies don't make the regex slow.
        cte_as = re.findall(rf'({TABLE_RE}) AS', outside_parentheses(ctes), flags=re.I)
        if len(cte_as) == 1:
            summary = f'WITH {truncate(cte_as[0], 10)} AS (…) {summary}'
        else:
            summary = f'WITH …[{len(cte_as)} CTEs] {summary}'

    joins = re.findall(rf'JOIN ({TABLE_RE})', db_statement[match_end:], flags=re.I)
    if len(joins) == 1:
        summary = f'{summary} JOIN {truncate(joins[0], 10)} ON …'
    elif joins:
        summary = f'{summary} …[{len(joins)} JOINs]'

    if re.search('WHERE', db_statement[match_end:], flags=re.I):
        summary = f'{summary} WHERE …'

    if limit := re.search(r'LIMIT (\d+)', db_statement[match_end:], flags=re.I):
        summary = f'{summary} LIMIT {limit.group(1)}'

    return truncate(summary, MAX_QUERY_MESSAGE_LENGTH)


def outside_parentheses(s: str) -> str:
    """Remove everything inside parentheses, including the parentheses themselves.

    Parentheses inside quoted strings or identifiers don't change the nesting depth.
    """
    result: list[str] = []
    depth = 0
    quote: str | None = None
    for char in s:
        if quote:
            if char == quote:
                quote = None
        elif char in '\'"`':
            quote = char
        elif char == '(':
            depth += 1
            continue
        elif char == ')':
            depth = max(depth - 1, 0)
            continue
        if depth == 0:
            result.append(char)
    return ''.join(result)


def truncate(s: str, length: int) -> str:
    if len(s) <= length:
        return s
    else:
        half_length = length // 2
        return f'{s[:half_length]}…{s[-half_length:]}'


FALLBACK_HALF = MAX_QUERY_MESSAGE_LENGTH // 2 - 2


def fallback(db_statement: str):
    return f'{db_statement[:FALLBACK_HALF]} … {db_statement[-FALLBACK_HALF:]}'
