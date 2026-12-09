# DS1/DS2 Experiment Execution

The new path is deliberately separate from the frozen Phase 3 experiment. It does not
change the old split, client manifests, configs, logs or checkpoints.

## Preparation and smoke gate

Prepare the fixed split and verified arrays:

```powershell
.\.venv\Scripts\python.exe -m scripts.prepare_ds1ds2
```

Run the complete test suite and the isolated two-round smoke matrix:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m scripts.run_ds1ds2_all --smoke --device cuda
```

The smoke artifacts and its E7-derived clip norm live under
`experiments/logs/ds1ds2/smoke/`. They are not read by or mixed into full-run outputs.
CUDA is required by default; requesting an unavailable CUDA device is an error, not a
CPU fallback.

## Full run

After the research lead sends `START`, run:

```powershell
.\.venv\Scripts\python.exe -m scripts.run_ds1ds2_all --device cuda
```

The runner executes E0-E9 in protocol order for seeds 42-46. It skips only runs with a
matching config and valid selected-checkpoint hash, resumes federated runs from saved
round state, writes errors to `experiments/logs/ds1ds2/errors.jsonl`, and stops rather
than hiding a failure. Results remain under `experiments/logs/ds1ds2/`; the smoke output
is a different subtree.

E7 collects all trainable-parameter update norms from its five severe-partition seeds.
The 99th percentile is frozen in `clip_calibration.json` before E8/E9. E9 uses this
full-run calibration; the smoke calibration is never used for full runs.

For E8/E9, the hash-chain commits the SHA-256 of each client's length-framed serialized
CKKS ciphertext chunks. The server reserializes each ciphertext, compares its hash to
the latest per-client ledger entry for that round, rejects missing or mismatched
submissions, renormalizes accepted sample-count weights, and records the rejection
reasons and per-round verification time. This establishes integrity relative to the
ledger; it does not detect or prove dishonest update computation. BatchNorm running
statistics are neither encrypted nor noised.

Client-removal epsilon is reported with sensitivity C and noise multiplier sigma.
Replace-one epsilon is reported separately with sensitivity 2C and effective noise
multiplier sigma/2. The accountant is full-participation Opacus RDP with sequential
composition. Seeded research noise is reproducible, not a production CSPRNG.

After every full run completes, `docs/ds1ds2_results/` is generated with per-seed and
summary CSVs, history, confusion matrices, 300-dpi figures and `REPORT.md`. The script
recalculates the summary CSV from `results_per_seed.csv` and fails if values do not
reconcile. CSVs are ignored by the repository's global ignore rule and must be force
added when committing the approved final package.

No experiment output is committed before the START gate. Do not push without separate
authorization.
