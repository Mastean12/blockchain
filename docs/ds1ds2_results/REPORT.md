# DS1/DS2 Thesis Experiment Results

## Protocol

This is the approved record/group-independent DS1/DS2 protocol. Test was evaluated only after each run's validation-selected checkpoint was frozen. No test score was used to alter a split, seed, setting, or checkpoint.

Split manifest SHA-256: `7f6eef0943022a6cdd14369ce2b780570e544b610ef4c4402751177e26bfe5ce`.
Train records: 101, 106, 108, 112, 114, 115, 116, 118, 119, 124, 203, 205, 208, 209, 215, 220, 230.
Validation records: 109, 122, 207, 223.
Test records: 100, 103, 105, 111, 113, 117, 121, 123, 200, 202, 210, 212, 213, 214, 219, 221, 222, 228, 231, 232, 233, 234.
Excluded records: 102 (paced record), 104 (paced record), 107 (paced record), 201 (same person as test record 202; excluded rather than split separately), 217 (paced record).

Validation records were chosen from class counts only using the closest-to-20% DS1 N/S/V class-proportion L1 criterion among qualifying four-record sets, with at least 15 F and 50 S and record 208 kept in training.
The old split is replaced for the primary thesis evaluation because its test partition had no F-class beats; all old split artefacts remain unchanged.

Pre-boundary annotation counts (N/S/V/F/Q):

| Partition | N | S | V | F | Q |
|---|---:|---:|---:|---:|---:|
| train | 35675 | 636 | 2869 | 397 | 8 |
| validation | 8556 | 180 | 721 | 16 | 0 |
| test | 44259 | 1837 | 3221 | 388 | 7 |

Q has only 7 test beats. Class-specific scores and macro scores include all five classes; undefined per-class precision remains explicitly undefined, while the headline macro-precision counts it as zero.

## Client partitions

### iid_like (allocation seed 42; alpha None)

| Client | Records | N | S | V | F | Q |
|---|---|---:|---:|---:|---:|---:|
| client_01 | 108, 205, 208 | 5894 | 9 | 1080 | 385 | 2 |
| client_02 | 114, 119, 203 | 5892 | 14 | 931 | 5 | 4 |
| client_03 | 112, 209, 215 | 8350 | 388 | 165 | 1 | 0 |
| client_04 | 101, 118, 124, 230 | 7813 | 130 | 64 | 5 | 2 |
| client_05 | 106, 115, 116, 220 | 7712 | 95 | 629 | 0 | 0 |

### moderate (allocation seed 42; alpha 0.5)

| Client | Records | N | S | V | F | Q |
|---|---|---:|---:|---:|---:|---:|
| client_01 | 101, 118, 208, 209, 230 | 10483 | 484 | 1010 | 372 | 4 |
| client_02 | 119, 124, 220 | 5030 | 125 | 491 | 5 | 0 |
| client_03 | 106, 215 | 4701 | 3 | 684 | 1 | 0 |
| client_04 | 112, 114, 115, 205 | 8878 | 17 | 114 | 15 | 0 |
| client_05 | 108, 116, 203 | 6569 | 7 | 570 | 3 | 4 |

### severe (allocation seed 42; alpha 0.1)

| Client | Records | N | S | V | F | Q |
|---|---|---:|---:|---:|---:|---:|
| client_01 | 115, 124, 208, 220 | 7024 | 127 | 1039 | 377 | 2 |
| client_02 | 116, 203 | 4830 | 3 | 553 | 1 | 4 |
| client_03 | 119, 209 | 4163 | 383 | 445 | 0 | 0 |
| client_04 | 101, 106, 108, 118, 215 | 10464 | 106 | 717 | 3 | 2 |
| client_05 | 112, 114, 205, 230 | 9180 | 17 | 115 | 15 | 0 |

## Results

Per-seed results and sample-SD summaries are in `results_per_seed.csv` and `results_summary.csv`; all summary values were recalculated from the persisted per-seed CSV before this report was written.

