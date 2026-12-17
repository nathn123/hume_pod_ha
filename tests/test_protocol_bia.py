"""Tests against the worked example in Blue2Scale's BLE_SCALE_PROTOCOL.md."""

import importlib.util
import logging
import pathlib
import sys

BASE = pathlib.Path(__file__).parents[1] / "custom_components" / "hume_pod"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, BASE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


protocol = _load("protocol")
bh270 = _load("bh270")  # bia imports it by name in this flat-loading harness
bia = _load("bia")


def le(vals):
    return b"".join(v.to_bytes(2, "little") for v in vals)


def test_user_command():
    assert protocol.build_user_command(True, 52, 173, 1).hex() == "fe010101ad340199"


def test_weight_packet():
    p = protocol.decode_packet(bytes.fromhex("cf0080512400000000 01a4".replace(" ", "")))
    assert p == protocol.WeightPacket(92.97, True)
    live = protocol.decode_packet(bytes.fromhex("cf0000512400000000 01a4".replace(" ", "")))
    assert live.stable is False


def test_session_flow_and_dedupe():
    s = protocol.MeasurementSession()
    s.feed(bytes.fromhex("cf000000000000000000cf"))  # idle
    s.feed(bytes.fromhex("cf0000a2030000000000aa"))  # 9.30 live
    s.feed(bytes.fromhex("cf00805a2400000000 0000".replace(" ", "")))  # 93.06 stable
    lo = bytes([0xBE, 0]) + le([3319, 3229, 270, 2307, 2321]) + b"\x00"
    assert s.feed(lo) is not None
    assert s.feed(lo) is None  # duplicate dropped
    assert not s.has_impedance
    s.feed(bytes([0xBE, 1]) + le([2951, 2890, 209, 1997, 2037]) + b"\x00")
    assert s.has_impedance and s.weight_kg == 93.06
    assert s.impedance[0] == (331.9, 322.9, 27.0, 230.7, 232.1)


def test_worked_example():
    """Same reference input as before, now through the Body Pod 2 firmware model."""
    r = bia.compute_body_composition(
        (331.9, 322.9, 27.0, 230.7, 232.1), (295.1, 289.0, 20.9, 199.7, 203.7), 93.05, 173, 52, True
    )
    assert r["bmi"] == 31.1
    assert r["body_fat"] == 32.6
    assert r["fat_mass"] == 30.3
    assert r["total_body_water"] == 46.0
    assert r["body_water"] == 49.5
    assert r["bmr"] == 1724
    assert r["visceral_fat"] == 9
    assert r["metabolic_age"] == 44
    assert r["extracellular_water"] == 17.6
    assert r["intracellular_water"] == 28.4
    assert abs(sum(r[f"{n}_muscle"] for n in bia.SEG_NAMES) - r["skeletal_muscle_mass"]) < 0.3
    assert len(r) == 39


def test_bad_contact_rejected():
    assert not bia.impedance_is_valid((0, 0, 0, 0, 0))
    assert bia.impedance_is_valid((331.9, 322.9, 27.0, 230.7, 232.1))


# Real Body Pod 2 advertisement (no local name; HA shows the address as name).
POD2_ADDR = "8C:8C:29:4E:33:42"
POD2_UUIDS = ["0000fff0-0000-1000-8000-00805f9b34fb", "00001812-0000-1000-8000-00805f9b34fb"]
POD2_MFR = {cid: bytes.fromhex("8c8c294e3342") + bytes(12) for cid in (94, 95, 100)}


def test_body_pod2_without_name_is_recognised():
    assert protocol.looks_like_body_pod(POD2_ADDR, POD2_ADDR, POD2_UUIDS, POD2_MFR)
    assert protocol.looks_like_body_pod(None, POD2_ADDR, POD2_UUIDS, {94: POD2_MFR[94]})
    assert protocol.is_placeholder_name(POD2_ADDR, POD2_ADDR)
    assert protocol.is_placeholder_name("8C-8C-29-4E-33-42", POD2_ADDR)
    assert not protocol.is_placeholder_name("Body Pod 2", POD2_ADDR)


def test_named_pod_recognised():
    assert protocol.looks_like_body_pod("Body Pod 2", "AA:BB:CC:DD:EE:FF", [], {})


def test_other_fff0_devices_rejected():
    other = "11:22:33:44:55:66"
    assert not protocol.looks_like_body_pod(other, other, POD2_UUIDS, {76: bytes(18)})
    assert not protocol.looks_like_body_pod(other, other, POD2_UUIDS, {})
    # Address in payload but no FFF0 service
    assert not protocol.looks_like_body_pod(POD2_ADDR, POD2_ADDR, [], POD2_MFR)
    # macOS-style UUID addresses can't be checked
    assert not protocol.looks_like_body_pod(
        None, "6E7A9A3C-0000-4000-8000-000000000000", POD2_UUIDS, POD2_MFR
    )


