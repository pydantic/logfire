import pytest
from inline_snapshot import snapshot

from logfire._internal.db_statement_summary import (
    MAX_QUERY_MESSAGE_LENGTH,
    message_from_db_statement,
    summarize_query,
    truncate,
)


def test_no_db_statement():
    assert message_from_db_statement({}, None, 'x') is None


def test_short_db_statement():
    assert message_from_db_statement({'db.statement': 'SELECT * FROM table'}, None, 'x') == 'SELECT * FROM table'


def test_message_same():
    assert (
        message_from_db_statement({'db.statement': 'SELECT * FROM table'}, 'SELECT', 'SELECT') == 'SELECT * FROM table'
    )


def test_message_different():
    assert message_from_db_statement({'db.statement': 'SELECT * FROM table'}, 'SELECT', 'x') is None


def test_message_not_in_db_statement():
    q = 'SELECT apple, banana, carrot, durian, egg, fig FROM table WHERE apple = 1'
    assert message_from_db_statement({'db.statement': q}, 'not in statement', 'not in statement') is None


def test_message_multiword():
    q = 'SELECT apple, banana, carrot, durian, egg, fig FROM table WHERE apple = 1'
    assert message_from_db_statement({'db.statement': q}, 'SELECT apple', 'SELECT apple') is None


def test_ok_after_clean():
    q = """
-- this is a long comment about the sql
SELECT apple, banana, carrot, durian, egg, fig FROM table
"""
    # insert_assert(message_from_db_statement({'db.statement': q}, None, 'x'))
    assert (
        message_from_db_statement({'db.statement': q}, None, 'x')
        == 'SELECT apple, banana, carrot, durian, egg, fig FROM table'
    )


def test_single_newlines_and_tabs():
    q = "SELECT id, name, email\nFROM users\nWHERE created_at > '2024-01-01'\tAND deleted_at IS NULL\nLIMIT 10"
    assert message_from_db_statement({'db.statement': q}, None, 'x') == snapshot(
        'SELECT id, name, email FROM users WHERE … LIMIT 10'
    )


def attrs(q: str):
    return {'db.statement': q, 'db.system': 'postgresql'}


def test_query_rewritten():
    q = 'SELECT apple, banana, carrot, durian, egg, fig FROM table WHERE apple = 1 and banana = 2'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ba…, egg, fig FROM table WHERE …'


def test_invalid_sql():
    q = 'SELECT apple, banana, carrot, durian, egg, fig FROM "table WHERE apple = 1 offset 12345678901234567890'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ba…, egg, fig FROM "table WHERE …'


def test_one_cte():
    q = 'WITH foobar AS (SELECT apple, banana, carrot, durian FROM table) SELECT * FROM foobar where x = 1'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH foobar AS (…) SELECT * FROM foobar WHERE …'


def test_one_cte_long():
    q = 'WITH foobar_foobar_foobar AS (SELECT apple, banana, carrot FROM table) SELECT * FROM foobar where x = 1'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH foob…oobar AS (…) SELECT * FROM foobar WHERE …'


def test_two_ctes():
    q = 'WITH foo AS (SELECT * FROM table), bar AS (SELECT apple, banana, carrot, durian FROM foo) SELECT * FROM bar'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH …[2 CTEs] SELECT * FROM bar'


def test_long_select():
    q = '\nSELECT apple, banana, carrot, durian, egg, fig, grape FROM table offset 12345678901234567890'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ba…fig, grape FROM table'


def test_from_subquery():
    q = 'select * from (select * from table) as sub where aaaaa_bbbb_cccccc=1 offset 12345678901234567890'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT * FROM (select * from table) AS sub WHERE …'


@pytest.mark.timeout(2)
def test_from_subqueries_without_as():
    # Without `AS` before the aliases, finding the subquery alias used to be quadratic in the length of the query.
    q = ' UNION ALL '.join(f'SELECT * FROM (SELECT * FROM t{i}) s{i}' for i in range(8_000))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == snapshot('SELECT * FROM (SELECT * FROM t0')


def test_from_quoted():
    q = 'select * from "foo.bar" as sub where aaaaa_bbbb_cccccc=1 offset 12345678901234567890'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT * FROM "foo.bar" WHERE …'


def test_from_long():
    q = 'select * from "aaaaa.bbbb.cccccc" as sub where aaaaa_bbbb_cccccc=1 offset 12345678901234567890'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT * FROM "aaaaa.bbbb.cccccc" WHERE …'


def test_one_join():
    q = '  SELECT apple, banana, carrot FROM table JOIN other ON table.id = other.id offset 12345678901234567890'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert (
        message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ba…na, carrot FROM table JOIN other ON …'
    )


def test_one_join_long():
    q = '  SELECT apple, banana, carrot FROM table JOIN other_other_other ON table.id = other_other_other.id'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert (
        message_from_db_statement(attrs(q), None, 'SELECT')
        == 'SELECT apple, ba…na, carrot FROM table JOIN othe…other ON …'
    )


def test_two_joins():
    q = 'SELECT * FROM table JOIN other ON table.id = other.id JOIN another ON table.id = another.id'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT * FROM table …[2 JOINs]'


