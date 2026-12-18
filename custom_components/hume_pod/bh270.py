"""BestHealth BH270 body-composition maths — the Hume Body Pod 2 path.

This is a dependency-free port of ``Bh5GetBodyComposition270`` in the official
app's ``libbh5BodyComposition.so``, which is what actually produces the water,
fat and FFM figures the Hume app shows for the Body Pod 2.

Why this replaced the previous model
------------------------------------
The app ships a device table (``assets/fittrack_lefu20240716.config``, AES +
double-base64 encoded) that assigns each supported scale a ``deviceCalcuteType``.
``"Body Pod 2"`` is **13** (``PPDeviceCalcuteType.Alternate8_4``), which the
Kotlin ``CalculateHelper8`` dispatcher maps to native **product 6**. That
product selects the ``CF597_2`` per-channel impedance calibration and forces
the "home"/derived-trunk branch. The earlier Blue2Scale-derived equations used
a single-band impedance index plus a fixed ``TBW/FFM = 0.731`` and
``ECW = 0.370 * TBW``, and came out roughly 5 points high on fat and 4 points
low on water.

Verification
------------
Ported instruction-for-instruction from the AArch64 disassembly and checked
against a Unicorn emulation of the real routine on ten captured weigh-ins from
one subject: TBW, FFM and fat body mass match **bit-exactly on all ten**
(water 48.9-55.7 kg, fat 17.3-27.8 kg). ICW/ECW are reproduced to within
0.1 kg (see :func:`water_split`).

Input contract (native struct, all integers)
--------------------------------------------
``product``    u8   must be < 8; 6 for the Body Pod 2
``trimming``   f32  Kotlin always passes 1.0f; product 7 overrides to 1.027
``flags``      u8   bit6 = female, bit5 = isHome (set natively for products 5/6)
``height``     u8   centimetres
``age``        u8   years (unused by the water/FFM equations)
``weight``     u16  0.1 kg
``impedance``  10 x u32, 0.1 ohm, [RA, LA, TR, RL, LL] at 20 kHz then at 100 kHz

Note that age and sex do not enter the native water/FFM/fat equations at all —
they only reach the app's derived figures (visceral fat, metabolic age, the
segmental split).
"""

from __future__ import annotations

from collections.abc import Sequence
import struct
from typing import TypedDict

#: Native product for the Hume Body Pod 2 (calcuteType 13 / Alternate8_4).
PRODUCT_BODY_POD_2 = 6

#: Native product for the original "Body Pod" (calcuteType 7 / Alternate8_0).
PRODUCT_BODY_POD_1 = 4

#: calcuteType -> native product, from CalculateHelper8's dispatch switch.
PRODUCT_BY_CALC_TYPE = {
    7: 4,  # Alternate8_0  ("Body Pod" v1)
    8: 3,  # Alternate8_1
    11: 7,  # Alternate8_2
    12: 5,  # Alternate8_3
    13: 6,  # Alternate8_4  ("Body Pod 2")
}

TRIM_PRODUCT7 = 1.0269999504089355  # 0x3F836F6A, forced when product == 7
_TBW_OF_FFM = 0.733
_FFM_CAP = 0.97
_WATER_LO = 0.25
_WATER_HI = 0.725

# Per-channel impedance calibration tables, 12 x f32 each, @0x182e0..0x18370.
CALIBRATION: dict[int, tuple[float, ...]] = {
    1: (
        0.9381,
        0.9027,
        0.9211,
        0.9208,
        0.9226,
        0.9193,
        0.9231,
        0.9165,
        0.9210,
        0.9195,
        0.9221,
        0.9184,
    ),  # CF577
    4: (
        0.9308,
        0.9323,
        0.9275,
        0.9278,
        0.9286,
        0.9226,
        0.9319,
        0.9543,
        0.9379,
        0.9341,
        0.9365,
        0.9355,
    ),  # CF597
    5: (
        0.9476,
        0.9124,
        0.9293,
        0.9317,
        0.9311,
        0.9299,
        0.9083,
        0.9152,
        0.9160,
        0.9163,
        0.9162,
        0.9161,
    ),  # CF577_2
    6: (
        0.9310,
        0.9239,
        0.9259,
        0.9222,
        0.9241,
        0.9240,
        0.9320,
        0.9332,
        0.9317,
        0.9257,
        0.9277,
        0.9297,
    ),  # CF597_2
}

