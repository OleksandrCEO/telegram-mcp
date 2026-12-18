from datetime import UTC, datetime

import pytest

from app.tg import MAX_PAGE, page_args, parse_chat


def test_page_args() -> None:
    assert page_args(30, None, None) == {"limit": 30}
    when: datetime = datetime(2026, 1, 1, tzinfo=UTC)
    assert page_args(10, 500, when) == {"limit": 10, "offset_id": 500, "offset_date": when}


@pytest.mark.parametrize(("limit", "before_id"), [(0, None), (MAX_PAGE + 1, None), (10, 0), (10, -3)])
def test_page_args_rejects(limit: int, before_id: int | None) -> None:
    with pytest.raises(ValueError):
        page_args(limit, before_id, None)


def test_parse_chat() -> None:
    assert parse_chat("-1001234") == -1001234
    assert parse_chat(" 42 ") == 42
    assert parse_chat("@durov") == "@durov"
    assert parse_chat("https://t.me/+AbCd") == "https://t.me/+AbCd"
    with pytest.raises(ValueError):
        parse_chat("  ")
