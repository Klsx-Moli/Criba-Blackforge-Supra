"""F46 regression: valid JSONL must reach the POST guard's positive path."""
import pytest

from criba.dossier_batch import _exigir_historial_dossiers_integro_para_post


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_valid_complete_dossier_history_is_accepted(tmp_path, newline):
    path = tmp_path / "dossiers.jsonl"
    raw = newline.join([b'{"dossier_id":"original"}',
                        b'{"dossier_id":"original","tipo":"resultado_observado"}', b""])
    path.write_bytes(raw)
    _exigir_historial_dossiers_integro_para_post(tmp_path)
    assert path.read_bytes() == raw


@pytest.mark.parametrize(("tail", "reason"), [
    (b'{"dossier_id":"tail"}', "unterminated"),
    (b'{"dossier_id":"tail"}\\n', "unterminated"),
    (b'{"dossier_id":"tail"', "unterminated"),
    (b'{"dossier_id":"tail"\n', "corrupt"),
    (b'{"dossier_id":"x","dossier_id":"y"}\n', "corrupt"),
    (b'{"dossier_id":"x","nested":{"x":1,"x":2}}\n', "corrupt"),
    (b'{"dossier_id":"x","value":NaN}\n', "corrupt"),
    (b'{"dossier_id":"x","value":Infinity}\n', "corrupt"),
    (b'\xff\n', "corrupt"),
    (b'[]\n', "invalid identity"),
    (b'{}\n', "invalid identity"),
    (b'{"dossier_id":" x"}\n', "invalid identity"),
    (b'{"dossier_id":1}\n', "invalid identity"),
])
def test_bad_tail_after_valid_prefix_is_rejected_for_the_actual_reason(tmp_path, tail, reason):
    path = tmp_path / "dossiers.jsonl"
    raw = b'{"dossier_id":"original"}\n' + tail
    path.write_bytes(raw)
    with pytest.raises(ValueError, match=reason):
        _exigir_historial_dossiers_integro_para_post(tmp_path)
    assert path.read_bytes() == raw


def test_absent_and_empty_dossier_history_are_accepted(tmp_path):
    _exigir_historial_dossiers_integro_para_post(tmp_path)
    path = tmp_path / "dossiers.jsonl"
    path.write_bytes(b"")
    _exigir_historial_dossiers_integro_para_post(tmp_path)
    assert path.read_bytes() == b""
