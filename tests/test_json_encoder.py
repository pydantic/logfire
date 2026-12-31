from __future__ import annotations

import json

from logfire._internal.json_encoder import logfire_json_dumps, to_json_value


def test_non_finite_float_keys_match_json_dumps():
    d = {float('nan'): 1, float('inf'): 2, float('-inf'): 3}
    expected = {'NaN': 1, 'Infinity': 2, '-Infinity': 3}

    assert json.loads(json.dumps(d)) == expected
    assert to_json_value(d, set()) == expected
    assert json.loads(logfire_json_dumps(d)) == expected
