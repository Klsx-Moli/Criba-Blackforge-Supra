import json

import pytest
from criba.json_guard import MAX_JSON_NESTING, require_bounded_json_nesting


@pytest.mark.parametrize('depth', [0, 1, MAX_JSON_NESTING])
def test_legal_nesting_and_quoted_brackets(depth):
    raw = '[' * depth + json.dumps('[' * 500 + '\\"' + ']' * 500) + ']' * depth
    require_bounded_json_nesting(raw.encode('utf-8'))
    assert json.loads(raw) is not None


@pytest.mark.parametrize('depth', [MAX_JSON_NESTING + 1, 2000])
def test_rejects_excessive_nesting_before_decoding(depth):
    with pytest.raises(ValueError, match='nesting'):
        require_bounded_json_nesting('[' * depth + '0' + ']' * depth)
