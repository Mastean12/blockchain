"""Run full-budget FedAvg-HE or FedAvg-HE-DP integration experiments."""

import argparse
import json
import statistics
from pathlib import Path

from src.integration import run_integrated

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SEEDS = (42, 43, 44, 45, 46)
METRICS = ("accuracy", "macro_f1", "macro_precision", "macro_recall")


def _mean_sd(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"mean": None, "sd": None}
    return {
        "mean": statistics.mean(values),
        "sd": statistics.stdev(values) if len(values) > 1 else 0.0,
    }


def _summarise(results: list[dict]) -> dict:
    metric_summary = {
        metric: _mean_sd([
            float(result["test_metrics"][metric])
            for result in results
            if result["test_metrics"][metric] is not None
        ])
        for metric in METRICS
    }
    class_names = sorted(results[0]["test_metrics"]["per_class"])
    recall_summary = {
        class_name: _mean_sd([
            float(result["test_metrics"]["per_class"][class_name]["recall"])
            for result in results
            if result["test_metrics"]["per_class"][class_name]["recall"] is not None
        ])
        for class_name in class_names
    }
    return {
        "runs": len(results),
        "seeds": [result["seed"] for result in results],
        "test_metrics_mean_sd": metric_summary,
        "per_class_recall_mean_sd": recall_summary,
        "ledger_valid_all": all(result["ledger_valid"] for result in results),
        "maximum_he_relative_error": max(
            float(result["he_max_relative_error"])
            for result in results
            if result["he_max_relative_error"] is not None
        ),
        "dp_epsilon": results[0]["dp_epsilon"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("federated_he", "federated_he_dp"),
        default="federated_he_dp",
    )
    parser.add_argument("--rounds", type=int, default=50)
    parser.add_argument("--local-epochs", type=int, default=2)
    parser.add_argument("--seeds", type=int, nargs="+", default=list(DEFAULT_SEEDS))
    parser.add_argument("--sigma", type=float, default=0.5)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()

    output_dir = args.output_dir
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir
    output_dir = output_dir.resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(f"Refusing to overwrite experiment output: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)

    run_metadata = {
        "mode": args.mode,
        "rounds": args.rounds,
        "local_epochs": args.local_epochs,
        "seeds": args.seeds,
        "dp_sigma": args.sigma if args.mode == "federated_he_dp" else None,
        "device_requested": args.device,
        "checkpoint_selection": "best validation supported-class macro-F1; round 0 included",
        "sampled_test_metrics": "test split evaluated once after final round",
    }
    (output_dir / "experiment.json").write_text(
        json.dumps(run_metadata, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    results = []
    for seed in args.seeds:
        seed_dir = output_dir / f"seed_{seed}"
        seed_dir.mkdir()
        result = run_integrated(
            PROJECT_ROOT,
            args.mode,
            seed=seed,
            rounds=args.rounds,
            device_name=args.device,
            ledger_path=seed_dir / "ledger.jsonl",
            local_epochs=args.local_epochs,
            dp_sigma=args.sigma,
            select_best_validation=True,
        ).as_dict()
        (seed_dir / "result.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        results.append(result)
        print(
            f"seed={seed} accuracy={result['test_metrics']['accuracy']:.4f} "
            f"macro_f1={result['test_metrics']['macro_f1']:.4f} "
            f"ledger_valid={result['ledger_valid']}"
        )

    summary = {
        **run_metadata,
        **_summarise(results),
    }
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
