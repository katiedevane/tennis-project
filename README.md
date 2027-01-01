Notebooks are in order, 00 - 19.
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

## Inference and continuous training (notebooks 18-19)

| Notebook | What it does |
|---|---|
| 18_inference_service | Exports the champion to the serving store, runs the service tests, starts the REST API (FastAPI) and load-tests it (1-2 workers, batches of 1 and 100, 1-64 concurrent clients) |
| 19_continuous_training | Checks for new training data, retrains on 2013-24 (release v3), compares with the champion on the same test set (2025), and promotes or keeps it; promotion and rollback are shown on the live service |

Supporting files: `serving/` (the service, its tests, the load test and a Dockerfile), `config/retrain.yaml` (retraining and promotion rules).

### How a model reaches the service
The bucket holds a serving store: `models/serving/v<N>/` (model file + metadata) and `models/serving/champion.json` (which version to serve, with a history of every change). Each service worker re-reads `champion.json` every `POLL_SECONDS` and swaps in the new version after checking its checksum. Promotion and rollback are the same one call: `model_lib.set_champion(bucket, version, reason, client, MODEL_NAME)`, which also moves the MLflow registry alias `champion`. `docs/model_versions.md` lists every version and the pointer history.
