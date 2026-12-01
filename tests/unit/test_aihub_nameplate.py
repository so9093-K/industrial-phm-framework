from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

from industrial_phm.adapters.aihub_power import read_label_nameplates
from industrial_phm.runtime.public_datasets import asset_nameplate


def _label(path: Path, members: dict[str, dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        for name, head in members.items():
            archive.writestr(name, json.dumps({**head, "data": [{"ITEM_NAME": "전류평균"}]}))


def test_the_nameplate_of_a_labelled_device_comes_with_an_estimated_rated_current(
    tmp_path: Path,
) -> None:
    # 라벨 머리에는 설비의 제조사·연식·정격 용량(kW)·전압이 들어 있다(공기압축기 5650).
    head = {
        "DEVICE_ID": 5650,
        "DEVICE_BD_ID": 1,
        "facility_vendor": "잉가솔랜드",
        "facility_year": 2017,
        "facility_capacity": 152,
        "facility_volt": 380,
    }
    label = tmp_path / "raw/aihub/239/archives/validation/label/3.공기압축기.zip"
    _label(
        label, {"3.공기압축기/a.json": head, "3.공기압축기/b.json": {**head, "facility_year": 1}}
    )

    plates = read_label_nameplates(label)
    assert plates[("5650", "1")].capacity_kw == 152
    assert plates[("5650", "1")].year == 2017

    found = asset_nameplate("공기압축기 5650", tmp_path)
    assert found is not None
    assert (found["vendor"], found["capacity_kw"], found["voltage_v"]) == ("잉가솔랜드", 152, 380)
    # 152 kW·380 V에서 역률 0.85·효율 0.9로 어림하면 약 302 A, 두 자리로 말해 300 A.
    assert found["rated_current_a"] == 300
    assert "어림" in found["rated_current_basis"]


def test_an_asset_without_a_label_of_its_group_has_no_nameplate(tmp_path: Path) -> None:
    label = tmp_path / "raw/aihub/239/archives/validation/label/5.보일러.zip"
    _label(
        label, {"5.보일러/a.json": {"DEVICE_ID": 7303, "DEVICE_BD_ID": 1, "facility_capacity": 11}}
    )
    assert asset_nameplate("공기압축기 5650", tmp_path) is None
    assert asset_nameplate("Bearing1_1", tmp_path) is None
    plate = asset_nameplate("보일러 7303", tmp_path)
    assert plate is not None and plate["voltage_v"] is None and plate["rated_current_a"] is None
