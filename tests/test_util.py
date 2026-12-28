from app.util import payload_checksum, retry_delay


def test_checksum_is_stable_and_order_independent():
    assert payload_checksum({"a": 1, "b": 2}) == payload_checksum({"b": 2, "a": 1})


def test_checksum_differs_for_different_payloads():
    assert payload_checksum({"a": 1}) != payload_checksum({"a": 2})


def test_retry_delay_is_capped():
    assert 30 <= retry_delay(10) <= 31
    assert 1 <= retry_delay(0) <= 2