# ICW = trunc(TBW * 1.741851 * 0.630999 * sum(20kHz) / sum(100kHz) / 2)
_ICW_K1 = 1.7418510913848877
_ICW_K2 = 0.6309991478919983


class Composition(TypedDict):
    """Result of :func:`compose`."""

    bmi: float
    TBW_kg: float
    FFM_kg: float
    fat_kg: float
    fat_pct: float
    water_pct: float
    water_of_ffm: float
    clamped_low: bool
    clamped_high: bool
    z_used: list[int]


def _f32(x: float) -> float:
    """Round to float32, matching the native single-precision arithmetic."""
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _round_half_up(x: float) -> int:
    """The library's Func15: ``(int)(value * factor + 0.5)``."""
    return int(x + 0.5)


def _imp5to6(a: int, b: int, c: int, d: int, e: int) -> tuple[int, ...]:
    """Impedance5To6 @0x2b644: five segments -> six electrode paths."""
    return (d + e, a + b, b + c + e, a + c + d, a + c + e, b + c + d)


def _imp6to5(h: Sequence[int]) -> tuple[int, ...]:
    """Impedance6To5 @0x2b730: six electrode paths -> five segments."""
    h0, h1, h2, h3, h4, h5 = h
    return (
        (2 * h1 - h2 + h3 + h4 - h5) >> 2,
        (2 * h1 + h2 - h3 - h4 + h5) >> 2,
        (h2 + h3 - h1 - h0) >> 1,
        (2 * h0 - h2 + h3 - h4 + h5) >> 2,
        (2 * h0 + h2 - h3 + h4 - h5) >> 2,
    )


def calibrate(z: Sequence[int], product: int = PRODUCT_BODY_POD_2) -> list[int]:
    """Apply the device's per-channel impedance calibration.

    The native code converts each band's five measured segments into six
    electrode paths, scales every path by its own factor from the product's
    calibration table, then converts back. Raises nothing; unknown products
    are returned unchanged (the native code only handles 1/4/5/6).
    """
    table = CALIBRATION.get(product)
    out = list(z)
    if table is None:
        return out
    for band in range(2):
        paths = _imp5to6(*out[5 * band : 5 * band + 5])
        paths = [_round_half_up(p * table[6 * band + i]) for i, p in enumerate(paths)]
        out[5 * band : 5 * band + 5] = list(_imp6to5(paths))
    return out


def derived_trunk(z: Sequence[int]) -> list[int]:
    """The "isHome" branch: rebuild both trunk impedances from the limbs.

    The native routine forces this for products 5 and 6.
    """
    out = list(z)
    out[2] = int(
        _f32(
            _f32(_f32(0.4 * out[2]) + 48.0)
            + _f32(_f32(out[0] + out[1]) * _f32(0.006))
            + _f32(_f32(out[3] + out[4]) * _f32(0.012))
        )
    )
    out[7] = int(
        _f32(
            _f32(_f32(0.4 * out[7]) + 48.0)
            + _f32(_f32(out[5] + out[6]) * _f32(0.006))
            + _f32(_f32(out[8] + out[9]) * _f32(0.012))
        )
    )
    return out


def pack(imp_low: Sequence[float], imp_high: Sequence[float]) -> list[int]:
    """Combine the two BLE bands (ohms) into the native 10-value array (0.1 ohm)."""
    return [round(v * 10) for v in imp_low[:5]] + [round(v * 10) for v in imp_high[:5]]


