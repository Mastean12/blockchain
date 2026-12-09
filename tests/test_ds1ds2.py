"""Tests for the isolated DS1/DS2 split and client policy."""

import json
from pathlib import Path

import numpy as np
import pytest

from src.data.ds1ds2 import (
    DS1DS2_RECORDS,
    build_client_partitions,
    validate_ds1ds2_splits,
)
from src.federated.fedavg import client_split, run_federated
from src.integration.ds1ds2_runner import build_run_config, load_experiment_config
from src.training.ds1ds2_data import load_ds1ds2_data
from scripts.run_ds1ds2_all import _summary_from_per_seed_rows


def test_ds1ds2_split_has_exact_membership_and_excludes_201():
    assignments = validate_ds1ds2_splits(DS1DS2_RECORDS)

    assert len(DS1DS2_RECORDS["train"]) == 17
    assert len(DS1DS2_RECORDS["validation"]) == 4
    assert len(DS1DS2_RECORDS["test"]) == 22
    assert "201" not in assignments
    assert assignments["202"] == "test"


def test_ds1ds2_validator_rejects_record_201_in_any_partition():
    modified = {name: list(records) for name, records in DS1DS2_RECORDS.items()}
    modified["test"].append("201")

    with pytest.raises(ValueError, match="201 is excluded"):
        validate_ds1ds2_splits(modified)


def test_ds1ds2_client_partitions_are_deterministic_and_whole_record():
    records = np.repeat(np.array([101, 106, 108, 112, 114, 115, 116, 118, 119]), 2)
    labels = np.tile(np.array([0, 1]), len(records) // 2)
    first = build_client_partitions(records, labels, seed=42)
    second = build_client_partitions(records, labels, seed=42)

    assert first == second
    for manifest in first.values():
        assigned = [
            record
            for client in manifest["clients"]
            for record in client["record_ids"]
        ]
        assert sorted(assigned) == sorted(set(records.tolist()))
        assert all(client["record_ids"] for client in manifest["clients"])


def test_prepared_ds1ds2_arrays_and_clients_reconcile():
    from pathlib import Path
    import yaml

    root = Path(__file__).resolve().parents[1]
    with (root / "configs" / "ds1ds2" / "experiment.yaml").open(encoding="utf-8") as file:
        config = yaml.safe_load(file)
    data = load_ds1ds2_data(root, config, "severe")

    assert "201" not in set(data.splits["train"].record_ids.astype(str))
    assert set(np.unique(data.splits["test"].record_ids.astype(str))) == set(
        DS1DS2_RECORDS["test"]
    )


def test_summary_statistics_use_per_seed_values_and_sample_sd():
    rows = [
        {"experiment_id": "E2", "accuracy": 0.5, "macro_f1": 0.2},
        {"experiment_id": "E2", "accuracy": 0.7, "macro_f1": 0.4},
    ]

    summary = _summary_from_per_seed_rows(rows)
    by_metric = {row["metric"]: row for row in summary}

    assert by_metric["accuracy"]["mean"] == pytest.approx(0.6)
    assert by_metric["accuracy"]["sample_sd"] == pytest.approx(0.1414213562)
    assert by_metric["accuracy"]["n"] == 2


def test_federated_runner_resumes_from_last_committed_round(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    base = load_experiment_config(root)
    config = build_run_config(base, "resume_test", 42, "severe", 1, 2, True)
    data = load_ds1ds2_data(root, config, "severe")
    clients = {
        client["client_id"]: client_split(
            data, [str(record) for record in client["record_ids"]]
        )
        for client in data.client_manifest["clients"]
    }
    output = tmp_path / "run"
    output.mkdir()
    config_path = output / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    interrupted = {"value": False}

    def fake_evaluate(model, split, batch_size, device, macro_classes=None):
        per_class = {
            name: {"recall": 0.5, "precision": 0.5, "f1": 0.5, "support": 1}
            for name in ("N", "S", "V", "F", "Q")
        }
        return 0.5, {
            "macro_f1": 0.5,
            "accuracy": 0.75,
            "macro_classes_included": ["N", "S", "V", "F"],
            "per_class": per_class,
        }

    def fake_train(global_state, config, train_split, local_epochs, device, seed, proximal_mu=0.0):
        if not interrupted["value"]:
            interrupted["value"] = True
            raise RuntimeError("simulated interruption")
        return {
            "state": {key: value.clone() for key, value in global_state.items()},
            "loss": 0.5,
            "samples": len(train_split.y),
        }

    monkeypatch.setattr("src.federated.fedavg.evaluate_model", fake_evaluate)
    monkeypatch.setattr("src.federated.fedavg.train_local", fake_train)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        run_federated(
            root, config, config_path, data, clients, output, "cpu", 42
        )

    summary = run_federated(
        root, config, config_path, data, clients, output, "cpu", 42, resume=True
    )

    assert summary["rounds_executed"] == 2
    assert summary["selected_round"] == 0
    assert (output / "checkpoints" / "global_state_round_1.pt").is_file()
    assert (output / "checkpoints" / "selected_seed_42.pt").is_file()
