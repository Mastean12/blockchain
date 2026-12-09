"""Verified loading of the generated DS1/DS2 arrays and client manifests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np

from src.data.ds1ds2 import DS1DS2_RECORDS, canonical_sha256, validate_ds1ds2_splits
from src.data.phase3_pipeline import CLASS_ORDER, SPLIT_ORDER
from src.training.phase4_data import Phase4Data, SplitArrays


def _read_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as file:
        result = json.load(file)
    if not isinstance(result, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return result


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_manifest(document: dict[str, Any], label: str) -> str:
    claimed = document.get("manifest_sha256")
    payload = {key: value for key, value in document.items() if key != "manifest_sha256"}
    actual = canonical_sha256(payload)
    if claimed != actual:
        raise ValueError(f"{label} SHA-256 does not match its contents")
    return actual


def load_ds1ds2_data(
    project_root: Path,
    config: dict[str, Any],
    partition_name: str,
) -> Phase4Data:
    data_config = config["data"]
    split_path = project_root / data_config["split_manifest"]
    preprocess_path = project_root / data_config["preprocessing_manifest"]
    processed_dir = project_root / data_config["processed_directory"]
    partition_path = project_root / data_config["client_manifests"][partition_name]
    split_manifest = _read_json(split_path)
    split_hash = _verify_manifest(split_manifest, "DS1/DS2 split manifest")
    preprocess_manifest = _read_json(preprocess_path)
    preprocess_hash = _verify_manifest(preprocess_manifest, "DS1/DS2 preprocessing manifest")
    if preprocess_manifest.get("split_manifest_sha256") != split_hash:
        raise ValueError("DS1/DS2 preprocessing manifest references a different split")
    if split_manifest.get("class_order") != list(CLASS_ORDER):
        raise ValueError("DS1/DS2 class order differs from the approved five-class order")
    record_assignments = validate_ds1ds2_splits(
        {name: split_manifest["record_ids"][name] for name in SPLIT_ORDER}
    )
    if record_assignments != split_manifest.get("record_assignments"):
        raise ValueError("DS1/DS2 record assignments do not match the manifest")
    if split_manifest.get("record_201_in_any_split") is not False:
        raise ValueError("Record 201 must be explicitly excluded from every split")

    artifact_hashes = preprocess_manifest["processed_artifact_sha256"]
    splits: dict[str, SplitArrays] = {}
    seen_beats: set[tuple[int, int]] = set()
    for split_name in SPLIT_ORDER:
        arrays: dict[str, np.ndarray] = {}
        for name in ("x", "y", "record_ids", "sample_positions", "symbols"):
            file_name = f"{split_name}_{name}.npy"
            path = processed_dir / file_name
            if _sha256_file(path) != artifact_hashes.get(file_name):
                raise ValueError(f"DS1/DS2 processed artifact hash mismatch: {file_name}")
            arrays[name] = np.load(path, allow_pickle=False)
        x, y = arrays["x"], arrays["y"]
        record_ids, positions = arrays["record_ids"], arrays["sample_positions"]
        if x.ndim != 2 or x.shape[1] != int(config["input_samples"]):
            raise ValueError(f"{split_name} windows have unexpected shape {x.shape}")
        if not np.isfinite(x).all():
            raise ValueError(f"{split_name} windows contain non-finite values")
        if not (len(x) == len(y) == len(record_ids) == len(positions) == len(arrays["symbols"])):
            raise ValueError(f"{split_name} DS1/DS2 arrays have inconsistent lengths")
        if {str(int(value)) for value in np.unique(record_ids)} != set(DS1DS2_RECORDS[split_name]):
            raise ValueError(f"{split_name} array records do not match the frozen DS1/DS2 split")
        beat_ids = set(zip(record_ids.astype(np.int64).tolist(), positions.astype(np.int64).tolist()))
        if len(beat_ids) != len(record_ids) or seen_beats.intersection(beat_ids):
            raise ValueError("A source beat is duplicated across DS1/DS2 partitions")
        seen_beats.update(beat_ids)
        counts = {
            class_name: int(np.count_nonzero(y == index))
            for index, class_name in enumerate(CLASS_ORDER)
        }
        expected = preprocess_manifest["split_details"][split_name]["class_counts"]
        if counts != expected:
            raise ValueError(f"{split_name} labels do not reconcile with the preprocessing manifest")
        splits[split_name] = SplitArrays(x=x, y=y, record_ids=record_ids, sample_positions=positions)

    client_manifest = _read_json(partition_path)
    client_hash = _verify_manifest(client_manifest, f"{partition_name} client manifest")
    if client_manifest.get("family") != partition_name:
        raise ValueError("Requested client partition does not match its manifest")
    train_records = set(DS1DS2_RECORDS["train"])
    assigned: list[str] = []
    for client in client_manifest.get("clients", []):
        records = [str(record) for record in client["record_ids"]]
        if not records or set(records) - train_records:
            raise ValueError(f"{client['client_id']} is empty or contains a non-training record")
        assigned.extend(records)
    if set(assigned) != train_records or len(assigned) != len(set(assigned)):
        raise ValueError("Client manifest does not partition training records exactly once")

    return Phase4Data(
        splits=splits,
        split_manifest=split_manifest,
        client_manifest=client_manifest,
        split_manifest_sha256=split_hash,
        client_manifest_sha256=client_hash,
        preprocessing_report_sha256=preprocess_hash,
    )