def test_body_pod2_lock_flag():
    settling = protocol.decode_packet(bytes.fromhex("cf0000ce18000000010119"))
    locked = protocol.decode_packet(bytes.fromhex("cf0000ce18000000010018"))
    assert settling == protocol.WeightPacket(63.5, False)
    assert locked == protocol.WeightPacket(63.5, True)
    session = protocol.MeasurementSession()
    for h in ("cf0000ab1800000001017c", "cf0000ce18000000010119", "cf0000ce18000000010018"):
        session.feed(bytes.fromhex(h))
    assert session.stable_weight_kg == 63.5 and session.weight_kg == 63.5


def test_verify_checksum():
    assert protocol.verify_checksum(bytes.fromhex("cf0000ce18000000010018"))
    assert protocol.verify_checksum(bytes.fromhex("cf0000ab1800000001017c"))
    assert not protocol.verify_checksum(bytes.fromhex("cf0000ce18000000010019"))
    assert not protocol.verify_checksum(b"\xcf")
    assert not protocol.verify_checksum(b"")


def test_session_gets_a_unique_id():
    a, b = protocol.MeasurementSession(), protocol.MeasurementSession()
    assert a.session_id and b.session_id
    assert a.session_id != b.session_id


# 93.6 kg, 183 cm male. A "series sum" is arm + trunk + leg on one side, i.e.
# what the TBW equation turns into its impedance index.
LOW_BAND = (210, 200, 200, 200, 210)  # sums to 610 ohm per side
HIGH_BAND = (170, 160, 100, 253, 263)  # sums to 523 ohm per side


def _hand_body_fat(z_total, weight, height):
    """The existing fat equation, worked by hand from one band's series sum."""
    imp_index = height * height / z_total
    tbw = 0.464 * imp_index + 0.19 * weight + 3.03
    ffm = tbw / 0.731
    fat_mass = round(max(0.0, weight - ffm), 1)
    return round(fat_mass / weight * 100, 1)


def test_both_bands_feed_the_model():
    """The firmware model needs 20 kHz and 100 kHz together, so ``primary`` is moot."""
    default = bia.compute_body_composition(LOW_BAND, HIGH_BAND, 93.6, 183, 40, True)
    forced = bia.compute_body_composition(LOW_BAND, HIGH_BAND, 93.6, 183, 40, True, primary="high")
    assert default == forced


def test_bands_are_not_interchangeable():
    """Swapping the two bands must change the result — proves both are used."""
    forward = bia.compute_body_composition(LOW_BAND, HIGH_BAND, 93.6, 183, 40, True)
    swapped = bia.compute_body_composition(HIGH_BAND, LOW_BAND, 93.6, 183, 40, True)
    assert forward["body_fat"] != swapped["body_fat"]


def test_high_band_missing_falls_back_with_one_warning(caplog):
    with caplog.at_level(logging.WARNING):
        for missing in ((), None):
            r = bia.compute_body_composition(LOW_BAND, missing, 93.6, 183, 40, True, primary="high")
            assert r["body_fat"] == _hand_body_fat(610, 93.6, 183)
    warnings = [rec for rec in caplog.records if rec.levelno == logging.WARNING]
    assert len(warnings) == 2  # one per call, never a per-metric spray
    assert all("legacy single-band estimate" in rec.message for rec in warnings)


def test_single_band_defaults_to_the_low_band():
    r = bia.compute_body_composition(LOW_BAND, (), 93.6, 183, 40, True)
    assert r["body_fat"] == _hand_body_fat(610, 93.6, 183)


def test_firmware_model_matches_a_captured_session():
    """Session A of the capture set: 93.60 kg, 183 cm, straight from DF frames."""
    low = (340.3, 345.6, 18.5, 250.4, 247.5)
    high = (286.8, 293.7, 17.1, 218.3, 212.8)
    r = bia.compute_body_composition(low, high, 93.60, 183, 33, True)
    assert r["total_body_water"] == 52.3
    assert r["body_water"] == 55.9
    assert r["fat_mass"] == 22.2
    assert r["body_fat"] == 23.7
    assert r["extracellular_water"] == 19.0
    assert r["intracellular_water"] == 33.3


# --- app-layer derived metrics -------------------------------------------------
# Recovered from the shipped APK, not fitted to a single reading.


def test_bmr_is_the_firmware_expression():
    """libbh5 @0x2ce18: trunc(370 + 2.16 * FFM_raw), truncation not rounding."""
    assert bh270.bmr_kcal(70.1) == 1884
    assert bh270.bmr_kcal(71.6) == 1916  # rounding would give 1917
    assert bh270.bmr_kcal(69.6) == 1873


def test_visceral_fat_is_the_firmware_constant():
    """The firmware stores a literal 9; it does not derive a BMI index."""
    r = bia.compute_body_composition(
        (330.4, 337.7, 20.0, 254.8, 259.7), (283.4, 291.3, 18.8, 220.8, 223.4), 89.15, 183, 34, True
    )
    assert bh270.PRODUCT6_VISCERAL_FAT == 9
    assert r["visceral_fat"] == 9


def test_body_age_is_computed_from_bmi_not_body_fat():
    """CalculateUtil.calcuteBodyAge(getPpBMI(), getPpAge())."""
    assert bia.body_age(26.6, 34) == 26  # the app's displayed value at 89.3 kg
    assert bia.body_age(22.0, 34) == 29  # the BMI-22 pivot, age - 5
    assert bia.body_age(31.1, 52) == 44  # pins to the age - 8 floor
