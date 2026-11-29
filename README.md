Notebooks are in order, 00 - 17.
Further details found in m2_submission.pdf document uploaded via Moodle.

## Model training and evaluation (notebooks 16-17)

| Notebook | What it does |
|---|---|
| 16_model_selection | Baselines, logistic regression (grid search), gradient-boosted trees (Optuna), small neural network; rolling season folds inside train; best of each compared on dev; every run tracked in MLflow |
| 17_evaluation | Calibration, tournament bootstrap, subgroups, error analysis on dev; refit on train + dev; one final evaluation on test 2025 and holdout 2026; writes `docs/model_card.md` |

Supporting files: `model_lib.py` (shared modelling helpers), `config/model_search.yaml` (search spaces, folds, trials).

### How to reproduce a result
1. Find the run in MLflow (tracking store copied to `gs://<bucket>/mlflow/`). Its tags give the code tag (`code_version`), the data release and its manifest checksum (`data_manifest_sha256`), the config checksum, library versions and hardware.
2. Open notebook 16 or 17 from that code tag and set `CODE_VERSION` to it. The install cell installs the pinned `requirements.txt` and downloads `provenance.py`, `model_lib.py` and the config from the same tag.
3. Run top to bottom. The data release is read from the bucket and checked against its manifest; the seed is 42 everywhere. Notebook 17 checks that each candidate reproduces its logged dev score.

Test (2025) is evaluated once per code version: the result is stored in `models/test_evaluations/<code version>.json`, and a re-run shows the stored result instead of evaluating again.