| Experiment | Accuracy mean ± SD | Macro-F1 mean ± SD | Headline macro-precision mean ± SD | Macro-recall mean ± SD |
|---|---:|---:|---:|---:|
| E0_majority | 0.8903 ± 0.0000 | 0.1884 ± 0.0000 | 0.1781 ± 0.0000 | 0.2000 ± 0.0000 |
| E1_centralized | 0.9145 ± 0.0143 | 0.3308 ± 0.0145 | 0.3261 ± 0.0332 | 0.3418 ± 0.0128 |
| E2_fedavg_iid_like | 0.9187 ± 0.0208 | 0.3364 ± 0.0211 | 0.3275 ± 0.0322 | 0.3550 ± 0.0224 |
| E3_fedavg_moderate | 0.9227 ± 0.0079 | 0.3322 ± 0.0138 | 0.3406 ± 0.0139 | 0.3267 ± 0.0150 |
| E4_fedavg_severe | 0.9122 ± 0.0178 | 0.3280 ± 0.0146 | 0.3401 ± 0.0322 | 0.3468 ± 0.0232 |
| E5_fedprox_severe | 0.9264 ± 0.0084 | 0.3467 ± 0.0089 | 0.3340 ± 0.0212 | 0.3645 ± 0.0102 |
| E6_fedavg_severe_uniform | 0.9193 ± 0.0181 | 0.3370 ± 0.0152 | 0.3291 ± 0.0311 | 0.3538 ± 0.0155 |
| E7_clip_calibration_severe | 0.9122 ± 0.0178 | 0.3280 ± 0.0146 | 0.3401 ± 0.0322 | 0.3468 ± 0.0232 |
| E8_fedavg_he_severe | 0.9140 ± 0.0134 | 0.3288 ± 0.0122 | 0.3204 ± 0.0258 | 0.3462 ± 0.0225 |
| E9_fedavg_he_dp_sigma_0.5 | 0.7356 ± 0.2343 | 0.2023 ± 0.0294 | 0.2153 ± 0.0143 | 0.2269 ± 0.0221 |
| E9_fedavg_he_dp_sigma_1 | 0.4938 ± 0.2966 | 0.1355 ± 0.0498 | 0.1826 ± 0.0169 | 0.1428 ± 0.0538 |
| E9_fedavg_he_dp_sigma_2 | 0.6987 ± 0.1978 | 0.1700 ± 0.0237 | 0.1813 ± 0.0038 | 0.1958 ± 0.0550 |
| E9_fedavg_he_dp_sigma_4 | 0.7994 ± 0.0872 | 0.1854 ± 0.0101 | 0.1825 ± 0.0083 | 0.2010 ± 0.0304 |

HE commits SHA-256 hashes of each client's serialized ciphertext. The server recomputes and compares each commitment before aggregation, rejects mismatches/missing ciphertexts, renormalizes accepted weights, and records rejection counts and verification time. This provides ciphertext integrity relative to the ledger; it does not detect or prove dishonest update computation.
The E7 pooled 99th-percentile clip norm frozen before E9 was `2.77144117841`.
Replace-one accounting uses sensitivity 2C and effective noise multiplier sigma/2; client-removal accounting uses sensitivity C and multiplier sigma. These are separately reported; they are not interchangeable. BatchNorm running statistics are neither encrypted nor noised.

## Run status and limitations

Completed runs: 65. Full-run execution errors logged: 0.
No full-run errors were recorded.

This is heartbeat classification conditional on expert reference annotations, not end-to-end beat detection. Whole-record assignment reduces leakage but does not establish fully patient-independent evaluation where patient identities are unavailable. MIT-BIH is a small, historical research dataset; results do not establish clinical validity. Q test support is only seven beats, so its metrics are highly uncertain.

Figures are in `figures/`; confusion matrices and every validation epoch/round are in `confusion_matrices.json` and `history.csv`.