def test_where():
    q = 'SELECT apple, banana, carrot, durian, egg FROM table where a = 1 and b = 2 and c =3'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ba…urian, egg FROM table WHERE …'


def test_limit():
    q = 'SELECT apple, banana, carrot, durian, egg, fig, grape FROM table where apple=12345678901234567890 limit 10'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert (
        message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ba…fig, grape FROM table WHERE … LIMIT 10'
    )


def test_update():
    q = 'UPDATE table set apple = 1 where banana = 2 and carrrrrrrot = 3 and durian = 4 and egg = 5 and fig = 6'
    # insert_assert(message_from_db_statement(attrs(q), None, 'UPDATE'))
    assert (
        message_from_db_statement(attrs(q), None, 'UPDATE')
        == 'UPDATE table set apple = 1 where banan … and durian = 4 and egg = 5 and fig = 6'
    )


def test_insert():
    q = 'INSERT INTO table (apple, banana, carrot, durian, egg, fig) VALUES (1, 2, 3, 4, 5, 6)'
    # insert_assert(message_from_db_statement(attrs(q), None, 'INSERT'))
    assert (
        message_from_db_statement(attrs(q), None, 'INSERT')
        == 'INSERT INTO table (apple, bana…n, egg, fig) VALUES (1, 2, 3, 4, 5, 6)'
    )


def test_insert_long_table():
    q = 'INSERT INTO "analytics"."very_long_events_table_name_for_testing" (apple, banana, carrot, durian, egg, fig) VALUES (1, 2, 3, 4, 5, 6)'
    assert message_from_db_statement(attrs(q), None, 'INSERT') == snapshot(
        'INSERT INTO "analyt…testing" (apple, bana…n, egg, fig) VALUES (1, 2, 3, 4, 5, 6)'
    )


def test_insert_long_table_short_values():
    q = 'INSERT INTO "analytics"."very_long_events_table_name_for_testing" (apple) VALUES (12345678901234567890)'
    assert message_from_db_statement(attrs(q), None, 'INSERT') == snapshot(
        'INSERT INTO "analytics"."v…me_for_testing" (apple) VALUES (12345678901234567890)'
    )


def test_cte_with_column_aliases():
    q = 'WITH example AS (SELECT 1 AS a, 2 AS b, 3 AS c FROM source_table) SELECT * FROM example'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH example AS (…) SELECT * FROM example'


def test_ctes_with_column_lists_and_nested_aliases():
    q = (
        'WITH foo(x) AS (SELECT count(*) AS n FROM table), bar AS MATERIALIZED (SELECT (SELECT 1) AS y FROM foo) '
        'SELECT * FROM bar'
    )
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH …[2 CTEs] SELECT * FROM bar'


def test_cte_with_long_literal():
    literal = 'x AS y ' * 3_000
    q = f"WITH geometry AS (SELECT ST_GeomFromWKB(decode('{literal}', 'hex')) AS geom) SELECT ST_AsText(geom) FROM geometry"
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert (
        message_from_db_statement(attrs(q), None, 'SELECT')
        == 'WITH geometry AS (…) SELECT ST_AsText(geom) FROM geometry'
    )


def test_ctes_with_parentheses_in_literals():
    q = "WITH foo AS (SELECT * FROM t WHERE name LIKE '%(%'), bar AS (SELECT ')' AS paren FROM foo) SELECT * FROM bar"
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH …[2 CTEs] SELECT * FROM bar'


def test_summary_respects_max_query_message_length():
    assert len(truncate('a' * 100, 20)) <= 20
    q = 'SELECT ' + 'a' * 100 + ' FROM ' + 'b' * 100 + ' JOIN ' + 'c' * 100 + ' ON x=y WHERE z=1'
    summary = summarize_query(q)
    assert summary is not None
    assert len(summary) <= MAX_QUERY_MESSAGE_LENGTH


@pytest.mark.parametrize(
    ('s', 'length', 'expected'),
    [
        ('a' * 100, 0, ''),
        ('a' * 100, -3, ''),
        ('abc', 1, '…'),
        ('abcd', 2, '…d'),
        ('abcde', 3, 'a…e'),
        ('abcdef', 4, 'a…ef'),
        ('', 5, ''),
        ('日本語' * 10, 4, '日…本語'),
    ],
)
def test_truncate_bounds(s: str, length: int, expected: str):
    result = truncate(s, length)
    assert result == expected
    assert len(result) <= max(length, 0)


@pytest.mark.parametrize('alias', ['somewhere', 'wherever', 'location_where_it_happened'])
def test_select_does_not_treat_alias_as_where_clause(alias: str):
    query = f'SELECT name FROM customers AS {alias} ORDER BY customers.created_at DESC, customers.name ASC'
    assert summarize_query(query) == 'SELECT name FROM customers'


def test_select_preserves_standalone_clauses():
    query = 'SELECT name FROM customers AS somewhere WHERE somewhere.name IS NOT NULL ORDER BY name LIMIT 12'
    assert summarize_query(query) == 'SELECT name FROM customers WHERE … LIMIT 12'
