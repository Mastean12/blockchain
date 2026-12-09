"""DS1/DS2-specific split and whole-record client partition policy."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

import numpy as np

from src.data.phase3_pipeline import CLASS_ORDER, SPLIT_ORDER

DS1DS2_RECORDS = {
    "train": (
        "101", "106", "108", "112", "114", "115", "116", "118", "119",
        "124", "203", "205", "208", "209", "215", "220", "230",
    ),
    "validation": ("109", "122", "207", "223"),
    "test": (
        "100", "103", "105", "111", "113", "117", "121", "123", "200",
        "202", "210", "212", "213", "214", "219", "221", "222", "228",
        "231", "232", "233", "234",
    ),
}
DS1DS2_EXCLUSIONS = {
    "102": "paced record",
    "104": "paced record",
    "107": "paced record",
    "201": "same person as test record 202; excluded rather than split separately",
    "217": "paced record",
}
EXPECTED_ANNOTATIONS = {
    "train": {"N": 35675, "S": 636, "V": 2869, "F": 397, "Q": 8},
    "validation": {"N": 8556, "S": 180, "V": 721, "F": 16, "Q": 0},
    "test": {"N": 44259, "S": 1837, "V": 3221, "F": 388, "Q": 7},
}


def canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def with_manifest_hash(payload: dict[str, Any]) -> dict[str, Any]:
    result = dict(payload)
    result["manifest_sha256"] = canonical_sha256(result)
    return result


def validate_ds1ds2_splits(
    splits: Mapping[str, list[str] | tuple[str, ...]],
) -> dict[str, str]:
    if set(splits) != set(SPLIT_ORDER):
        raise ValueError(f"Split names must be exactly {SPLIT_ORDER}")
    assigned: dict[str, str] = {}
    for split_name in SPLIT_ORDER:
        records = [str(record) for record in splits[split_name]]
        if len(records) != len(set(records)):
            raise ValueError(f"Duplicate record within {split_name} split")
        for record in records:
            if record == "201":
                raise ValueError("Record 201 is excluded from all DS1/DS2 splits")
            if record in assigned:
                raise ValueError(f"Record {record} appears in multiple splits")
            assigned[record] = split_name
    expected = {record for records in DS1DS2_RECORDS.values() for record in records}
    if set(assigned) != expected:
        raise ValueError(
            "DS1/DS2 split membership differs from the frozen protocol; "
            f"missing={sorted(expected - set(assigned), key=int)}, "
            f"unexpected={sorted(set(assigned) - expected, key=int)}"
        )
    return assigned


def _per_record_class_counts(
    record_ids: np.ndarray,
    labels: np.ndarray,
) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    ids = np.asarray(record_ids).astype(np.int64)
    y = np.asarray(labels).astype(np.int64)
    for record in sorted({str(int(value)) for value in ids}, key=int):
        mask = ids == int(record)
        counts = np.bincount(y[mask], minlength=len(CLASS_ORDER))
        result[record] = {
            class_name: int(counts[index])
            for index, class_name in enumerate(CLASS_ORDER)
        }
    return result


def _assign_five_clients(
    record_counts: dict[str, dict[str, int]],
    seed: int,
    concentration: float | None,
) -> dict[str, list[str]]:
    if len(record_counts) < 5:
        raise ValueError("At least five whole records are required for five clients")
    rng = np.random.default_rng(seed)
    records = sorted(record_counts, key=int)
    if concentration is None:
        tie_order = {record: rank for rank, record in enumerate(rng.permutation(records))}
        totals = {
            label: sum(record_counts[record][label] for record in records)
            for label in CLASS_ORDER
        }
        target = {label: totals[label] / 5 for label in CLASS_ORDER}
        records.sort(
            key=lambda record: (
                -sum(
                    record_counts[record][label] / totals[label]
                    for label in CLASS_ORDER if totals[label]
                ),
                -sum(record_counts[record].values()),
                tie_order[record],
            )
        )
    else:
        records = list(rng.permutation(records))

    clients = {f"client_{index:02d}": [] for index in range(1, 6)}
    client_counts = {client: {label: 0 for label in CLASS_ORDER} for client in clients}
    for record in records:
        if concentration is None:
            # A seeded, class-balanced greedy allocation, constrained to whole records.
            eligible = sorted(clients, key=lambda client: (len(clients[client]), client))
            minimum_record_count = len(clients[eligible[0]])
            eligible = [c for c in eligible if len(clients[c]) == minimum_record_count]
            def balance_cost(client: str) -> float:
                return sum(
                    (
                        (client_counts[client][label] + record_counts[record][label] - target[label])
                        / max(target[label], 1.0)
                    ) ** 2
                    for label in CLASS_ORDER if target[label] > 0
                )
            chosen = min(eligible, key=lambda client: (balance_cost(client), client))
        else:
            proportions = rng.dirichlet([concentration] * 5)
            scores = [
                proportions[index] / (1 + len(clients[f"client_{index + 1:02d}"]))
                for index in range(5)
            ]
            chosen = f"client_{int(np.argmax(scores)) + 1:02d}"
        clients[chosen].append(record)
        for label in CLASS_ORDER:
            client_counts[chosen][label] += record_counts[record][label]

    for client in clients:
        clients[client].sort(key=int)
    return clients


def build_client_partitions(
    record_ids: np.ndarray,
    labels: np.ndarray,
    seed: int = 42,
) -> dict[str, dict[str, Any]]:
    record_counts = _per_record_class_counts(record_ids, labels)
    specifications = {
        "iid_like": None,
        "moderate": 0.5,
        "severe": 0.1,
    }
    results: dict[str, dict[str, Any]] = {}
    for name, concentration in specifications.items():
        allocation_seed = seed
        for _ in range(10_000):
            assignment = _assign_five_clients(record_counts, allocation_seed, concentration)
            if all(assignment.values()):
                break
            allocation_seed += 1
        else:
            raise RuntimeError(f"Unable to create a non-empty {name} partition in 10,000 seeds")
        clients = []
        for client_id, records in sorted(assignment.items()):
            counts = {
                label: sum(record_counts[record][label] for record in records)
                for label in CLASS_ORDER
            }
            clients.append({
                "client_id": client_id,
                "record_ids": [int(record) for record in records],
                "record_count": len(records),
                "sample_count": sum(counts.values()),
                "class_counts": counts,
                "absent_classes": [label for label in CLASS_ORDER if counts[label] == 0],
            })
        manifest: dict[str, Any] = {
            "schema_version": 1,
            "protocol": "ds1ds2",
            "family": name,
            "dirichlet_concentration": concentration,
            "allocation_seed": allocation_seed,
            "requested_seed": seed,
            "allocation_unit": "whole training record",
            "client_count": 5,
            "clients": clients,
        }
        results[name] = with_manifest_hash(manifest)
    return results
