"""Real public datasets prepared next to the workspace, imported from the Web in one step.

The Web lists the AI-Hub 239 power records and XJTU-SY bearing runs found in the datasets
folder (the repository's ``data/``, mounted read-only into the container) and imports one in
the supervisor's background:

- an AI-Hub member becomes the stored history of one asset, its source time read as KST;
- an XJTU-SY bearing the packaged models were not trained on is replayed with both anomaly
  models connected. The models are fitted once from the training bearings when the workspace
  has none.

A dataset that is missing or incomplete is never replaced by another one.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zipfile import BadZipFile, ZipFile

from industrial_phm.runtime.operations_web_setup import SourceControlConflict
from industrial_phm.runtime.operations_workspace import OperationsWorkspace

if TYPE_CHECKING:
    from industrial_phm.adapters.aihub_power_history import PowerHistoryBinding

AIHUB_ARCHIVES = Path("raw/aihub/239/archives")
XJTU_SOURCE = Path("interim/xjtu-sy/XJTU-SY_Bearing_Datasets")
_SCHEMA = "industrial-phm-public-dataset-jobs-v1"
_LOGGER = logging.getLogger(__name__)
# Local source time of a whole member; selection bounds, not claimed record times.
_WHOLE_MEMBER = (datetime(1900, 1, 1), datetime(2200, 1, 1))
_SPLITS = {"training": "학습용", "validation": "검증용"}
_PROGRESS_WRITE_SECONDS = 1.0


class DatasetImportError(RuntimeError):
    """An import that cannot proceed; ``code`` is the bounded reason shown on screen."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class PublicDataset:
    dataset_id: str
    kind: str
    asset_id: str
    path: Path
    member: str | None = None
    description: Mapping[str, object] = field(default_factory=dict)
    source_id: str | None = None


def _source_files(item: PublicDataset) -> tuple[Path, ...]:
    if item.kind == "aihub-239":
        return (item.path,)
    from industrial_phm.adapters import list_xjtu_acquisition_files

    return tuple(f.path for f in list_xjtu_acquisition_files(item.path, item.asset_id))


def _source_signature(item: PublicDataset) -> str:
    """Cheap change detection for a previously hashed source, including file replacement.

    ctime and inode also catch same-size edits with a restored mtime. A signature change
    invalidates completion; only the worker hashes bytes and establishes a source version.
    """
    files = []
    for path in _source_files(item):
        stat = path.stat()
        files.append(
            (
                str(path.resolve()),
                stat.st_dev,
                stat.st_ino,
                stat.st_size,
                stat.st_mtime_ns,
                stat.st_ctime_ns,
            )
        )
    return hashlib.sha256(json.dumps(files).encode()).hexdigest()


def _source_digest(item: PublicDataset) -> str:
    from industrial_phm.application.acquisition_snapshot import file_sha256

    if item.kind == "aihub-239":
        return file_sha256(item.path)
    # XJTU evidence retains absolute file references; moving identical bytes needs a new
    # stream too, otherwise an idempotent replay would keep the now-missing old path.
    files = [(str(path.resolve()), file_sha256(path)) for path in _source_files(item)]
    return hashlib.sha256(json.dumps(files).encode()).hexdigest()


# 서명이 달라진 원본의 내용 다이제스트, 프로세스마다 (데이터셋, 서명)당 한 번만 계산한다.
_DIGESTS: dict[tuple[str, str], str] = {}


def _same_content(item: PublicDataset, signature: str, recorded: object) -> bool:
    """Whether a source whose signature moved still holds the bytes the import hashed.

    The signature carries file identities (device, inode, ctime) that a container restart or a
    re-mounted folder changes without touching a byte; it is the cheap check, the recorded
    content digest is the truth. Only a moved signature is hashed, once per process.
    """
    if not isinstance(recorded, str):
        return False
    key = (item.dataset_id, signature)
    if key not in _DIGESTS:
        try:
            _DIGESTS[key] = _source_digest(item)
        except OSError, ValueError:
            return False
    return _DIGESTS[key] == recorded


