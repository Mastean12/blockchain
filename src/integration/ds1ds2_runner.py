"""Reusable DS1/DS2 experiment execution helpers."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import numpy as np
import torch
import yaml

from src.blockchain.commitments import make_event, participant_set_commitment
from src.blockchain.ledger import HashChainLedger, verify_ledger
from src.data.phase3_pipeline import CLASS_ORDER
from src.federated.fedavg import (
    client_split,
    run_federated,
    select_participants,
    train_local,
    weighted_state_dict,
)
from src.integration.ds1ds2_privacy import (
    ciphertext_sha256,
    serialize_ciphertexts,
    verify_ciphertext_set,
)
from src.privacy.clipping import clip_update, per_client_sensitivity
from src.privacy.dp_mechanism import add_gaussian_noise, compute_epsilon, make_generator
from src.privacy.he_ckks import (
    HEConfig,
    HEContext,
    ciphertext_bytes,
    homomorphic_weighted_sum,
    relative_l2_error,
)
from src.training.phase4 import (
    _cpu_state_dict,
    _model,
    _sha256_file,
    evaluate_model,
    fit_and_evaluate,
    majority_baseline,
    seed_everything,
    write_json,
)
from src.training.ds1ds2_data import load_ds1ds2_data


def load_experiment_config(project_root: Path) -> dict[str, Any]:
    path = project_root / "configs" / "ds1ds2" / "experiment.yaml"
    with path.open(encoding="utf-8") as file:
        config = yaml.safe_load(file)
    if not isinstance(config, dict) or config.get("protocol") != "ds1ds2":
        raise ValueError(f"Invalid DS1/DS2 experiment config: {path}")
    return config


def build_run_config(
    base: dict[str, Any],
    experiment_id: str,
    seed: int,
    partition_name: str,
    rounds: int,
    maximum_epochs: int,
    smoke: bool,
    *,
    method: str = "fedavg",
    proximal_mu: float | None = None,
    weighting: str = "sample_count",
    sigma: float | None = None,
    clip_norm: float | None = None,
) -> dict[str, Any]:
    config = json.loads(json.dumps(base))
    config.update({
        "experiment_id": experiment_id,
        "seed": int(seed),
        "smoke_test": bool(smoke),
        "partition_name": partition_name,
    })
    config["training"]["seeds"] = [int(seed)]
    config["training"]["maximum_epochs"] = int(maximum_epochs)
    config["federated"].update({
        "method": method,
        "proximal_mu": proximal_mu,
        "rounds": int(rounds),
        "local_epochs": 2,
        "participation_fraction": 1.0,
        "aggregation_weights": weighting,
    })
    config["privacy"].update({
        "noise_multiplier": sigma,
        "clip_norm": clip_norm,
        "delta": float(base["privacy"]["delta"]),
    })
    return config


def _ensure_run_config(output_dir: Path, config: dict[str, Any]) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    config_path = output_dir / "config.json"
    encoded = json.dumps(config, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if config_path.exists():
        if config_path.read_text(encoding="utf-8") != encoded:
            raise ValueError(f"Existing run config differs; refusing to resume {output_dir}")
    else:
        config_path.write_text(encoded, encoding="utf-8")
    return config_path


def _validate_completed_result(
    output_dir: Path,
    result: dict[str, Any],
    config_path: Path,
) -> None:
    if result.get("config_sha256") != _sha256_file(config_path):
        raise ValueError(f"Completed run config hash mismatch: {output_dir}")
    checkpoint = output_dir / str(result["checkpoint"])
    if not checkpoint.is_file():
        candidates = list(output_dir.rglob(Path(str(result["checkpoint"])).name))
        if len(candidates) != 1:
            raise FileNotFoundError(f"Completed run has no unique selected checkpoint: {output_dir}")
        checkpoint = candidates[0]
    if result.get("checkpoint_sha256") != _sha256_file(checkpoint):
        raise ValueError(f"Completed run checkpoint hash mismatch: {checkpoint}")
    for name in ("confusion_matrix.json", "validation_history.json"):
        if not (output_dir / name).is_file():
            raise FileNotFoundError(f"Completed run is missing {name}: {output_dir}")


def _with_precision_variants(metrics: dict[str, Any]) -> dict[str, Any]:
    result = dict(metrics)
    per_class = metrics["per_class"]
    values = [
        0.0 if per_class[class_name]["precision"] is None
        else float(per_class[class_name]["precision"])
        for class_name in CLASS_ORDER
    ]
    result["macro_precision_existing"] = metrics["macro_precision"]
    result["macro_precision_all_classes_zero_undefined"] = float(np.mean(values))
    result["macro_precision_headline"] = result["macro_precision_all_classes_zero_undefined"]
    result["macro_classes_reported"] = list(CLASS_ORDER)
    return result


def _save_confusion_matrix(output_dir: Path, metrics: dict[str, Any]) -> None:
    write_json(
        output_dir / "confusion_matrix.json",
        {
            "class_order": list(CLASS_ORDER),
            "matrix": metrics["confusion_matrix"],
            "per_class": {
                name: {
                    key: metrics["per_class"][name][key]
                    for key in ("precision", "recall", "f1", "support")
                }
                for name in CLASS_ORDER
            },
            "macro_precision_existing": metrics["macro_precision_existing"],
            "macro_precision_all_classes_zero_undefined": (
                metrics["macro_precision_all_classes_zero_undefined"]
            ),
            "macro_precision_headline": metrics["macro_precision_headline"],
        },
    )


def run_baseline_or_centralized(
    project_root: Path,
    base: dict[str, Any],
    experiment_id: str,
    output_dir: Path,
    device_name: str,
    seed: int,
    smoke: bool,
) -> dict[str, Any]:
    started = time.perf_counter()
    config = build_run_config(
        base, experiment_id, seed, "severe", 0,
        2 if smoke else int(base["training"]["maximum_epochs"]), smoke,
    )
    config_path = _ensure_run_config(output_dir, config)
    result_path = output_dir / "result.json"
    if result_path.is_file():
        result = json.loads(result_path.read_text(encoding="utf-8"))
        _validate_completed_result(output_dir, result, config_path)
        return result
    data = load_ds1ds2_data(project_root, config, "severe")
    device = torch.device(device_name)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA was requested but is unavailable")

    if experiment_id == "E0_majority":
        baseline = majority_baseline(data, config)
        test_metrics = _with_precision_variants(baseline["evaluations"]["test"])
        validation = baseline["evaluations"]["validation"]
        model = {
            "baseline": "training_majority_class",
            "predicted_class": baseline["predicted_class"],
            "predicted_class_index": CLASS_ORDER.index(baseline["predicted_class"]),
        }
        checkpoint = output_dir / f"selected_seed_{seed}.pt"
        if checkpoint.exists():
            raise FileExistsError(
                f"Found a checkpoint without a completed result at {checkpoint}"
            )
        temporary_checkpoint = checkpoint.with_suffix(checkpoint.suffix + ".partial")
        torch.save(model, temporary_checkpoint)
        temporary_checkpoint.replace(checkpoint)
        history = [{
            "epoch": 0,
            "validation_macro_f1": validation["macro_f1"],
            "validation_accuracy": validation["accuracy"],
        }]
        selected_round = 0
    else:
        if device.type == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA was requested but is unavailable")
        checkpoint = output_dir / f"selected_seed_{seed}.pt"
        partial_checkpoint = checkpoint.with_suffix(checkpoint.suffix + ".partial")
        if checkpoint.exists():
            raise FileExistsError(
                f"Found a checkpoint without a completed result at {checkpoint}"
            )
        if partial_checkpoint.exists():
            partial_checkpoint.unlink()
        training_result = fit_and_evaluate(
            config,
            data.splits["train"],
            data.splits["validation"],
            data.splits["test"],
            device,
            seed,
            partial_checkpoint,
        )
        partial_checkpoint.replace(checkpoint)
        test_metrics = _with_precision_variants(training_result["test_metrics"])
        history = training_result["history"]
        selected_round = int(training_result["best_epoch"])
        baseline = None

    _save_confusion_matrix(output_dir, test_metrics)
    result = {
        "experiment_id": experiment_id,
        "seed": seed,
        "selected_round": selected_round,
        "test_metrics": test_metrics,
        "validation_history": history,
        "checkpoint": checkpoint.name,
        "checkpoint_sha256": _sha256_file(checkpoint),
        "config_sha256": _sha256_file(config_path),
        "split_manifest_sha256": data.split_manifest_sha256,
        "preprocessing_manifest_sha256": data.preprocessing_report_sha256,
        "elapsed_seconds": time.perf_counter() - started,
        "baseline": baseline,
        "device": str(device),
    }
    write_json(result_path, result)
    write_json(output_dir / "validation_history.json", {"history": history})
    return result


def run_standard_federated(
    project_root: Path,
    base: dict[str, Any],
    experiment_id: str,
    output_dir: Path,
    device_name: str,
    seed: int,
    partition_name: str,
    smoke: bool,
    *,
    method: str = "fedavg",
    proximal_mu: float | None = None,
    weighting: str = "sample_count",
    collect_update_norms: bool = False,
) -> dict[str, Any]:
    config = build_run_config(
        base, experiment_id, seed, partition_name,
        2 if smoke else int(base["federated"]["rounds"]),
        2 if smoke else int(base["training"]["maximum_epochs"]),
        smoke,
        method=method,
        proximal_mu=proximal_mu,
        weighting=weighting,
    )
    config_path = _ensure_run_config(output_dir, config)
    result_path = output_dir / "result.json"
    if result_path.is_file():
        result = json.loads(result_path.read_text(encoding="utf-8"))
        _validate_completed_result(output_dir, result, config_path)
        return result

    data = load_ds1ds2_data(project_root, config, partition_name)
    clients = {
        client["client_id"]: client_split(
            data, [str(record) for record in client["record_ids"]]
        )
        for client in data.client_manifest["clients"]
    }
    state_path = output_dir / "rounds_state.json"
    summary = run_federated(
        project_root=project_root,
        config=config,
        config_path=config_path,
        data=data,
        client_splits=clients,
        output_dir=output_dir,
        device_name=device_name,
        seed=seed,
        resume=state_path.is_file(),
        aggregation_weighting=weighting,
        collect_update_norms=collect_update_norms,
    )
    test_metrics = _with_precision_variants(summary["test_metrics"])
    rounds_document = json.loads((output_dir / "rounds.json").read_text(encoding="utf-8"))
    history = [
        {
            "round": item["round"],
            "validation_macro_f1": item["validation_macro_f1"],
            "validation_accuracy": item["validation_accuracy"],
        }
        for item in rounds_document["rounds"]
    ]
    result = {
        "experiment_id": experiment_id,
        "seed": seed,
        "selected_round": summary["selected_round"],
        "test_metrics": test_metrics,
        "validation_history": history,
        "checkpoint": str(Path(summary["checkpoint"]).relative_to(output_dir.resolve())),
        "checkpoint_sha256": summary["checkpoint_sha256"],
        "config_sha256": _sha256_file(config_path),
        "split_manifest_sha256": data.split_manifest_sha256,
        "preprocessing_manifest_sha256": data.preprocessing_report_sha256,
        "client_manifest_sha256": data.client_manifest_sha256,
        "execution_seconds": summary["total_seconds"],
        "device": device_name,
        "rounds_executed": summary["rounds_executed"],
        "aggregation_weighting": weighting,
        "proximal_mu": proximal_mu,
    }
    _save_confusion_matrix(output_dir, test_metrics)
    write_json(output_dir / "validation_history.json", {"history": history})
    write_json(result_path, result)
    if collect_update_norms:
        norm_rows = []
        for row in rounds_document["rounds"]:
            for client_id, norm in row.get("client_update_norms", {}).items():
                norm_rows.append({"round": row["round"], "client_id": client_id, "norm": norm})
        write_json(output_dir / "client_update_norms.json", {"observations": norm_rows})
    return result


def _tensor_hash(state: dict[str, torch.Tensor], keys: list[str]) -> str:
    payload = torch.cat([
        state[key].detach().cpu().to(torch.float32).reshape(-1) for key in keys
    ]).numpy().tobytes()
    return hashlib.sha256(payload).hexdigest()


def _save_state_snapshot(path: Path, state: dict[str, torch.Tensor]) -> None:
    if path.exists():
        existing = torch.load(path, map_location="cpu", weights_only=True)
        if existing.keys() != state.keys() or any(
            not torch.equal(existing[key], state[key]) for key in state
        ):
            raise FileExistsError(f"Refusing to overwrite a different DS1/DS2 checkpoint: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(state, path)


def run_he_federated(
    project_root: Path,
    base: dict[str, Any],
    experiment_id: str,
    output_dir: Path,
    device_name: str,
    seed: int,
    sigma: float | None,
    clip_norm: float | None,
    smoke: bool,
) -> dict[str, Any]:
    started = time.perf_counter()
    config = build_run_config(
        base, experiment_id, seed, "severe",
        2 if smoke else int(base["federated"]["rounds"]),
        2 if smoke else int(base["training"]["maximum_epochs"]),
        smoke,
        sigma=sigma,
        clip_norm=clip_norm,
    )
    config_path = _ensure_run_config(output_dir, config)
    result_path = output_dir / "result.json"
    if result_path.is_file():
        result = json.loads(result_path.read_text(encoding="utf-8"))
        _validate_completed_result(output_dir, result, config_path)
        return result
    if device_name == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA was requested but is unavailable")
    device = torch.device(device_name)
    data = load_ds1ds2_data(project_root, config, "severe")
    partition = data.client_manifest
    client_splits = {
        client["client_id"]: client_split(
            data, [str(record) for record in client["record_ids"]]
        )
        for client in partition["clients"]
    }
    client_ids = sorted(client_splits)
    sample_counts = {client_id: len(client_splits[client_id].y) for client_id in client_ids}
    training = config["training"]
    rounds = int(config["federated"]["rounds"])
    local_epochs = int(config["federated"]["local_epochs"])
    parameter_probe = _model(config, torch.device("cpu"))
    parameter_keys = [
        name for name, parameter in parameter_probe.named_parameters() if parameter.requires_grad
    ]
    if sigma is not None and (clip_norm is None or clip_norm <= 0):
        raise ValueError("DP requires a positive E7-calibrated clip norm")

    output_dir.mkdir(parents=True, exist_ok=True)
    state_path = output_dir / "round_state.json"
    checkpoint_dir = output_dir / "checkpoints"
    selected_path = output_dir / f"selected_seed_{seed}.pt"
    ledger_path = output_dir / "ledger.jsonl"
    ledger = HashChainLedger(ledger_path)
    run_id = f"{experiment_id}_seed{seed}"
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if (
            state.get("seed") != seed
            or state.get("experiment_id") != experiment_id
            or state.get("config_sha256") != _sha256_file(config_path)
        ):
            raise ValueError("Existing HE run state does not match the requested run")
        start_round = int(state["next_round"])
        if start_round <= 0:
            raise ValueError("Cannot resume before a validation round has completed")
        latest_path = checkpoint_dir / f"global_state_round_{start_round - 1}.pt"
        best_path = checkpoint_dir / f"best_global_state_round_{state['selected_round']}.pt"
        global_state = torch.load(latest_path, map_location="cpu", weights_only=True)
        best_state = torch.load(best_path, map_location="cpu", weights_only=True)
        history = list(state["history"])
        best_score = float(state["best_score"])
        selected_round = int(state["selected_round"])
    else:
        unexpected = [
            path.name for path in output_dir.iterdir()
            if path.name != "config.json"
            and not (path.name == "ledger.jsonl" and path.stat().st_size == 0)
        ]
        checkpoint_names = (
            {path.name for path in checkpoint_dir.iterdir()}
            if checkpoint_dir.is_dir() else set()
        )
        recoverable_initial_checkpoints = (
            unexpected == ["checkpoints"]
            and checkpoint_names == {
                "global_state_round_0.pt",
                "best_global_state_round_0.pt",
            }
        )
        if unexpected and not recoverable_initial_checkpoints:
            raise FileExistsError(
                f"HE output contains files without resumable state: {output_dir}"
            )
        seed_everything(seed, bool(training["deterministic_algorithms"]))
        model = _model(config, device)
        global_state = _cpu_state_dict(model)
        best_state = {key: value.clone() for key, value in global_state.items()}
        loss, metrics = evaluate_model(
            model, data.splits["validation"], int(training["batch_size"]), device,
            macro_classes=list(training["early_stopping"]["classes"]),
        )
        best_score = float(metrics["macro_f1"])
        selected_round = 0
        history = [{
            "round": 0,
            "validation_macro_f1": metrics["macro_f1"],
            "validation_accuracy": metrics["accuracy"],
            "validation_loss": loss,
        }]
        _save_state_snapshot(checkpoint_dir / "global_state_round_0.pt", global_state)
        _save_state_snapshot(checkpoint_dir / "best_global_state_round_0.pt", best_state)
        state = {
            "experiment_id": experiment_id,
            "seed": seed,
            "config_sha256": _sha256_file(config_path),
            "next_round": 1,
            "history": history,
            "best_score": best_score,
            "selected_round": selected_round,
        }
        write_json(state_path, state)
        start_round = 1

    if not any(
        entry.event_type == "RunRegistered" and entry.fields.get("run_id") == run_id
        for entry in ledger
    ):
        ledger.append(make_event("RunRegistered", {
            "run_id": run_id,
            "config_sha256": _sha256_file(config_path),
            "split_sha256": data.split_manifest_sha256,
            "client_manifest_sha256": data.client_manifest_sha256,
            "model_arch_id": str(config["model"]["name"]),
            "seed": seed,
        }))

    use_dp = sigma is not None
    he_context = HEContext(HEConfig())
    max_he_error = max(
        (float(item["he_relative_error"]) for item in history if item.get("he_relative_error") is not None),
        default=None,
    )
    he_bytes = sum(int(item.get("ciphertext_bytes", 0)) for item in history)
    verification_seconds = [
        float(item["verification_seconds"])
        for item in history if item.get("verification_seconds") is not None
    ]
    round_log_path = output_dir / "rounds.json"
    existing_rounds = (
        json.loads(round_log_path.read_text(encoding="utf-8"))["rounds"]
        if round_log_path.exists() else []
    )
    existing_by_round = {row["round"]: row for row in existing_rounds}
    for round_index in range(start_round, rounds + 1):
        round_started = time.perf_counter()
        model = _model(config, device)
        model.load_state_dict({key: value.to(device) for key, value in global_state.items()})
        participants = select_participants(client_ids, round_index, 1.0, seed)
        ledger.append(make_event("RoundOpened", {
            "run_id": run_id,
            "round_index": round_index,
            "participant_set_sha256": participant_set_commitment(participants),
        }))
        local_states: dict[str, dict[str, torch.Tensor]] = {}
        ciphertexts: dict[str, list[Any]] = {}
        plaintext_payloads: dict[str, torch.Tensor] = {}
        for client_id in participants:
            client_index = client_ids.index(client_id)
            trained = train_local(
                global_state,
                config,
                client_splits[client_id],
                local_epochs,
                device,
                seed=seed * 1000 + round_index * 10 + client_index,
            )
            local_state = trained["state"]
            local_states[client_id] = local_state
            if use_dp:
                delta = torch.cat([
                    (
                        local_state[key].to(torch.float32)
                        - global_state[key].to(torch.float32)
                    ).reshape(-1)
                    for key in parameter_keys
                ])
                clipped = clip_update(delta, float(clip_norm)).tensor
                payload = add_gaussian_noise(
                    clipped,
                    float(sigma),
                    float(clip_norm),
                    make_generator(seed, round_index, client_index),
                )
            else:
                payload = torch.cat([
                    local_state[key].to(torch.float32).reshape(-1)
                    for key in parameter_keys
                ])
            plaintext_payloads[client_id] = payload
            encrypted = he_context.encrypt_chunks(payload)
            ciphertexts[client_id] = encrypted
            serialized = serialize_ciphertexts(encrypted)
            ledger.append(make_event("UpdateCommitted", {
                "run_id": run_id,
                "round_index": round_index,
                "client_id": client_id,
                "update_sha256": hashlib.sha256(serialized).hexdigest(),
                "update_bytes": len(serialized),
            }))
            he_bytes += ciphertext_bytes(encrypted)

        committed: dict[str, str] = {}
        for entry in ledger:
            if (
                entry.event_type == "UpdateCommitted"
                and entry.fields.get("run_id") == run_id
                and entry.fields.get("round_index") == round_index
            ):
                committed[str(entry.fields["client_id"])] = str(entry.fields["update_sha256"])
        verification_started = time.perf_counter()
        accepted, rejected = verify_ciphertext_set(ciphertexts, committed, participants)
        verification_duration = time.perf_counter() - verification_started
        verification_seconds.append(verification_duration)
        if not accepted:
            raise RuntimeError(f"No ciphertext passed ledger verification in round {round_index}")

        accepted_counts = {client_id: sample_counts[client_id] for client_id in accepted}
        total_accepted = sum(accepted_counts.values())
        weights = {
            client_id: accepted_counts[client_id] / total_accepted
            for client_id in accepted
        }
        aggregated_ciphertexts = homomorphic_weighted_sum(accepted, weights)
        parameter_count = sum(global_state[key].numel() for key in parameter_keys)
        decrypted = he_context.decrypt_chunks(aggregated_ciphertexts, parameter_count)
        exact = torch.zeros(parameter_count, dtype=torch.float64)
        for client_id in accepted:
            exact += plaintext_payloads[client_id].to(torch.float64) * weights[client_id]
        error = relative_l2_error(decrypted, exact.to(torch.float32))
        max_he_error = error if max_he_error is None else max(max_he_error, error)

        accepted_states = [
            (local_states[client_id], accepted_counts[client_id]) for client_id in accepted
        ]
        next_state = weighted_state_dict(accepted_states)
        offset = 0
        for key in parameter_keys:
            size = global_state[key].numel()
            piece = decrypted[offset:offset + size].reshape(global_state[key].shape)
            if use_dp:
                next_state[key] = (
                    global_state[key].to(torch.float64) + piece.to(torch.float64)
                ).to(global_state[key].dtype)
            else:
                next_state[key] = piece.to(global_state[key].dtype)
            offset += size
        global_state = next_state
        model.load_state_dict({key: value.to(device) for key, value in global_state.items()})
        validation_loss, validation = evaluate_model(
            model,
            data.splits["validation"],
            int(training["batch_size"]),
            device,
            macro_classes=list(training["early_stopping"]["classes"]),
        )
        score = float(validation["macro_f1"])
        row = {
            "round": round_index,
            "validation_macro_f1": score,
            "validation_accuracy": validation["accuracy"],
            "validation_loss": validation_loss,
            "accepted_clients": sorted(accepted),
            "rejected_clients": rejected,
            "verification_seconds": verification_duration,
            "he_relative_error": error,
            "ciphertext_bytes": sum(
                ciphertext_bytes(ciphertexts[client_id]) for client_id in ciphertexts
            ),
            "round_seconds": time.perf_counter() - round_started,
        }
        history.append(row)
        if score > best_score:
            best_score = score
            selected_round = round_index
            best_state = {key: value.clone() for key, value in global_state.items()}
            _save_state_snapshot(
                checkpoint_dir / f"best_global_state_round_{round_index}.pt",
                best_state,
            )
        _save_state_snapshot(
            checkpoint_dir / f"global_state_round_{round_index}.pt",
            global_state,
        )
        ledger.append(make_event("RoundClosed", {
            "run_id": run_id,
            "round_index": round_index,
            "global_model_sha256": _tensor_hash(global_state, parameter_keys),
            "aggregation_rule_id": "fedavg_he_dp_ledger" if use_dp else "fedavg_he_ledger",
        }))
        state = {
            "experiment_id": experiment_id,
            "seed": seed,
            "config_sha256": _sha256_file(config_path),
            "next_round": round_index + 1,
            "history": history,
            "best_score": best_score,
            "selected_round": selected_round,
        }
        write_json(state_path, state)
        existing_by_round[round_index] = row
        write_json(round_log_path, {"rounds": [existing_by_round[key] for key in sorted(existing_by_round)]})

    global_state = best_state
    model = _model(config, device)
    model.load_state_dict({key: value.to(device) for key, value in global_state.items()})
    selected_state = _cpu_state_dict(model)
    _save_state_snapshot(selected_path, selected_state)
    _, raw_metrics = evaluate_model(
        model, data.splits["test"], int(training["batch_size"]), device, macro_classes=None
    )
    test_metrics = _with_precision_variants(raw_metrics)
    _save_confusion_matrix(output_dir, test_metrics)
    write_json(output_dir / "validation_history.json", {"history": history})

    epsilon_client = epsilon_replace = None
    if use_dp:
        epsilon_client = compute_epsilon(
            float(sigma), rounds, float(config["privacy"]["delta"]),
            per_client_sensitivity(float(clip_norm)),
        ).as_dict()
        epsilon_replace = compute_epsilon(
            float(sigma) / 2.0, rounds, float(config["privacy"]["delta"]),
            2.0 * float(clip_norm),
        ).as_dict()
    ledger_report = verify_ledger(ledger_path)
    result = {
        "experiment_id": experiment_id,
        "seed": seed,
        "selected_round": selected_round,
        "test_metrics": test_metrics,
        "validation_history": history,
        "checkpoint": selected_path.name,
        "checkpoint_sha256": _sha256_file(selected_path),
        "config_sha256": _sha256_file(config_path),
        "split_manifest_sha256": data.split_manifest_sha256,
        "client_manifest_sha256": data.client_manifest_sha256,
        "execution_seconds": time.perf_counter() - started,
        "he_max_relative_error": max_he_error,
        "ciphertext_bytes_total": he_bytes,
        "verification_seconds_per_round": verification_seconds,
        "verification_seconds_mean": (
            float(np.mean(verification_seconds)) if verification_seconds else None
        ),
        "rejections": [
            {"round": row["round"], "clients": row["rejected_clients"]}
            for row in history if row.get("rejected_clients")
        ],
        "dp": {
            "sigma": sigma,
            "clip_norm": clip_norm,
            "delta": config["privacy"]["delta"] if use_dp else None,
            "epsilon_client_removal_sensitivity_C": epsilon_client,
            "epsilon_replace_one_sensitivity_2C": epsilon_replace,
            "batchnorm_statistics": "neither encrypted nor noised",
        },
        "ledger_valid": bool(ledger_report["valid"]),
        "ledger_head": ledger.head_hash(),
        "ledger_entries": len(ledger),
        "device": str(device),
    }
    write_json(result_path, result)
    return result
