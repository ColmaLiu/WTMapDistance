from __future__ import annotations

from wtmd.ocr import parse_scale_text


def test_parse_scale_text() -> None:
    assert parse_scale_text("250 m") == 250
    assert parse_scale_text("1 km") == 1000
    assert parse_scale_text("O.O5 km") == 50
    assert parse_scale_text("1000") == 1000
    assert parse_scale_text("2258") is None
