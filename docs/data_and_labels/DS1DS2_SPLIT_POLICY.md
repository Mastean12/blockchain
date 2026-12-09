# DS1/DS2 Inter-Patient Split

This is a new, independently versioned split. The existing Phase 3 manifest and checks
remain unchanged. The fixed DS1 training records are `101 106 108 112 114 115 116 118
119 124 203 205 208 209 215 220 230`; validation uses DS1 records `109 122 207 223`;
test uses the complete requested DS2 set `100 103 105 111 113 117 121 123 200 202
210 212 213 214 219 221 222 228 231 232 233 234`.

Records 102, 104, 107 and 217 are excluded as paced records. Record 201 is excluded
because it is the same person as test record 202. Thus, record 201 is in no partition;
the DS1/DS2 path validates this policy directly instead of relaxing the Phase 3
201/202 grouping checks.

Validation records were chosen from class counts only. Among four-record DS1 sets with
at least 15 F and 50 S annotations, while keeping record 208 in training, the selection
minimizes
`|N_val/N_DS1 - 0.20| + |S_val/S_DS1 - 0.20| + |V_val/V_DS1 - 0.20|`.
The evaluated 21-record DS1 pool has N/S/V totals 44,231/816/3,590; the selected
validation set has 8,556/180/721 and is the closest qualifying set under this
class-proportion L1 criterion. Test metrics did not inform this choice.

Expected pre-boundary annotation counts (N/S/V/F/Q):

| Partition | N | S | V | F | Q |
|---|---:|---:|---:|---:|---:|
| Train | 35,675 | 636 | 2,869 | 397 | 8 |
| Validation | 8,556 | 180 | 721 | 16 | 0 |
| Test | 44,259 | 1,837 | 3,221 | 388 | 7 |

`python -m scripts.prepare_ds1ds2` verifies these counts before dropping boundary
windows, fits normalization on training records only, and writes hashed split,
preprocessing and client manifests under `data/splits/ds1ds2/` plus arrays under
`data/processed/ds1ds2/`. The processed arrays are generated, not committed.

The windowing and signal preparation are unchanged: MLII, native 360 Hz, reference
annotations, samples `[-90, +162]` inclusive, 253 samples, and out-of-bounds windows
dropped and counted per class.