def compose(
    weight_kg: float,
    height_cm: float,
    z: Sequence[int],
    product: int = PRODUCT_BODY_POD_2,
) -> Composition:
    """Return TBW / FFM / fat exactly as the Body Pod 2 firmware does.

    ``z`` holds ten impedances in 0.1 ohm, ``[RA, LA, TR, RL, LL]`` at 20 kHz
    followed by the same five at 100 kHz.
    """
    w = round(weight_kg * 10)
    h = int(height_cm)
    h2 = _f32(_f32(h * h) / 10000.0)
    bmi = int(_f32(_f32(w) / h2))

    z = calibrate(z, product)
    if product in (5, 6):
        z = derived_trunk(z)
    trim = TRIM_PRODUCT7 if product == 7 else 1.0

    acc = _f32(_f32(542.73) - _f32(_f32(6.1519) * _f32(h)))
    acc = _f32(acc + _f32(_f32(0.246) * _f32(w)))
    for coeff, div in (
        (-3350.0, z[2]),
        (8560.0, z[7]),
        (-35040.0, z[0] + z[1]),
        (-822210.0, z[3] + z[4]),
        (266460.0, z[5] + z[6]),
        (807250.0, z[8] + z[9]),
    ):
        acc = _f32(acc + _f32(_f32(h2 * _f32(coeff)) / _f32(div)))
    acc = _f32(acc + _f32(h2 * _f32(201.2209930419922)))
    acc = _f32(acc - _f32(_f32(0.4449999928474426) * _f32(bmi)))
    acc = _f32(acc * _f32(trim))

    lo = _round_half_up(_f32(_f32(w) * _WATER_LO))
    hi = _round_half_up(_f32(_f32(w) * _WATER_HI))
    clamped = acc
    if clamped > _f32(hi):
        clamped = _f32(hi)
    elif clamped < _f32(lo):
        clamped = _f32(lo)
    water10 = _round_half_up(clamped)

    ffm10 = min(
        _round_half_up(_f32(_f32(clamped) / _f32(_TBW_OF_FFM))),
        _round_half_up(_f32(_f32(w) * _FFM_CAP)),
    )
    fat10 = w - ffm10
    return {
        "bmi": bmi / 10.0,
        "TBW_kg": water10 / 10.0,
        "FFM_kg": ffm10 / 10.0,
        "fat_kg": fat10 / 10.0,
        "fat_pct": fat10 / w * 100.0,
        "water_pct": water10 / w * 100.0,
        "water_of_ffm": water10 / ffm10,
        "clamped_low": water10 == lo,
        "clamped_high": water10 == hi,
        "z_used": z,
    }


def water_split(water_kg: float, z: Sequence[int]) -> tuple[float, float]:
    """Split TBW into (ECW, ICW) the way the native routine does.

    The native code derives ICW from the ratio of the summed 20 kHz and
    100 kHz impedances and takes ECW as the remainder. Reproduces the app to
    within 0.1 kg on the captured sessions (it is exact on 7 of 10; the
    remainder differ by a single 0.1 kg step from float32 rounding).
    """
    water10 = round(water_kg * 10)
    s20 = _f32(_f32(sum(z[0:5])))
    s100 = _f32(_f32(sum(z[5:10])))
    if s100 <= 0:
        return water_kg, 0.0
    v = _f32(_f32(_f32(_f32(s20 / s100) * _ICW_K1) * _ICW_K2) * _f32(water10))
    icw10 = int(_f32(v * 0.5))
    icw10 = max(0, min(water10, icw10))
    return (water10 - icw10) / 10.0, icw10 / 10.0


# ---------------------------------------------------------------------------
# App-layer derived metrics
# ---------------------------------------------------------------------------
# The composition struct carries only kg values. The app derives these two
# above the library, so they are reproduced here from the shipped code rather
# than approximated.

PRODUCT6_VISCERAL_FAT = 9
"""Visceral fat level the Body Pod 2 path reports.

The firmware does not derive this from the reading: ``Bh5GetBodyComposition270``
stores a literal 9 into the visceral field for every measurement
(``mov w8, #9 ; strb w8, [x?, #8]`` at 0x2cd08 of ``libbh5BodyComposition.so``)
and the app copies it straight into ``PPBodyFatModel.setPpVisceralFat``. It is
constant across all ten captured sessions and the app displays 9, so a
BMI-driven index here would be inventing a number the device never produces.
"""


def bmr_kcal(ffm_kg: float) -> int:
    """Basal metabolic rate, exactly as the firmware computes it.

    ``libbh5BodyComposition.so`` @0x2ce18::

        ffm10 = *(uint16_t *)(ffm + 0x1e)   # FFM in 0.1 kg
        s0 = (float)ffm10 * 2.16            # 0x400A3D71
        s0 = s0 + 370.0                     # 0x43B90000
        bmr = (int)s0                       # fcvtzs, i.e. truncate

    That is Katch-McArdle (370 + 21.6 * FFM) with truncation rather than
    rounding, which matters: FFM 71.6 kg yields 1916, where rounding yields
    1917.
    """
    return int(370.0 + 2.16 * round(ffm_kg * 10))
