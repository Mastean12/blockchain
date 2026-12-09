"""Create and hash the approved DS1/DS2 split, arrays and client manifests."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
from pathlib import Path
from typing import Any

import numpy as np
import wfdb

from scripts.preprocess_mitdb_phase3 import (
    DEFAULT_DATA_DIR,
    MAPPING_PATH,
    _extract_split,
    _read_split_inputs,
    sha256_file,
)
from src.data.aami_mapping import load_mapping
from src.data.ds1ds2 import (
    DS1DS2_EXCLUSIONS,
    DS1DS2_RECORDS,
    EXPECTED_ANNOTATIONS,
    build_client_partitions,
    validate_ds1ds2_splits,
    with_manifest_hash,
)
from src.data.phase3_pipeline import CLASS_ORDER, SPLIT_ORDER, fit_standardization, standardize_windows

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SPLIT_DIRECTORY = PROJECT_ROOT / "data" / "splits" / "ds1ds2"
PROCESSED_DIRECTORY = PROJECT_ROOT / "data" / "processed" / "ds1ds2"
AUDIT_SUMMARY = PROJECT_ROOT / "docs" / "data_and_labels" / "MITBIH_AUDIT_SUMMARY.json"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_text(encoding="utf-8") != encoded:
            raise FileExistsError(f"Refusing to overwrite a different DS1/DS2 manifest: {path}")
        return
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(encoded, encoding="utf-8")
    temporary.replace(path)


def _save_array_once(path: Path, values: np.ndarray) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("wb") as file:
        np.save(file, values, allow_pickle=False)
    temporary_hash = sha256_file(temporary)
    if path.exists():
        if sha256_file(path) != temporary_hash:
            temporary.unlink()
            raise FileExistsError(f"Refusing to overwrite a different DS1/DS2 array: {path}")
        temporary.unlink()
    else:
        temporary.replace(path)
    return temporary_hash


def prepare_ds1ds2(data_dir: Path = DEFAULT_DATA_DIR) -> dict[str, Any]:
    mapping = load_mapping(MAPPING_PATH)
    if mapping.status != "research_lead_approved":
        raise ValueError(f"Mapping is not approved: {mapping.status}")
    validate_ds1ds2_splits(DS1DS2_RECORDS)
    with AUDIT_SUMMARY.open(encoding="utf-8") as file:
        audit = json.load(file)
    split_details: dict[str, Any] = {}
    raw_arrays: dict[str, dict[str, np.ndarray]] = {}
    for split_name in SPLIT_ORDER:
        _, annotation_counts, _, _ = _read_split_inputs(
            split_name,
            list(DS1DS2_RECORDS[split_name]),
            data_dir,
            mapping,
        )
        if annotation_counts != EXPECTED_ANNOTATIONS[split_name]:
            raise ValueError(
                f"{split_name} pre-boundary annotation counts differ from the approved "
                f"protocol: {annotation_counts}"
            )
        arrays, details = _extract_split(
            split_name,
            list(DS1DS2_RECORDS[split_name]),
            data_dir,
            mapping,
            EXPECTED_ANNOTATIONS[split_name],
        )
        split_details[split_name] = details
        raw_arrays[split_name] = arrays

    mean, standard_deviation = fit_standardization(raw_arrays["train"]["x"])
    PROCESSED_DIRECTORY.mkdir(parents=True, exist_ok=True)
    artifact_hashes: dict[str, str] = {}
    for split_name in SPLIT_ORDER:
        arrays = raw_arrays[split_name]
        arrays["x"] = standardize_windows(arrays["x"], mean, standard_deviation)
        for key, values in arrays.items():
            path = PROCESSED_DIRECTORY / f"{split_name}_{key}.npy"
            artifact_hashes[path.name] = _save_array_once(path, values)

    with (data_dir / "SHA256SUMS.txt").open(encoding="utf-8") as file:
        raw_checksum_hash = hashlib.sha256(file.read().encode("utf-8")).hexdigest()
    split_payload: dict[str, Any] = {
        "schema_version": 1,
        "dataset": "MIT-BIH Arrhythmia Database",
        "dataset_version": "1.0.0",
        "raw_archive_sha256": audit["archive_sha256"],
        "raw_sha256sums_file_sha256": raw_checksum_hash,
        "mapping_config_sha256": sha256_file(MAPPING_PATH),
        "mapping_status": mapping.status,
        "class_order": list(CLASS_ORDER),
        "split_policy": "fixed DS1/DS2 inter-patient records, supplied by research lead",
        "split_selection_seed": None,
        "record_ids": {
            key: list(DS1DS2_RECORDS[key]) for key in SPLIT_ORDER
        },
        "record_assignments": validate_ds1ds2_splits(DS1DS2_RECORDS),
        "excluded_records": DS1DS2_EXCLUSIONS,
        "record_201_in_any_split": False,
        "record_202_grouping_note": (
            "202 is in test; 201 is excluded because it is the same person."
        ),
        "class_counts_before_boundary_drops": EXPECTED_ANNOTATIONS,
        "split_details": split_details,
    }
    split_manifest = with_manifest_hash(split_payload)
    split_path = SPLIT_DIRECTORY / "split_manifest.json"
    _write_json(split_path, split_manifest)

    partitions = build_client_partitions(
        raw_arrays["train"]["record_ids"], raw_arrays["train"]["y"], seed=42
    )
    partition_hashes: dict[str, str] = {}
    for name, document in partitions.items():
        path = SPLIT_DIRECTORY / f"clients_{name}.json"
        _write_json(path, document)
        partition_hashes[name] = document["manifest_sha256"]

    report = with_manifest_hash({
        "schema_version": 1,
        "split_manifest_sha256": split_manifest["manifest_sha256"],
        "class_order": list(CLASS_ORDER),
        "normalization": {
            "method": "global z-score",
            "fit_records": list(DS1DS2_RECORDS["train"]),
            "fit_split": "train only",
            "mean": mean,
            "standard_deviation": standard_deviation,
        },
        "preprocessing": {
            "lead": "MLII",
            "sampling_frequency_hz": 360,
            "annotation_reference": ".atr",
            "window_offsets_samples_inclusive": [-90, 162],
            "window_size": 253,
            "boundary_policy": "drop and count by class; no padding",
            "filtering": "none",
            "resampling": "none",
        },
        "split_details": split_details,
        "processed_artifact_sha256": artifact_hashes,
        "client_manifest_sha256": partition_hashes,
        "python_version": platform.python_version(),
        "wfdb_version": wfdb.__version__,
        "numpy_version": np.__version__,
    })
    report_path = SPLIT_DIRECTORY / "preprocessing_manifest.json"
    _write_json(report_path, report)
    return {
        "split_manifest": str(split_path),
        "split_manifest_sha256": split_manifest["manifest_sha256"],
        "preprocessing_manifest": str(report_path),
        "preprocessing_manifest_sha256": report["manifest_sha256"],
        "normalization_mean": mean,
        "normalization_standard_deviation": standard_deviation,
        "split_class_counts": {
            name: split_details[name]["class_counts"] for name in SPLIT_ORDER
        },
        "client_manifest_sha256": partition_hashes,
        "processed_artifact_sha256": artifact_hashes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    args = parser.parse_args()
    print(json.dumps(prepare_ds1ds2(args.data_dir), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
