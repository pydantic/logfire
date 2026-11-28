import pytest
from inline_snapshot import snapshot

from logfire._internal.db_statement_summary import message_from_db_statement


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


def attrs(q: str):
    return {'db.statement': q, 'db.system': 'postgresql'}


def test_query_rewritten():
    q = 'SELECT apple, banana, carrot, durian, egg, fig FROM table WHERE apple = 1 and banana = 2'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ban…, egg, fig FROM table WHERE …'


def test_invalid_sql():
    q = 'SELECT apple, banana, carrot, durian, egg, fig FROM "table WHERE apple = 1 offset 12345678901234567890'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ban…, egg, fig FROM "table WHERE …'


def test_one_cte():
    q = 'WITH foobar AS (SELECT apple, banana, carrot, durian FROM table) SELECT * FROM foobar where x = 1'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH foobar AS (…) SELECT * FROM foobar WHERE …'


def test_one_cte_long():
    q = 'WITH foobar_foobar_foobar AS (SELECT apple, banana, carrot FROM table) SELECT * FROM foobar where x = 1'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH fooba…oobar AS (…) SELECT * FROM foobar WHERE …'


def test_two_ctes():
    q = 'WITH foo AS (SELECT * FROM table), bar AS (SELECT apple, banana, carrot, durian FROM foo) SELECT * FROM bar'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH …[2 CTEs] SELECT * FROM bar'


def test_long_select():
    q = '\nSELECT apple, banana, carrot, durian, egg, fig, grape FROM table offset 12345678901234567890'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ban…fig, grape FROM table'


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
        message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ban…na, carrot FROM table JOIN other ON …'
    )


def test_one_join_long():
    q = '  SELECT apple, banana, carrot FROM table JOIN other_other_other ON table.id = other_other_other.id'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert (
        message_from_db_statement(attrs(q), None, 'SELECT')
        == 'SELECT apple, ban…na, carrot FROM table JOIN other…other ON …'
    )


def test_two_joins():
    q = 'SELECT * FROM table JOIN other ON table.id = other.id JOIN another ON table.id = another.id'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT * FROM table …[2 JOINs]'


def test_where():
    q = 'SELECT apple, banana, carrot, durian, egg FROM table where a = 1 and b = 2 and c =3'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ban…urian, egg FROM table WHERE …'


def test_limit():
    q = 'SELECT apple, banana, carrot, durian, egg, fig, grape FROM table where apple=12345678901234567890 limit 10'
    # insert_assert(message_from_db_statement(attrs(q), None, 'SELECT'))
    assert (
        message_from_db_statement(attrs(q), None, 'SELECT')
        == 'SELECT apple, ban…fig, grape FROM table WHERE … LIMIT 10'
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
        'INSERT INTO "analyti…testing" (apple, bana…n, egg, fig) VALUES (1, 2, 3, 4, 5, 6)'
    )


def test_insert_long_table_short_values():
    q = 'INSERT INTO "analytics"."very_long_events_table_name_for_testing" (apple) VALUES (12345678901234567890)'
    assert message_from_db_statement(attrs(q), None, 'INSERT') == snapshot(
        'INSERT INTO "analytics"."ve…me_for_testing" (apple) VALUES (12345678901234567890)'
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


def test_multiline_ctes():
    q = """
    WITH active_users AS (
        SELECT id, email FROM users WHERE active = true
    ),
    recent_orders AS (
        SELECT user_id, total FROM orders WHERE total > 100
    )
    SELECT * FROM recent_orders
    """
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH …[2 CTEs] SELECT * FROM recent_orders'


def test_cte_with_spaces_inside_parens():
    q = 'WITH foobar AS ( SELECT apple, banana, carrot, durian FROM table ) SELECT * FROM foobar where x = 1'
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'WITH foobar AS (…) SELECT * FROM foobar WHERE …'


def test_multiline_select_without_indentation():
    q = 'SELECT apple, banana, carrot, durian, egg, fig\nFROM table\nWHERE apple = 1 and banana = 2'
    assert message_from_db_statement(attrs(q), None, 'SELECT') == 'SELECT apple, ban…, egg, fig FROM table WHERE …'


def test_cte_followed_by_insert():
    q = 'WITH x AS (SELECT 1 FROM t) INSERT INTO archive (id, a) SELECT id, a FROM x -- padding to exceed eighty characters'
    assert (
        message_from_db_statement(attrs(q), None, 'WITH')
        == 'WITH x AS (SELECT 1 FROM t) INSERT INT … -- padding to exceed eighty characters'
    )
    unclosed = 'WITH x AS (SELECT 1 FROM t WHERE a = 1 AND b = 2 AND c = 3 AND d = 4 AND e = 5 AND f = 6'
    assert (
        message_from_db_statement(attrs(unclosed), None, 'WITH')
        == 'WITH x AS (SELECT 1 FROM t WHERE a = 1 … ND c = 3 AND d = 4 AND e = 5 AND f = 6'
    )


@pytest.mark.timeout(2)
def test_malformed_with_linear_performance():
    q = 'WITH ' + ' '.join('(SELECT 1)' for _ in range(5_000)) + ' SELECT a FROM t'
    assert (
        message_from_db_statement(attrs(q), None, 'WITH')
        == 'WITH (SELECT 1) (SELECT 1) (SELECT 1)  …  (SELECT 1) (SELECT 1) SELECT a FROM t'
    )
