"""Why a bearing's high-frequency band grows with its vibration.

The frequency screen's caption and the AI's context read the same sentence from here. It is the
general behaviour of a damaged bearing: background for reading the record, not a measured fact.
"""

from __future__ import annotations

import math
from typing import Any

# 이 기록에서 나온 사실이 아니라 읽는 데 필요한 일반적인 베어링 특성이다.
_SENTENCE = (
    "베어링 표면에 손상이 생기면 회전할 때마다 충격이 생기고, 그 충격이 {band} Hz 같은 "
    "높은 주파수 대역을 울립니다. 손상이 넓어질수록 충격이 커져 이 대역도 커집니다."
)
# 진동 크기(RMS)가 이만큼 커졌을 때만 그 대역의 변화를 손상의 충격으로 읽는다.
_RMS_RATIO = 1.5
_LOWEST_HZ = 500


def frequency_label(hz: float) -> str:
    """A frequency as the screen writes it: four significant digits with a thousands comma."""
    shown = float(f"{hz:.4g}")
    return f"{shown:,.0f}" if shown.is_integer() else f"{shown:,}"


def bearing_cause(source_id: str, band: dict[str, Any], power_ratio: float | None) -> str | None:
    """The sentence for a band whose share grew in a bearing record, else None.

    Args:
        source_id: The acquisition source of the record.
        band: One band share of the spectrum (``from_hz``, ``to_hz``, ``a``, ``b``).
        power_ratio: The channel's total energy of the change over the comparison period.

    Returns:
        The cause sentence when the record is a public XJTU-SY bearing, the band is a high one
        whose share grew, and the vibration grew enough; otherwise None.
    """
    from industrial_phm.demo.xjtu_models import is_xjtu_source

    if (
        not is_xjtu_source(source_id)
        or band["b"] <= band["a"]
        or band["from_hz"] < _LOWEST_HZ
        or power_ratio is None
        or math.sqrt(power_ratio) < _RMS_RATIO
    ):
        return None
    named = f"{frequency_label(band['from_hz'])}\N{EN DASH}{frequency_label(band['to_hz'])}"
    return _SENTENCE.format(band=named)


def with_causes(spectrum: dict[str, Any], source_id: str) -> dict[str, Any]:
    """The spectrum with each band share's ``cause`` (None where it does not apply)."""
    channels = [
        channel
        | {
            "band_shares": [
                share | {"cause": bearing_cause(source_id, share, channel.get("power_ratio"))}
                for share in channel["band_shares"]
            ]
        }
        for channel in spectrum["channels"]
    ]
    return spectrum | {"channels": channels}