def datasets_root() -> Path:
    """The folder that holds prepared public datasets; ``data/`` unless configured."""
    return Path(os.environ.get("INDUSTRIAL_PHM_DATASETS_DIR", "data"))


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _equipment(stem: str) -> str:
    """``3.공기압축기`` → ``공기압축기``; ``1.펌프_일반모터`` → ``펌프·일반모터``."""
    return re.sub(r"^\d+\.", "", stem).replace("_", "·")


_IDENTITY_CACHE: dict[tuple[str, int, int, int, int], dict[str, tuple[str, str]]] = {}
_CACHE_LOCK = threading.Lock()


def _identities(archive: Path, index: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    """Device identifiers per member, reread only when the archive file changes.

    Reading every member's head of a few hundred members took about 5 s on a container's
    mounted folder, so the supervisor keeps an index in the workspace across restarts.
    """
    from industrial_phm.adapters.aihub_power import read_power_member_identities

    stat = archive.stat()
    key = (str(archive.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
    with _CACHE_LOCK:
        held = _IDENTITY_CACHE.get(key)
    if held is None:
        entry = index.get(key[0])
        if (
            isinstance(entry, dict)
            and (
                entry.get("size"),
                entry.get("mtime_ns"),
                entry.get("ctime_ns"),
                entry.get("inode"),
            )
            == key[1:]
            and isinstance(entry.get("members"), dict)
        ):
            held = {member: (str(ids[0]), str(ids[1])) for member, ids in entry["members"].items()}
        else:
            held = read_power_member_identities(archive)
        with _CACHE_LOCK:
            _IDENTITY_CACHE[key] = held
    return held


_NAMEPLATE_CACHE: dict[tuple[str, int, int], dict[tuple[str, str], Any]] = {}
# 3상 유도전동기의 정격 전류를 명판 용량과 전압으로 어림할 때 쓰는 역률과 효율. 명판에 정격 전류가
# 없을 때 현장에서 쓰는 어림이다(380 V에서 1 kW에 약 2 A).
_RATED_POWER_FACTOR = 0.85
_RATED_EFFICIENCY = 0.9
_ASSET = re.compile(r"^(?P<equipment>.+) (?P<device>\d+)(?:-(?P<board>\d+))?$")


def _significant(number: float) -> float:
    """Two significant digits, as an estimate is said: 302 → 300, 171 → 170."""
    if number <= 0:
        return number
    digits = 10 ** (len(str(int(number))) - 2) if number >= 100 else 1
    return round(number / digits) * digits


def asset_nameplate(asset_id: str, root: Path | None = None) -> dict[str, Any] | None:
    """The nameplate of an AI-Hub asset from the label archives of its equipment group.

    Rated capacity and voltage give the rated current only as an estimate: the nameplate of the
    labels has no current, so it is worked out with a usual power factor and efficiency, and
    the estimate says so.

    Args:
        asset_id: The asset, as an AI-Hub import names it ("공기압축기 5650").
        root: The datasets folder; ``datasets_root()`` when None.

    Returns:
        Vendor, year, capacity (kW), voltage (V) and the estimated rated current (A), or None
        when no label archive describes the asset.
    """
    from industrial_phm.adapters.aihub_power import read_label_nameplates

    match = _ASSET.match(asset_id)
    if match is None:
        return None
    key = (match["device"], match["board"] or "1")
    root = root or datasets_root()
    for archive in sorted((root / AIHUB_ARCHIVES).glob("*/label/*.zip")):
        if _equipment(archive.stem) != match["equipment"]:
            continue
        try:
            stat = archive.stat()
            cache = (str(archive.resolve()), stat.st_size, stat.st_mtime_ns)
            with _CACHE_LOCK:
                held = _NAMEPLATE_CACHE.get(cache)
            if held is None:
                held = dict(read_label_nameplates(archive))
                with _CACHE_LOCK:
                    _NAMEPLATE_CACHE[cache] = held
        except OSError, ValueError, RuntimeError, BadZipFile:
            continue
        plate = held.get(key)
        if plate is None:
            continue
        current = (
            _significant(
                plate.capacity_kw
                * 1000
                / (3**0.5 * plate.voltage_v * _RATED_POWER_FACTOR * _RATED_EFFICIENCY)
            )
            if plate.capacity_kw and plate.voltage_v
            else None
        )
        return {
            "vendor": plate.vendor,
            "year": plate.year,
            "capacity_kw": plate.capacity_kw,
            "voltage_v": plate.voltage_v,
            "rated_current_a": current,
            "rated_current_basis": f"정격 {plate.capacity_kw:g} kW·{plate.voltage_v:g} V에서 "
            f"역률 {_RATED_POWER_FACTOR}·효율 {_RATED_EFFICIENCY}로 어림"
            if current
            else None,
        }
    return None


def _archives(root: Path) -> list[Path]:
    return sorted((root / AIHUB_ARCHIVES).glob("*/raw/*.zip"))


def _read_index(workspace: OperationsWorkspace | None) -> dict[str, Any]:
    if workspace is None:
        return {}
    try:
        data = json.loads(workspace.public_dataset_index_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def write_public_dataset_index(workspace: OperationsWorkspace, root: Path | None = None) -> None:
    """Record each archive's member devices, so a restarted Web lists them at once."""
    root = root or datasets_root()
    index: dict[str, object] = {}
    for archive in _archives(root):
        try:
            identities = _identities(archive, {})
            stat = archive.stat()
        except OSError, ValueError, RuntimeError, BadZipFile:
            continue
        index[str(archive.resolve())] = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "ctime_ns": stat.st_ctime_ns,
            "inode": stat.st_ino,
            "members": {member: list(ids) for member, ids in identities.items()},
        }
    target = workspace.public_dataset_index_path
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, target)


def _aihub_datasets(root: Path, index: Mapping[str, Any]) -> list[PublicDataset]:
    found = []
    for archive in _archives(root):
        split = archive.parent.parent.name
        equipment = _equipment(archive.stem)
        try:
            identities = _identities(archive, index)
            with ZipFile(archive) as opened:
                sizes = {info.filename: info.file_size for info in opened.infolist()}
        except OSError, ValueError, RuntimeError, BadZipFile:
            # An unreadable archive is left out rather than listed with guessed devices.
            continue
        for member, (device, board) in sorted(
            identities.items(), key=lambda item: (len(item[1][0]), item[1])
        ):
            found.append(
                PublicDataset(
                    dataset_id=f"aihub239:{split}:{archive.name}:{member}",
                    kind="aihub-239",
                    asset_id=f"{equipment} {device}" + ("" if board == "1" else f"-{board}"),
                    path=archive,
                    member=member,
                    description={
                        "equipment": equipment,
                        "split": _SPLITS.get(split, split),
                        "device_id": device,
                        "device_board_id": board,
                        "bytes": sizes.get(member),
                    },
                )
            )
    return found


def _xjtu_datasets(root: Path) -> list[PublicDataset]:
    from industrial_phm.adapters import list_xjtu_acquisition_files
    from industrial_phm.demo.xjtu_models import held_out_bearings

    source = root / XJTU_SOURCE
    if not source.is_dir():
        return []
    found = []
    for bearing in held_out_bearings():
        try:
            files = list_xjtu_acquisition_files(source, bearing)
        except OSError, ValueError:
            continue
        if not files:
            continue
        first = files[0]
        found.append(
            PublicDataset(
                dataset_id=f"xjtu-sy:{bearing}",
                kind="xjtu-sy",
                asset_id=bearing,
                path=source,
                description={
                    "bearing": bearing,
                    "rotational_speed_hz": first.rotational_speed_hz,
                    "radial_load_kn": first.radial_load_kn,
                    "acquisitions": len(files),
                },
            )
        )
    return found


def find_public_datasets(
    root: Path | None = None, workspace: OperationsWorkspace | None = None
) -> list[PublicDataset]:
    """Every importable dataset under the datasets folder, AI-Hub first."""
    root = root or datasets_root()
    if not root.is_dir():
        return []
    return [*_aihub_datasets(root, _read_index(workspace)), *_xjtu_datasets(root)]


def read_public_dataset_jobs(workspace: OperationsWorkspace) -> dict[str, dict[str, object]]:
    try:
        data = json.loads(workspace.public_dataset_job_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    jobs = data.get("jobs") if isinstance(data, dict) and data.get("schema") == _SCHEMA else None
    return (
        {key: value for key, value in jobs.items() if isinstance(value, dict)}
        if isinstance(jobs, dict)
        else {}
    )


def _aihub_source(dataset_id: str, description: Mapping[str, object]) -> str:
    """The history source of one member: its split and device, so the same device in the
    training and validation archives stays two sources of one asset."""
    split = dataset_id.split(":")[1]
    return f"aihub239-{split}-{description['device_id']}-{description['device_board_id']}"


def _base_source(item: PublicDataset) -> str:
    from industrial_phm.demo.xjtu_models import XJTU_DEMO_SOURCE_ID

    return (
        _aihub_source(item.dataset_id, item.description)
        if item.kind == "aihub-239"
        else XJTU_DEMO_SOURCE_ID
    )


def _stored(
    workspace: OperationsWorkspace, assets: set[str]
) -> tuple[set[tuple[str, str]], dict[tuple[str, str], int]]:
    """Stored (asset, source) history among ``assets``, and acquisitions per XJTU-SY bearing."""
    from industrial_phm.application.acquisition_snapshot import SqliteAcquisitionSnapshotRepository
    from industrial_phm.demo.xjtu_models import XJTU_DEMO_SOURCE_ID
    from industrial_phm.history import DuckLakeAssetHistory, DuckLakeAssetHistoryConfig

    sources: set[tuple[str, str]] = set()
    if workspace.history_catalog_path.is_file():
        history = DuckLakeAssetHistory(
            DuckLakeAssetHistoryConfig(workspace.history_catalog_path, workspace.history_data_path)
        )
        # A device in both archives is one asset; whether a member is stored is its source's.
        for summary in history.list_history_assets():
            if summary.asset_id in assets:
                sources |= {
                    (summary.asset_id, stream.source_id)
                    for stream in history.list_history_streams(summary.asset_id)
                }
    replayed: dict[tuple[str, str], int] = {}
    snapshots = SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path)
    for stream in snapshots.list_streams():
        if stream.source_id == XJTU_DEMO_SOURCE_ID or stream.source_id.startswith(
            XJTU_DEMO_SOURCE_ID + "-"
        ):
            replayed[(stream.asset_id, stream.source_id)] = stream.ordinal
    return sources, replayed


def list_public_datasets(
    workspace: OperationsWorkspace, root: Path | None = None
) -> dict[str, object]:
    """What the Web may offer to import, whether each is already stored, and the jobs."""
    root = root or datasets_root()
    datasets = find_public_datasets(root, workspace)
    try:
        sources, replayed = _stored(
            workspace, {item.asset_id for item in datasets if item.kind == "aihub-239"}
        )
    except OSError, ValueError, RuntimeError:
        sources, replayed = set(), {}
    jobs = read_public_dataset_jobs(workspace)
    items = []
    for item in datasets:
        job = jobs.get(item.dataset_id)
        base = _base_source(item)
        source_id = str(job.get("source_id", base)) if job else base
        streams = sources if item.kind == "aihub-239" else set(replayed)
        present = any(
            asset == item.asset_id and (source == base or source.startswith(base + "-"))
            for asset, source in streams
        )
        previous_signature = job.get("source_signature") if job else None
        try:
            signature = _source_signature(item) if previous_signature is not None else None
        except OSError, ValueError:
            signature = None
        matches = signature is not None and (
            previous_signature == signature
            or (job is not None and _same_content(item, signature, job.get("source_digest")))
        )
        verified = matches and job is not None and isinstance(job.get("source_digest"), str)
        changed = previous_signature is not None and not matches
        # A success belongs to one source version, not just a stable dataset name.
        completed = job is not None and job.get("state") == "succeeded" and verified
        if item.kind == "aihub-239":
            stored = (item.asset_id, source_id) in sources and completed
        else:
            expected = item.description["acquisitions"]
            complete = (
                isinstance(expected, int)
                and replayed.get((item.asset_id, source_id), 0) >= expected
            )
            stored = complete and completed
        items.append(
            {
                "dataset_id": item.dataset_id,
                "kind": item.kind,
                "asset_id": item.asset_id,
                "stored": stored,
                "partial": present and not stored,
                "source_changed": changed,
                **item.description,
            }
        )
    return {
        "schema_version": 1,
        "available": root.is_dir(),
        "items": items,
        "jobs": jobs,
        "meaning": "public-datasets-found-in-the-datasets-folder-not-imported-evidence",
    }


def _aihub_binding(item: PublicDataset, source_id: str) -> PowerHistoryBinding:
    # Part of every batch ID: a change here stops reruns from recovering stored batches.
    from industrial_phm.adapters.aihub_power_history import PowerHistoryBinding

    return PowerHistoryBinding(
        source_id=source_id,
        asset_id=item.asset_id,
        device_id=str(item.description["device_id"]),
        device_board_id=str(item.description["device_board_id"]),
        timezone="Asia/Seoul",
        identity_evidence="AI-Hub 239 원천 JSON의 DEVICE_ID·DEVICE_BD_ID; 실제 설비 확인 전",
        timezone_evidence="원본 시각에 시간대 표기가 없어 국내 구축 데이터로 보고 KST로 가정",
        version="research-v1",
    )


def _import_aihub(
    workspace: OperationsWorkspace,
    item: PublicDataset,
    progress: Callable[[int], None],
    *,
    read_progress: Callable[[int, int], None] | None = None,
) -> None:
    from industrial_phm.history import DuckLakeAssetHistory, DuckLakeAssetHistoryConfig
    from industrial_phm.runtime.aihub_history_import import import_history
    from industrial_phm.runtime.operations_web_file_history import (
        BACKGROUND_CATALOG_WAIT_SECONDS,
        HISTORY_WRITE_LOCK,
    )

    binding = _aihub_binding(
        item, item.source_id or _aihub_source(item.dataset_id, item.description)
    )
    assert item.member is not None
    history = DuckLakeAssetHistory(
        DuckLakeAssetHistoryConfig(
            workspace.history_catalog_path,
            workspace.history_data_path,
            catalog_lock_timeout_seconds=BACKGROUND_CATALOG_WAIT_SECONDS,
        )
    )
    with HISTORY_WRITE_LOCK:
        import_history(
            item.path,
            item.member,
            binding,
            *_WHOLE_MEMBER,
            history,
            progress=progress,
            read_progress=read_progress,
        )


def _holds_source(
    workspace: OperationsWorkspace, item: PublicDataset, source_id: str, digest: str
) -> bool:
    """Whether ``source_id`` already holds exactly this dataset's current bytes."""
    if item.kind == "aihub-239":
        from industrial_phm.history import DuckLakeAssetHistory, DuckLakeAssetHistoryConfig
        from industrial_phm.runtime.aihub_history_import import holds_selection
        from industrial_phm.runtime.operations_web_file_history import (
            BACKGROUND_CATALOG_WAIT_SECONDS,
            HISTORY_WRITE_LOCK,
        )

        assert item.member is not None
        history = DuckLakeAssetHistory(
            DuckLakeAssetHistoryConfig(
                workspace.history_catalog_path,
                workspace.history_data_path,
                catalog_lock_timeout_seconds=BACKGROUND_CATALOG_WAIT_SECONDS,
            )
        )
        with HISTORY_WRITE_LOCK:
            # An AI-Hub source digest is the archive's own SHA-256.
            return holds_selection(
                item.path,
                item.member,
                _aihub_binding(item, source_id),
                *_WHOLE_MEMBER,
                history,
                archive_digest=digest,
            )
    from industrial_phm.adapters import list_xjtu_acquisition_files
    from industrial_phm.application.acquisition_snapshot import (
        SqliteAcquisitionSnapshotRepository,
        file_sha256,
    )

    snapshots = SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path)
    files = {
        f.acquisition_index: f.path.resolve()
        for f in list_xjtu_acquisition_files(item.path.resolve(), item.asset_id)
    }
    latest = snapshots.latest(source_id, item.asset_id)
    if latest is None:
        return False
    stored_ordinals = {
        ordinal
        for ordinal, _ in snapshots.ordinals_between(source_id, item.asset_id, 1, latest.ordinal)
    }
    if stored_ordinals != set(files):
        return False
    for ordinal, path in files.items():
        stored = snapshots.get(source_id, item.asset_id, ordinal)
        # The replay keeps a stored path, so moved identical bytes do not qualify either.
        if stored is None or stored.file_path != path or stored.sha256 != file_sha256(path):
            return False
    return True


def _target_source(
    workspace: OperationsWorkspace,
    item: PublicDataset,
    digest: str,
    previous: Mapping[str, object] | None,
) -> str:
    """The source an import of these bytes writes to.

    A source version is the base source ID with the content digest. Web imports made before
    imports recorded a digest stored the bare base ID; when that stream provably holds these
    bytes it takes their digest, instead of the same records being stored again beside it.

    Args:
        workspace: Workspace the import writes to.
        item: Dataset being imported.
        digest: Content digest of the dataset's current bytes.
        previous: The dataset's job before this import started, if any.

    Returns:
        The source ID to import into.
    """
    base = _base_source(item)
    versioned = f"{base}-{digest}"
    if previous is None:
        return versioned
    if previous.get("source_digest") == digest and previous.get("source_id") in (base, versioned):
        # Continues the stream an earlier attempt chose for the same bytes.
        return str(previous["source_id"])
    if "source_digest" not in previous and _holds_source(workspace, item, base, digest):
        return base
    return versioned


def _code_revision() -> str | None:
    configured = os.environ.get("INDUSTRIAL_PHM_CODE_REVISION", "").strip()
    if configured:
        return configured
    from industrial_phm.commands.phm import _checkout_revision

    return _checkout_revision()


def _import_xjtu(
    workspace: OperationsWorkspace,
    item: PublicDataset,
    progress: Callable[[int], None],
    step: Callable[[str], None],
) -> None:
    from industrial_phm.application.acquisition_snapshot import SqliteAcquisitionSnapshotRepository
    from industrial_phm.demo.xjtu_models import (
        IFOREST_RECIPE,
        XJTU_DEMO_SOURCE_ID,
        XjtuModelDemoConfig,
        existing_packages,
        fit_xjtu_package,
    )
    from industrial_phm.demo.xjtu_snapshot_replay import replay_xjtu_bearing
    from industrial_phm.runtime.operations_web_phm_models import create_phm_binding

    package = existing_packages(workspace.models_path).get(IFOREST_RECIPE)
    if package is None:
        step("models")
        revision = _code_revision()
        evidence = Path(os.environ.get("INDUSTRIAL_PHM_EVIDENCE_DIR", "docs/research/results"))
        if not evidence.is_dir():
            raise DatasetImportError("models-unavailable")
        if revision is None:
            # 모델에는 만든 코드의 커밋을 남긴다.
            # 커밋하지 않은 변경이 있으면 그 커밋을 정할 수 없다.
            raise DatasetImportError("code-revision-unknown")
        preset = XjtuModelDemoConfig(
            source=item.path,
            workspace=workspace.root,
            bearing=item.asset_id,
            evidence_root=evidence,
            code_revision=revision,
        )
        try:
            package = fit_xjtu_package(preset, workspace, revision, lambda _: None)
        except ValueError as error:
            raise DatasetImportError("source-incomplete") from error
    source_id = item.source_id or XJTU_DEMO_SOURCE_ID
    create_phm_binding(
        workspace,
        package_id=package,
        source_id=source_id,
        asset_id=item.asset_id,
        recorded_replay=True,
    )
    step("replay")
    delivered = 0

    def counted(_snapshot: object) -> None:
        nonlocal delivered
        delivered += 1
        progress(delivered)

    replay_xjtu_bearing(
        SqliteAcquisitionSnapshotRepository(workspace.acquisition_snapshot_path),
        item.path,
        asset_id=item.asset_id,
        source_id=source_id,
        interval_seconds=0.0,
        on_delivered=counted,
    )


def _failure(error: Exception) -> str:
    if isinstance(error, DatasetImportError):
        return error.code
    if isinstance(error, RuntimeError) and "extra" in str(error):
        return "reader-unavailable"
    # 기록 저장소를 오래 기다리다 멈춘 것은 원본 파일 문제가 아니다.
    # TimeoutError도 OSError라 먼저 가른다.
    if isinstance(error, TimeoutError):
        return "store-busy"
    if isinstance(error, (OSError, FileNotFoundError)):
        return "dataset-unavailable"
    return "import-failed"


def _failure_detail(error: BaseException) -> str:
    """The kinds of error behind a failure and what caused them, without their messages.

    A message can carry file paths or values, so the job keeps only class names and OS error
    codes; the whole traceback goes to the operations log.
    """
    parts: list[str] = []
    seen: BaseException | None = error
    while seen is not None and len(parts) < 3:
        name = type(seen).__name__
        if isinstance(seen, OSError) and seen.errno is not None:
            name += " " + errno.errorcode.get(seen.errno, str(seen.errno))
        parts.append(name)
        seen = seen.__cause__ or seen.__context__
    return " ← ".join(parts)


class PublicDatasetJobs:
    """At most one import at a time, owned by the supervisor like FILE history jobs."""

    def __init__(self, workspace: Path, *, root: Path | None = None) -> None:
        self._workspace = OperationsWorkspace(workspace)
        self._root = root
        self._lock = threading.Lock()
        self._closed = False
        self._thread: threading.Thread | None = None
        self._written = 0.0
        # A new supervisor generation cannot be continuing an earlier thread.
        self._jobs = {
            key: (
                {**job, "state": "interrupted", "finished_at": _now()}
                if job.get("state") == "running"
                else job
            )
            for key, job in read_public_dataset_jobs(self._workspace).items()
        }
        if self._jobs:
            self._write()
        # The Web lists the archives from this index after a restart instead of rereading them.
        threading.Thread(target=self._index, name="public-dataset-index", daemon=True).start()

    def _index(self) -> None:
        # A missing index only makes the next listing slower; it is never required.
        with contextlib.suppress(OSError, ValueError, RuntimeError, BadZipFile):
            write_public_dataset_index(self._workspace, self._root)

    def start(self, payload: dict[str, object]) -> dict[str, object]:
        """Check the selection synchronously, then import on a supervisor thread."""
        if set(payload) != {"dataset_id"} or not isinstance(payload["dataset_id"], str):
            raise ValueError("unexpected public dataset fields")
        dataset_id = payload["dataset_id"]
        with self._lock:
            if self._closed:
                raise SourceControlConflict("public dataset owner is shutting down")
            running = next(
                (key for key, job in self._jobs.items() if job.get("state") == "running"), None
            )
            if running == dataset_id:
                return self._view(dataset_id)
            if running is not None:
                raise SourceControlConflict("another public dataset import is running")
            item = next(
                (
                    d
                    for d in find_public_datasets(self._root, self._workspace)
                    if d.dataset_id == dataset_id
                ),
                None,
            )
            if item is None:
                raise ValueError("unknown public dataset")
            previous = self._jobs.get(dataset_id)
            self._jobs[dataset_id] = {
                "kind": item.kind,
                "asset_id": item.asset_id,
                "state": "running",
                "step": "history" if item.kind == "aihub-239" else "replay",
                "done": 0,
                "started_at": _now(),
                "source_signature": _source_signature(item),
            }
            self._write()
            self._thread = threading.Thread(
                target=self._execute, args=(item, previous), name="public-dataset-import"
            )
            self._thread.start()
            return self._view(dataset_id)

    def _update(self, dataset_id: str, *, force: bool = False, **fields: object) -> None:
        with self._lock:
            self._jobs[dataset_id] = {**self._jobs[dataset_id], **fields}
            if force or time.monotonic() - self._written >= _PROGRESS_WRITE_SECONDS:
                self._write()

    def _execute(self, item: PublicDataset, previous: Mapping[str, object] | None) -> None:
        key = item.dataset_id
        started = time.monotonic()

        def progress(done: int) -> None:
            self._update(key, done=done)

        def step(name: str) -> None:
            self._update(key, step=name, force=True)

        def read_progress(read: int, total: int) -> None:
            nonlocal started
            if read == 0:
                started = time.monotonic()
            elapsed = time.monotonic() - started
            remaining = (
                round((total - read) / read * elapsed)
                if 0 < read < total and read / total >= 0.05 and elapsed >= 10
                else None
            )
            self._update(key, input_read=read, input_total=total, remaining_seconds=remaining)

        try:
            signature = self._jobs[key]["source_signature"]
            digest = _source_digest(item)
            if _source_signature(item) != signature:
                raise DatasetImportError("source-changed")
            item = replace(item, source_id=_target_source(self._workspace, item, digest, previous))
            self._update(key, force=True, source_id=item.source_id, source_digest=digest)
            if item.kind == "aihub-239":
                _import_aihub(self._workspace, item, progress, read_progress=read_progress)
            else:
                _import_xjtu(self._workspace, item, progress, step)
            if _source_signature(item) != signature:
                raise DatasetImportError("source-changed")
            update: dict[str, object] = {"state": "succeeded"}
        except Exception as error:  # A job records a bounded failure code and error kinds.
            code = _failure(error)
            # A failure that does not repeat on a retry is still explained by the log.
            _LOGGER.warning(
                "Public dataset import failed: %s (%s) at step %s after %s",
                key,
                code,
                self._jobs[key].get("step"),
                self._jobs[key].get("done"),
                exc_info=error,
            )
            update = {"state": "failed", "failure": code, "failure_detail": _failure_detail(error)}
        self._update(key, force=True, finished_at=_now(), **update)

    def _view(self, dataset_id: str) -> dict[str, object]:
        return {
            "schema_version": 1,
            "dataset_id": dataset_id,
            **self._jobs[dataset_id],
            "meaning": "background-public-dataset-import-status-not-history-evidence",
        }

    def _write(self) -> None:
        target = self._workspace.public_dataset_job_path
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(
            json.dumps({"schema": _SCHEMA, "jobs": self._jobs}, sort_keys=True), encoding="utf-8"
        )
        os.replace(temporary, target)
        self._written = time.monotonic()

    def close(self) -> None:
        """Let an in-flight import finish before the supervisor lease is released."""
        with self._lock:
            self._closed = True
            thread = self._thread
        if thread is not None:
            thread.join()
