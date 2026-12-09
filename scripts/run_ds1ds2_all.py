"""Run the pre-registered DS1/DS2 experiment matrix or its isolated smoke suite."""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
import torch

from src.data.phase3_pipeline import CLASS_ORDER
from src.integration.ds1ds2_runner import (
    load_experiment_config,
    run_baseline_or_centralized,
    run_he_federated,
    run_standard_federated,
)
from src.training.phase4 import write_json

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_ROOT = PROJECT_ROOT / "experiments" / "logs" / "ds1ds2"
SEEDS = (42, 43, 44, 45, 46)
DP_SIGMAS = (0.5, 1.0, 2.0, 4.0)
SUMMARY_METRICS = (
    "accuracy",
    "macro_f1",
    "macro_precision_existing",
    "macro_precision_headline",
    "macro_recall",
    *(
        f"class_{class_name}_{metric}"
        for class_name in ("N", "S", "V", "F", "Q")
        for metric in ("precision", "recall", "f1", "support")
    ),
    "epsilon_client_removal",
    "epsilon_replace_one",
    "selected_round",
    "run_time_seconds",
    "he_error",
    "verification_seconds_mean",
)


def _append_error(path: Path, experiment_id: str, seed: int | None, error: BaseException) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "experiment_id": experiment_id,
        "seed": seed,
        "error_type": type(error).__name__,
        "error": str(error),
        "traceback": traceback.format_exc(),
    }
    with path.open("a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(record, sort_keys=True) + "\n")


def _run_logged(
    error_path: Path,
    experiment_id: str,
    seed: int | None,
    operation: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    try:
        return operation()
    except Exception as error:
        _append_error(error_path, experiment_id, seed, error)
        raise


def _write_once_json(path: Path, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if path.exists():
        if path.read_text(encoding="utf-8") != encoded:
            raise FileExistsError(f"Existing execution metadata differs: {path}")
        return
    write_json(path, payload)


def _condition_dir(root: Path, experiment_id: str) -> Path:
    return root / experiment_id


def _get_calibration(root: Path, seeds: tuple[int, ...], smoke: bool) -> float:
    observations: list[float] = []
    sources = []
    for seed in seeds:
        path = _condition_dir(root, "E7_clip_calibration_severe") / f"seed_{seed}" / "client_update_norms.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        for observation in document["observations"]:
            value = float(observation["norm"])
            if not np.isfinite(value) or value < 0:
                raise ValueError(f"Invalid update norm in {path}")
            observations.append(value)
        sources.append({
            "seed": seed,
            "run": f"seed_{seed}",
            "sha256": __import__("hashlib").sha256(path.read_bytes()).hexdigest(),
        })
    if not observations:
        raise ValueError("E7 produced no client-update norms; refusing to run DP")
    expected_count = (2 if smoke else 50) * 5 * len(seeds)
    if len(observations) != expected_count:
        raise ValueError(
            f"E7 has {len(observations)} client-update norms; expected {expected_count}"
        )
    clip_norm = float(np.quantile(np.asarray(observations, dtype=np.float64), 0.99))
    calibration = {
        "protocol": "ds1ds2",
        "smoke_test": smoke,
        "source_experiment": "E7_clip_calibration_severe",
        "quantile": 0.99,
        "observation_count": len(observations),
        "clip_norm": clip_norm,
        "source_runs": sources,
        "frozen_before_e9": True,
    }
    output_path = root / "clip_calibration.json"
    if output_path.exists():
        existing = json.loads(output_path.read_text(encoding="utf-8"))
        if existing != calibration:
            raise ValueError("Existing clip calibration differs; refusing to change frozen E9 C")
    else:
        write_json(output_path, calibration)
    return clip_norm


def _read_result_rows(root: Path, seeds: tuple[int, ...]) -> list[dict[str, Any]]:
    expected_experiments = [
        "E0_majority",
        "E1_centralized",
        "E2_fedavg_iid_like",
        "E3_fedavg_moderate",
        "E4_fedavg_severe",
        "E5_fedprox_severe",
        "E6_fedavg_severe_uniform",
        "E7_clip_calibration_severe",
        "E8_fedavg_he_severe",
        *(f"E9_fedavg_he_dp_sigma_{sigma:g}" for sigma in DP_SIGMAS),
    ]
    results: list[dict[str, Any]] = []
    expected = {(experiment, seed) for experiment in expected_experiments for seed in seeds}
    for experiment in expected_experiments:
        for seed in seeds:
            path = root / experiment / f"seed_{seed}" / "result.json"
            if not path.is_file():
                raise FileNotFoundError(f"Full DS1/DS2 matrix is incomplete: {path}")
            result = json.loads(path.read_text(encoding="utf-8"))
            if (result.get("experiment_id"), result.get("seed")) != (experiment, seed):
                raise ValueError(f"Run identity mismatch in {path}")
            results.append(result)
    if {(row["experiment_id"], row["seed"]) for row in results} != expected:
        raise ValueError("Full DS1/DS2 run matrix has duplicate or unexpected runs")
    return results


def _numeric(value: Any) -> float | None:
    if value in (None, ""):
        return None
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"Non-finite result value {value!r}")
    return numeric


def _summary_from_per_seed_rows(
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    summaries = []
    for experiment in sorted({str(row["experiment_id"]) for row in rows}):
        group = [row for row in rows if row["experiment_id"] == experiment]
        for metric in SUMMARY_METRICS:
            values = [
                value for row in group
                if (value := _numeric(row.get(metric))) is not None
            ]
            summaries.append({
                "experiment_id": experiment,
                "metric": metric,
                "mean": statistics.mean(values) if values else None,
                "sample_sd": statistics.stdev(values) if len(values) > 1 else None,
                "n": len(values),
            })
    return summaries


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction="raise")
        writer.writeheader()
        writer.writerows(rows)


def _make_per_seed_row(
    result: dict[str, Any],
    clip_norm: float | None,
) -> dict[str, Any]:
    metrics = result["test_metrics"]
    privacy = result.get("dp") or {}
    client_epsilon = privacy.get("epsilon_client_removal_sensitivity_C")
    replace_epsilon = privacy.get("epsilon_replace_one_sensitivity_2C")
    row: dict[str, Any] = {
        "experiment_id": result["experiment_id"],
        "seed": result["seed"],
        "sigma": privacy.get("sigma"),
        "accuracy": metrics["accuracy"],
        "macro_f1": metrics["macro_f1"],
        "macro_precision_existing": metrics.get(
            "macro_precision_existing", metrics.get("macro_precision")
        ),
        "macro_precision_headline": metrics.get(
            "macro_precision_headline",
            metrics.get("macro_precision_all_classes_zero_undefined"),
        ),
        "macro_recall": metrics["macro_recall"],
        "epsilon_client_removal": (
            client_epsilon["epsilon"] if client_epsilon else None
        ),
        "epsilon_replace_one": replace_epsilon["epsilon"] if replace_epsilon else None,
        "selected_round": result.get("selected_round"),
        "run_time_seconds": result.get(
            "execution_seconds", result.get("elapsed_seconds")
        ),
        "he_error": result.get("he_max_relative_error"),
        "verification_seconds_mean": result.get("verification_seconds_mean"),
        "clip_norm": privacy.get("clip_norm", clip_norm if result["experiment_id"].startswith("E7") else None),
        "checkpoint": result.get("checkpoint"),
        "checkpoint_sha256": result.get("checkpoint_sha256"),
        "config_sha256": result.get("config_sha256"),
    }
    for class_name in ("N", "S", "V", "F", "Q"):
        for metric in ("precision", "recall", "f1", "support"):
            row[f"class_{class_name}_{metric}"] = metrics["per_class"][class_name][metric]
    return row


def _write_final_tables(root: Path, result_rows: list[dict[str, Any]], clip_norm: float) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    output = PROJECT_ROOT / "docs" / "ds1ds2_results"
    output.mkdir(parents=True, exist_ok=True)
    per_seed = [_make_per_seed_row(result, clip_norm) for result in result_rows]
    per_seed_fields = [
        "experiment_id", "seed", "sigma", *SUMMARY_METRICS, "clip_norm",
        "checkpoint", "checkpoint_sha256", "config_sha256",
    ]
    _write_csv(output / "results_per_seed.csv", per_seed, per_seed_fields)
    summaries = _summary_from_per_seed_rows(per_seed)
    _write_csv(
        output / "results_summary.csv",
        summaries,
        ["experiment_id", "metric", "mean", "sample_sd", "n"],
    )

    with (output / "results_per_seed.csv").open(newline="", encoding="utf-8") as file:
        persisted_rows = list(csv.DictReader(file))
    recomputed = _summary_from_per_seed_rows(persisted_rows)
    with (output / "results_summary.csv").open(newline="", encoding="utf-8") as file:
        persisted_summary = list(csv.DictReader(file))
    if len(recomputed) != len(persisted_summary):
        raise ValueError("Summary row count cannot be recalculated from per-seed CSV")
    for expected, actual in zip(recomputed, persisted_summary):
        if expected["experiment_id"] != actual["experiment_id"] or expected["metric"] != actual["metric"]:
            raise ValueError("Summary keys do not reconcile with per-seed CSV")
        if int(actual["n"]) != expected["n"]:
            raise ValueError("Summary sample count does not reconcile with per-seed CSV")
        for key in ("mean", "sample_sd"):
            expected_value = expected[key]
            actual_value = _numeric(actual[key]) if actual[key] else None
            if expected_value is None:
                if actual_value is not None:
                    raise ValueError(f"Summary {key} unexpectedly defined for {expected['metric']}")
            elif actual_value is None or not math.isclose(expected_value, actual_value, rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError(f"Summary {key} does not recalculate for {expected['metric']}")

    history_rows = []
    confusion_matrices = {}
    for result in result_rows:
        experiment = result["experiment_id"]
        seed = result["seed"]
        run_dir = root / experiment / f"seed_{seed}"
        history = json.loads((run_dir / "validation_history.json").read_text(encoding="utf-8"))["history"]
        for item in history:
            history_rows.append({
                "experiment_id": experiment,
                "seed": seed,
                "round_or_epoch": item.get("round", item.get("epoch", 0)),
                "validation_macro_f1": item.get("validation_macro_f1"),
                "validation_accuracy": item.get("validation_accuracy"),
            })
        confusion_matrices[f"{experiment}_seed_{seed}"] = json.loads(
            (run_dir / "confusion_matrix.json").read_text(encoding="utf-8")
        )
    _write_csv(
        output / "history.csv",
        history_rows,
        ["experiment_id", "seed", "round_or_epoch", "validation_macro_f1", "validation_accuracy"],
    )
    write_json(output / "confusion_matrices.json", confusion_matrices)
    return per_seed, summaries


def _plot_results(root: Path, rows: list[dict[str, Any]], per_seed: list[dict[str, Any]]) -> None:
    import matplotlib.pyplot as plt
    import numpy as np

    output = PROJECT_ROOT / "docs" / "ds1ds2_results" / "figures"
    output.mkdir(parents=True, exist_ok=True)
    history_by_experiment: dict[str, dict[int, list[dict[str, Any]]]] = {}
    for result in rows:
        experiment, seed = result["experiment_id"], result["seed"]
        history = json.loads(
            (root / experiment / f"seed_{seed}" / "validation_history.json").read_text(encoding="utf-8")
        )["history"]
        history_by_experiment.setdefault(experiment, {})[seed] = history

    fig, axes = plt.subplots(2, 1, figsize=(12, 10), sharex=True)
    for axis, metric, ylabel in (
        (axes[0], "validation_macro_f1", "Validation macro-F1"),
        (axes[1], "validation_accuracy", "Validation accuracy"),
    ):
        for experiment, seeds in history_by_experiment.items():
            round_ids = sorted({
                int(item.get("round", item.get("epoch", 0)))
                for history in seeds.values() for item in history
            })
            means, deviations = [], []
            for round_id in round_ids:
                values = [
                    float(item[metric])
                    for history in seeds.values()
                    for item in history
                    if int(item.get("round", item.get("epoch", 0))) == round_id
                    and item.get(metric) is not None
                ]
                means.append(float(np.mean(values)) if values else np.nan)
                deviations.append(float(np.std(values, ddof=1)) if len(values) > 1 else 0.0)
            x = np.asarray(round_ids)
            y = np.asarray(means)
            sd = np.asarray(deviations)
            axis.plot(x, y, label=experiment)
            axis.fill_between(x, y - sd, y + sd, alpha=0.12)
        axis.set_ylabel(ylabel)
    axes[1].set_xlabel("Round (epoch for E1)")
    axes[0].set_title("DS1/DS2 training curves (mean ± sample SD)")
    axes[0].legend(fontsize=7, ncol=2)
    fig.tight_layout()
    fig.savefig(output / "training_curves.png", dpi=300)
    plt.close(fig)

    confusion_groups = [
        "E1_centralized",
        "E4_fedavg_severe",
        "E8_fedavg_he_severe",
        *(f"E9_fedavg_he_dp_sigma_{sigma:g}" for sigma in DP_SIGMAS),
    ]
    for experiment in confusion_groups:
        matrices = [
            np.asarray(
                json.loads(
                    (root / experiment / f"seed_{seed}" / "confusion_matrix.json").read_text(encoding="utf-8")
                )["matrix"],
                dtype=np.float64,
            )
            for seed in SEEDS
        ]
        normalized = [matrix / np.maximum(matrix.sum(axis=1, keepdims=True), 1) for matrix in matrices]
        mean = np.mean(normalized, axis=0)
        fig, axis = plt.subplots(figsize=(6, 5))
        image = axis.imshow(mean, vmin=0.0, vmax=1.0, cmap="Blues")
        axis.set_xticks(range(5), labels=CLASS_ORDER)
        axis.set_yticks(range(5), labels=CLASS_ORDER)
        axis.set(xlabel="Predicted class", ylabel="True class", title=f"Normalized confusion: {experiment}")
        for row in range(5):
            for col in range(5):
                axis.text(col, row, f"{mean[row, col]:.2f}", ha="center", va="center")
        fig.colorbar(image, ax=axis, label="Row proportion")
        fig.tight_layout()
        name = experiment.replace("E9_fedavg_he_dp_sigma_", "confusion_E9_sigma_")
        if not experiment.startswith("E9"):
            name = f"confusion_{experiment}"
        fig.savefig(output / f"{name}.png", dpi=300)
        plt.close(fig)

    conditions = sorted({str(row["experiment_id"]) for row in per_seed})
    fig, axis = plt.subplots(figsize=(12, 6))
    classes = ("N", "S", "V", "F", "Q")
    x = np.arange(len(classes))
    for experiment in conditions:
        group = [row for row in per_seed if row["experiment_id"] == experiment]
        means, sds = [], []
        for class_name in classes:
            values = [float(row[f"class_{class_name}_recall"]) for row in group if row[f"class_{class_name}_recall"] not in (None, "")]
            means.append(float(np.mean(values)) if values else np.nan)
            sds.append(float(np.std(values, ddof=1)) if len(values) > 1 else 0.0)
        axis.errorbar(x, means, yerr=sds, marker="o", capsize=2, label=experiment)
    axis.set_xticks(x, labels=classes)
    axis.set(ylabel="Recall", title="Per-class test recall (mean ± sample SD)")
    axis.legend(fontsize=7, ncol=2)
    fig.tight_layout()
    fig.savefig(output / "per_class_recall.png", dpi=300)
    plt.close(fig)

    e9_rows = [row for row in per_seed if str(row["experiment_id"]).startswith("E9_")]
    fig, axis = plt.subplots(figsize=(7, 5))
    for epsilon_field, label, marker in (
        ("epsilon_client_removal", "Client removal (sensitivity C)", "o"),
        ("epsilon_replace_one", "Replace-one (sensitivity 2C)", "s"),
    ):
        grouped = {}
        for row in e9_rows:
            epsilon = row.get(epsilon_field)
            if epsilon not in (None, ""):
                grouped.setdefault(float(epsilon), []).append(float(row["macro_f1"]))
        xs = sorted(grouped)
        ys = [float(np.mean(grouped[xvalue])) for xvalue in xs]
        ysd = [float(np.std(grouped[xvalue], ddof=1)) if len(grouped[xvalue]) > 1 else 0.0 for xvalue in xs]
        axis.errorbar(xs, ys, yerr=ysd, marker=marker, capsize=3, label=label)
    axis.set(xlabel="Epsilon (δ = 1e-5)", ylabel="Test macro-F1", title="DP privacy–utility")
    axis.legend()
    fig.tight_layout()
    fig.savefig(output / "privacy_utility.png", dpi=300)
    plt.close(fig)


def _write_report(root: Path, rows: list[dict[str, Any]], summaries: list[dict[str, Any]], clip_norm: float) -> None:
    output = PROJECT_ROOT / "docs" / "ds1ds2_results" / "REPORT.md"
    split = json.loads((PROJECT_ROOT / "data" / "splits" / "ds1ds2" / "split_manifest.json").read_text(encoding="utf-8"))
    clients = {
        name: json.loads((PROJECT_ROOT / "data" / "splits" / "ds1ds2" / f"clients_{name}.json").read_text(encoding="utf-8"))
        for name in ("iid_like", "moderate", "severe")
    }
    errors_path = root / "errors.jsonl"
    errors = errors_path.read_text(encoding="utf-8").splitlines() if errors_path.is_file() else []
    lines = [
        "# DS1/DS2 Thesis Experiment Results",
        "",
        "## Protocol",
        "",
        "This is the approved record/group-independent DS1/DS2 protocol. Test was evaluated only after each run's validation-selected checkpoint was frozen. No test score was used to alter a split, seed, setting, or checkpoint.",
        "",
        f"Split manifest SHA-256: `{split['manifest_sha256']}`.",
        "Train records: " + ", ".join(split["record_ids"]["train"]) + ".",
        "Validation records: " + ", ".join(split["record_ids"]["validation"]) + ".",
        "Test records: " + ", ".join(split["record_ids"]["test"]) + ".",
        "Excluded records: " + ", ".join(f"{key} ({value})" for key, value in split["excluded_records"].items()) + ".",
        "",
        "Validation records were chosen from class counts only using the closest-to-20% DS1 N/S/V class-proportion L1 criterion among qualifying four-record sets, with at least 15 F and 50 S and record 208 kept in training.",
        "The old split is replaced for the primary thesis evaluation because its test partition had no F-class beats; all old split artefacts remain unchanged.",
        "",
        "Pre-boundary annotation counts (N/S/V/F/Q):",
        "",
        "| Partition | N | S | V | F | Q |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name in ("train", "validation", "test"):
        counts = split["class_counts_before_boundary_drops"][name]
        lines.append(f"| {name} | {counts['N']} | {counts['S']} | {counts['V']} | {counts['F']} | {counts['Q']} |")
    lines += [
        "",
        f"Q has only {split['class_counts_before_boundary_drops']['test']['Q']} test beats. Class-specific scores and macro scores include all five classes; undefined per-class precision remains explicitly undefined, while the headline macro-precision counts it as zero.",
        "",
        "## Client partitions",
        "",
    ]
    for name, manifest in clients.items():
        lines.extend([
            f"### {name} (allocation seed {manifest['allocation_seed']}; alpha {manifest['dirichlet_concentration']})",
            "",
            "| Client | Records | N | S | V | F | Q |",
            "|---|---|---:|---:|---:|---:|---:|",
        ])
        for client in manifest["clients"]:
            counts = client["class_counts"]
            lines.append(
                f"| {client['client_id']} | {', '.join(map(str, client['record_ids']))} | "
                f"{counts['N']} | {counts['S']} | {counts['V']} | {counts['F']} | {counts['Q']} |"
            )
        lines.append("")
    lines += [
        "## Results",
        "",
        "Per-seed results and sample-SD summaries are in `results_per_seed.csv` and `results_summary.csv`; all summary values were recalculated from the persisted per-seed CSV before this report was written.",
        "",
        "| Experiment | Accuracy mean ± SD | Macro-F1 mean ± SD | Headline macro-precision mean ± SD | Macro-recall mean ± SD |",
        "|---|---:|---:|---:|---:|",
    ]
    summary_lookup = {(row["experiment_id"], row["metric"]): row for row in summaries}
    experiments = sorted({row["experiment_id"] for row in rows})
    for experiment in experiments:
        cells = []
        for metric in ("accuracy", "macro_f1", "macro_precision_headline", "macro_recall"):
            item = summary_lookup[(experiment, metric)]
            cells.append(
                "NA" if item["mean"] is None
                else f"{item['mean']:.4f} ± {item['sample_sd']:.4f}"
            )
        lines.append(f"| {experiment} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "HE commits SHA-256 hashes of each client's serialized ciphertext. The server recomputes and compares each commitment before aggregation, rejects mismatches/missing ciphertexts, renormalizes accepted weights, and records rejection counts and verification time. This provides ciphertext integrity relative to the ledger; it does not detect or prove dishonest update computation.",
        f"The E7 pooled 99th-percentile clip norm frozen before E9 was `{clip_norm:.12g}`.",
        "Replace-one accounting uses sensitivity 2C and effective noise multiplier sigma/2; client-removal accounting uses sensitivity C and multiplier sigma. These are separately reported; they are not interchangeable. BatchNorm running statistics are neither encrypted nor noised.",
        "",
        "## Run status and limitations",
        "",
        f"Completed runs: {len(rows)}. Full-run execution errors logged: {len(errors)}.",
    ]
    if errors:
        lines += ["", "The error log records each failed attempt, including failures later resumed successfully; consult `experiments/logs/ds1ds2/errors.jsonl`."]
    else:
        lines.append("No full-run errors were recorded.")
    lines += [
        "",
        "This is heartbeat classification conditional on expert reference annotations, not end-to-end beat detection. Whole-record assignment reduces leakage but does not establish fully patient-independent evaluation where patient identities are unavailable. MIT-BIH is a small, historical research dataset; results do not establish clinical validity. Q test support is only seven beats, so its metrics are highly uncertain.",
        "",
        "Figures are in `figures/`; confusion matrices and every validation epoch/round are in `confusion_matrices.json` and `history.csv`.",
    ]
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _run_standard_family(
    root: Path,
    base: dict[str, Any],
    error_path: Path,
    device: str,
    seeds: tuple[int, ...],
    smoke: bool,
    experiment_id: str,
    partition: str,
    *,
    method: str = "fedavg",
    proximal_mu: float | None = None,
    weighting: str = "sample_count",
    collect_update_norms: bool = False,
) -> None:
    for seed in seeds:
        output_dir = _condition_dir(root, experiment_id) / f"seed_{seed}"
        _run_logged(
            error_path,
            experiment_id,
            seed,
            lambda output_dir=output_dir, seed=seed: run_standard_federated(
                PROJECT_ROOT,
                base,
                experiment_id,
                output_dir,
                device,
                seed,
                partition,
                smoke,
                method=method,
                proximal_mu=proximal_mu,
                weighting=weighting,
                collect_update_norms=collect_update_norms,
            ),
        )


def run_matrix(root: Path, device: str, smoke: bool) -> None:
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA was requested but is unavailable; no CPU fallback is permitted")
    root.mkdir(parents=True, exist_ok=True)
    base = load_experiment_config(PROJECT_ROOT)
    seeds = (42,) if smoke else SEEDS
    error_path = root / "errors.jsonl"
    _write_once_json(root / "execution.json", {
        "protocol": "ds1ds2",
        "smoke_test": smoke,
        "device_requested": device,
        "device_resolved": device,
        "seeds": list(seeds),
        "experiment_order": [
            "E0_majority", "E1_centralized", "E2_fedavg_iid_like",
            "E3_fedavg_moderate", "E4_fedavg_severe",
            "E5_fedprox_severe", "E6_fedavg_severe_uniform",
            "E7_clip_calibration_severe", "E8_fedavg_he_severe",
            "E9_fedavg_he_dp_severe",
        ],
    })

    for experiment_id in ("E0_majority", "E1_centralized"):
        for seed in seeds:
            output_dir = _condition_dir(root, experiment_id) / f"seed_{seed}"
            _run_logged(
                error_path,
                experiment_id,
                seed,
                lambda output_dir=output_dir, seed=seed, experiment_id=experiment_id:
                run_baseline_or_centralized(
                    PROJECT_ROOT, base, experiment_id, output_dir, device, seed, smoke
                ),
            )

    _run_standard_family(
        root, base, error_path, device, seeds, smoke,
        "E2_fedavg_iid_like", "iid_like",
    )
    _run_standard_family(
        root, base, error_path, device, seeds, smoke,
        "E3_fedavg_moderate", "moderate",
    )
    _run_standard_family(
        root, base, error_path, device, seeds, smoke,
        "E4_fedavg_severe", "severe",
    )
    _run_standard_family(
        root, base, error_path, device, seeds, smoke,
        "E5_fedprox_severe", "severe", method="fedprox", proximal_mu=0.01,
    )
    _run_standard_family(
        root, base, error_path, device, seeds, smoke,
        "E6_fedavg_severe_uniform", "severe", weighting="uniform",
    )
    _run_standard_family(
        root, base, error_path, device, seeds, smoke,
        "E7_clip_calibration_severe", "severe", collect_update_norms=True,
    )

    clip_norm = _run_logged(
        error_path,
        "E7_clip_calibration_severe",
        None,
        lambda: {"clip_norm": _get_calibration(root, seeds, smoke)},
    )["clip_norm"]

    for seed in seeds:
        experiment_id = "E8_fedavg_he_severe"
        output_dir = _condition_dir(root, experiment_id) / f"seed_{seed}"
        _run_logged(
            error_path,
            experiment_id,
            seed,
            lambda output_dir=output_dir, seed=seed: run_he_federated(
                PROJECT_ROOT, base, experiment_id, output_dir, device, seed,
                sigma=None, clip_norm=None, smoke=smoke,
            ),
        )

    for sigma in DP_SIGMAS:
        experiment_id = f"E9_fedavg_he_dp_sigma_{sigma:g}"
        for seed in seeds:
            output_dir = _condition_dir(root, experiment_id) / f"seed_{seed}"
            _run_logged(
                error_path,
                experiment_id,
                seed,
                lambda output_dir=output_dir, seed=seed, experiment_id=experiment_id, sigma=sigma:
                run_he_federated(
                    PROJECT_ROOT, base, experiment_id, output_dir, device, seed,
                    sigma=sigma, clip_norm=clip_norm, smoke=smoke,
                ),
            )
    if not smoke:
        result_rows = _read_result_rows(root, seeds)
        per_seed, summaries = _write_final_tables(root, result_rows, clip_norm)
        _plot_results(root, result_rows, per_seed)
        _write_report(root, result_rows, summaries, clip_norm)
    print(f"Completed {'smoke' if smoke else 'full'} DS1/DS2 matrix at {root}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    args = parser.parse_args()
    output_root = args.output_root
    if not output_root.is_absolute():
        output_root = PROJECT_ROOT / output_root
    if args.smoke and output_root.resolve() == DEFAULT_OUTPUT_ROOT.resolve():
        output_root = output_root / "smoke"
    run_matrix(output_root.resolve(), args.device, args.smoke)


if __name__ == "__main__":
    main()
