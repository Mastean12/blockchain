# Phase 9 — Full-Core Integration Results

**Status:** Complete for the tested configurations
**Protocol:** 50 rounds, 2 local epochs, all five clients, seeds 42–46
**Checkpoint selection:** Best validation supported-class macro-F1, with round 0 included
**Test evaluation:** Once per seed, after checkpoint selection

The per-seed result data and aggregate calculations are in
[PHASE_9_FULL_CORE_RESULTS.json](./PHASE_9_FULL_CORE_RESULTS.json). The short two-round runs
reported earlier were smoke tests and are not used in this report.

## Aggregate test metrics

Values are mean ± sample standard deviation over five seeds. Macro-F1, macro-recall, and
macro-precision follow the project's support-aware metric implementation. Test F has no true
examples and is not estimable.

| Condition | Accuracy | Macro-F1 | Macro-Precision | Macro-Recall | ε (δ = 1e-5) |
|---|---:|---:|---:|---:|---:|
| FedAvg-HE | 0.8489 ± 0.0398 | 0.3725 ± 0.0519 | 0.6617 ± 0.0972 | 0.4762 ± 0.0102 | n/a |
| FedAvg-HE-DP, σ = 0.5 | 0.6680 ± 0.2072 | **0.2584 ± 0.0952** | 0.4418 ± 0.0999 | 0.4320 ± 0.1925 | 166.036 |
| FedAvg-HE-DP, σ = 1.0 | 0.5670 ± 0.2640 | 0.1847 ± 0.0563 | 0.4649 ± 0.1779 | 0.2617 ± 0.0829 | 57.302 |
| FedAvg-HE-DP, σ = 2.0 | 0.4877 ± 0.2412 | 0.1648 ± 0.0453 | 0.3912 ± 0.0606 | 0.1912 ± 0.0979 | 22.020 |
| FedAvg-HE-DP, σ = 4.0 | 0.5732 ± 0.3162 | 0.1768 ± 0.0681 | 0.4695 ± 0.2417 | 0.2144 ± 0.0976 | 9.235 |

## Per-class recall

Values are mean ± sample standard deviation. F recall is not estimable because the test set
contains no F examples.

| Condition | N | S | V | F | Q |
|---|---:|---:|---:|---:|---:|
| FedAvg-HE | 0.9411 ± 0.0459 | **0.0000 ± 0.0000** | 0.9636 ± 0.0137 | n/a | 0.0000 ± 0.0000 |
| HE-DP, σ = 0.5 | 0.7394 ± 0.2417 | **0.0000 ± 0.0000** | 0.7887 ± 0.4410 | n/a | 0.2000 ± 0.4472 |
| HE-DP, σ = 1.0 | 0.6438 ± 0.3078 | 0.0032 ± 0.0069 | 0.1996 ± 0.4438 | n/a | 0.2000 ± 0.4472 |
| HE-DP, σ = 2.0 | 0.5516 ± 0.2853 | 0.0136 ± 0.0290 | 0.1996 ± 0.4462 | n/a | 0.0000 ± 0.0000 |
| HE-DP, σ = 4.0 | 0.6505 ± 0.3725 | 0.0077 ± 0.0168 | 0.1996 ± 0.4462 | n/a | 0.0000 ± 0.0000 |

## Integrity and interpretation

- Every run's hash-chain ledger verified; each contains 351 entries.
- Maximum observed CKKS relative L2 error was below 1.72e-7.
- σ = 0.5 produced the highest mean DP macro-F1 in this sweep, but had high seed variation and
  ε = 166.036. Lower noise improves the measured average utility here at the cost of a weaker
  privacy guarantee.
- DP results remain variable and substantially below FedAvg-HE. No DP setting resolved the
  S-class failure; FedAvg-HE also has zero S recall.
- These are results for the tested partition and protocol, not evidence of clinical validity or
  a general DP utility guarantee. Test F is absent, and the known S-class limitation remains.

## Reproducibility

The runner is [run_phase9_full_core.py](../scripts/run_phase9_full_core.py). For example:

```powershell
python -m scripts.run_phase9_full_core --mode federated_he_dp --sigma 0.5 --device cuda --output-dir experiments/logs/phase9/full_core_he_dp_sigma0.5
```

The run outputs include a JSON result and verified ledger per seed. The aggregate JSON linked
above preserves the full per-seed test metrics, selected rounds, ledger heads, and environment
metadata for version-controlled review.
