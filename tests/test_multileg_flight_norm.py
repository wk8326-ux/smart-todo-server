import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.domains.logistics import (
    _normalize_transport_no,
    _rebuild_legs_from_transport,
    _split_trip_leg_codes,
)
from server.agent_runtime import _STATIC_SYSTEM_PROMPT


def test_normalize_multileg_transport_no():
    assert _normalize_transport_no("CN7139/EU2795") == "CN7139 / EU2795"
    assert _normalize_transport_no("cn7139、eu2795") == "CN7139 / EU2795"
    assert _normalize_transport_no("G213 / V5165 2026-12-24") == "G213 / V5165"
    assert (
        _normalize_transport_no("V3140 / G108 2026-12-26 20:33-09:00(+1) / 09:03-15:27")
        == "V3140 / G108"
    )
    assert _normalize_transport_no("自驾") == "自驾"
    assert _normalize_transport_no("") == ""


def test_split_and_rebuild_legs_primary_anchor():
    codes = _split_trip_leg_codes("G213 / V5165 2026-12-24")
    assert codes == ["G213", "V5165"]

    arr_legs = _rebuild_legs_from_transport("CN7139 / EU2795", "2026-12-24", direction="arrival")
    assert len(arr_legs) == 2
    assert arr_legs[0]["code"] == "CN7139" and arr_legs[0]["is_primary"] is False
    assert arr_legs[1]["code"] == "EU2795" and arr_legs[1]["is_primary"] is True

    dep_legs = _rebuild_legs_from_transport("V3140 / G108", "2026-12-26", direction="departure")
    assert len(dep_legs) == 2
    assert dep_legs[0]["code"] == "V3140" and dep_legs[0]["is_primary"] is True
    assert dep_legs[1]["code"] == "G108" and dep_legs[1]["is_primary"] is False


def test_system_prompt_contains_multileg_contract():
    assert "【多段联程与跨天示例】" in _STATIC_SYSTEM_PROMPT
    assert "CN7139 / EU2795" in _STATIC_SYSTEM_PROMPT
    assert "12-19 07:40-09:25 / 12-20 08:00-10:25" in _STATIC_SYSTEM_PROMPT


if __name__ == "__main__":
    test_normalize_multileg_transport_no()
    test_split_and_rebuild_legs_primary_anchor()
    test_system_prompt_contains_multileg_contract()
    print("OK: test_multileg_flight_norm passed")
