"""Shared modelling helpers for notebooks 16 (model selection and tuning) and 17 (evaluation and error analysis).

- The fitted transformation is rebuilt from docs/feature_spec.yaml, the file notebook 15 writes from its feature
  list, so the feature groups are defined in one place. check_transformer() confirms that the rebuilt transformer
  gives exactly the output of the one saved in release v2.
- Every model is a scikit-learn Pipeline (transformer + model), so the same preprocessing is used for training,
  validation and prediction.
- The notebooks download this file from the same git tag as requirements.txt, so it is pinned too.
"""
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import time

import numpy as np
import pandas as pd
import sklearn
import yaml
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, brier_score_loss, log_loss, roc_auc_score
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, OneHotEncoder, StandardScaler

LABEL = "a_won"
METRICS = ["log_loss", "brier", "accuracy", "auc"]      # log loss first: it is the selection metric


def sha256(data):
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- data

def load_release(bucket, release="v2", splits=("train", "dev")):
    """Read the pre-transformation features of the given splits from model-data release `release`.
    Each file is checked against the sha256 recorded in the release manifest before it is used."""
    names = sorted(b.name for b in bucket.list_blobs(prefix=f"manifests/model_data_{release}_"))
    assert names, f"No manifest for release {release}: run 15_features first"
    text = bucket.blob(names[0]).download_as_text()
    manifest = json.loads(text)
    data = {}
    for split in splits:
        rec = next(f for f in manifest["files"] if f["file"].endswith(f"split={split}/features.parquet"))
        raw = bucket.blob(rec["file"]).download_as_bytes()
        assert sha256(raw) == rec["sha256"], f"{rec['file']} differs from its manifest"
        data[split] = pd.read_parquet(io.BytesIO(raw))
        assert len(data[split]) == rec["rows"], f"{split}: row count differs from the manifest"
    info = {"data_release": release, "data_manifest": names[0], "data_manifest_sha256": sha256(text)}
    return data, manifest, info


def load_feature_groups(bucket):
    """Feature groups of the default model, from docs/feature_spec.yaml (written by notebook 15)."""
    spec = yaml.safe_load(bucket.blob("docs/feature_spec.yaml").download_as_text())
    groups = {}
    for f in spec["features"]:
        if f["in_default_model"]:
            groups.setdefault(f["group"], []).append(f["name"])
    return groups, spec


def input_cols(groups):
    return [c for g in groups.values() for c in g]


# ---------------------------------------------------------------- the fitted transformation (as notebook 15)

def make_transformer(groups):
    """Same ColumnTransformer as notebook 15 (Part 7): fitted on whatever rows it is given."""
    return ColumnTransformer([
        ("difference", Pipeline([("impute", SimpleImputer(strategy="median")),
                                 ("scale", StandardScaler(with_mean=False))]), groups["difference"]),
        ("weather", Pipeline([("impute", SimpleImputer(strategy="median")),
                              ("scale", StandardScaler())]), groups["weather"]),
        ("weather_log", Pipeline([("log", FunctionTransformer(np.log1p, feature_names_out="one-to-one")),
                                  ("impute", SimpleImputer(strategy="median")),
                                  ("scale", StandardScaler())]), groups["weather_log"]),
        ("flag", "passthrough", groups["flag"]),
        ("category", OneHotEncoder(handle_unknown="ignore", sparse_output=False), groups["category"]),
    ], verbose_feature_names_out=False)


def check_transformer(saved, groups, fit_rows, check_rows):
    """True if a transformer rebuilt here and fitted on `fit_rows` gives exactly the saved transformer's output."""
    cols = input_cols(groups)
    rebuilt = make_transformer(groups).fit(fit_rows[cols])
    same_names = list(rebuilt.get_feature_names_out()) == list(saved.get_feature_names_out())
    return same_names and np.allclose(rebuilt.transform(check_rows[cols]), saved.transform(check_rows[cols]),
                                      rtol=0, atol=1e-12)


# ---------------------------------------------------------------- models

def make_logreg(C, l1_ratio, seed):
    """Logistic regression with an elastic-net penalty: l1_ratio 0 = L2, 1 = L1.
    scikit-learn 1.8 replaced `penalty` by `l1_ratio` alone; both versions are handled."""
    major, minor = (int(x) for x in sklearn.__version__.split(".")[:2])
    extra = {} if (major, minor) >= (1, 8) else {"penalty": "elasticnet"}
    return LogisticRegression(C=C, l1_ratio=l1_ratio, solver="saga", max_iter=5000, tol=1e-4,
                              random_state=seed, **extra)


def make_model(kind, params, seed):
    params = dict(params)
    if kind == "logreg":
        return make_logreg(params["C"], params["l1_ratio"], seed)
    if kind == "hgb":
        return HistGradientBoostingClassifier(loss="log_loss", max_iter=params.pop("max_iter", 1000),
                                              early_stopping=True, validation_fraction=0.1, n_iter_no_change=20,
                                              scoring="loss", random_state=seed, **params)
    if kind == "mlp":
        params["hidden_layer_sizes"] = tuple(params["hidden_layer_sizes"])
        return MLPClassifier(early_stopping=True, max_iter=500, random_state=seed, **params)
    if kind == "rank_only":
        return LogisticRegression(C=1e6, max_iter=1000)      # effectively unpenalised, one feature
    raise ValueError(kind)


def make_pipeline(kind, params, groups, seed):
    """Transformer + model. The rank-only baseline uses log_rank_ratio alone (no fitted transformation)."""
    if kind == "rank_only":
        features = ColumnTransformer([("rank", "passthrough", ["log_rank_ratio"])], verbose_feature_names_out=False)
    else:
        features = make_transformer(groups)
    return Pipeline([("features", features), ("model", make_model(kind, params, seed))])


# ---------------------------------------------------------------- metrics

def scores(y, p):
    """Selection metric (log loss) plus Brier score, accuracy and AUC."""
    y = np.asarray(y)
    p = np.clip(np.asarray(p, dtype=float), 1e-15, 1 - 1e-15)
    return {"log_loss": log_loss(y, p, labels=[0, 1]), "brier": brier_score_loss(y, p),
            "accuracy": accuracy_score(y, p >= 0.5), "auc": roc_auc_score(y, p)}


def row_log_loss(y, p):
    p = np.clip(np.asarray(p, dtype=float), 1e-15, 1 - 1e-15)
    y = np.asarray(y)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def ranking_accuracy(frame):
    """Better-ranked player wins (log_rank_ratio > 0 means A is better ranked); equal ranks count as half."""
    r = frame["log_rank_ratio"].to_numpy()
    y = frame[LABEL].to_numpy()
    return float(np.mean(np.where(r == 0, 0.5, (r > 0) == (y == 1))))


def rate_ci(s, z=1.96):
    """Share of 1s in a 0/1 series, with a 95% Wilson interval and the group size (as notebook 13)."""
    s = pd.Series(s).dropna()
    n, k = len(s), s.sum()
    if n == 0:
        return pd.Series({"n": 0, "rate": np.nan, "lo": np.nan, "hi": np.nan})
    p = k / n
    centre = (p + z**2 / (2 * n)) / (1 + z**2 / n)
    half = z * np.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / (1 + z**2 / n)
    return pd.Series({"n": n, "rate": p, "lo": centre - half, "hi": centre + half})


def cluster_bootstrap(values, clusters, n_boot=2000, seed=42):
    """95% interval for the mean of `values` (one per match), resampling whole tournaments, because matches of
    the same tournament are not independent. Returns (mean, low, high)."""
    df = pd.DataFrame({"v": np.asarray(values, dtype=float), "c": np.asarray(clusters)})
    per = df.groupby("c")["v"].agg(["sum", "size"])
    sums, sizes = per["sum"].to_numpy(), per["size"].to_numpy()
    rng = np.random.default_rng(seed)
    pick = rng.integers(0, len(per), size=(n_boot, len(per)))
    boot = sums[pick].sum(axis=1) / sizes[pick].sum(axis=1)
    return float(df["v"].mean()), float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))


# ---------------------------------------------------------------- validation folds

def season_folds(train, folds):
    """Rolling season folds inside train: fit on the seasons in `fit`, validate on the next season.
    Returns [(name, fit_index, validate_index)] as positions in `train`."""
    out = []
    season = train["season"].to_numpy()
    for f in folds:
        lo, hi = f["fit"]
        fit_idx = np.flatnonzero((season >= lo) & (season <= hi))
        val_idx = np.flatnonzero(season == f["validate"])
        assert len(fit_idx) and len(val_idx), f"Empty fold {f}"
        assert season[fit_idx].max() < f["validate"], "A fold validates on a season it was fitted on"
        out.append((f"{lo}-{hi}->{f['validate']}", fit_idx, val_idx))
    return out


def fit_fold(kind, params, train, fit_idx, val_idx, groups, seed):
    """Fit one configuration on one fold (transformer refitted on the fold's fitting rows only)."""
    cols = input_cols(groups)
    fit, val = train.iloc[fit_idx], train.iloc[val_idx]
    pipe = make_pipeline(kind, params, groups, seed)
    t0 = time.perf_counter()
    pipe.fit(fit[cols], fit[LABEL])
    fit_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    p_val = pipe.predict_proba(val[cols])[:, 1]
    predict_s = time.perf_counter() - t0
    p_fit = pipe.predict_proba(fit[cols])[:, 1]
    out = {f"val_{k}": v for k, v in scores(val[LABEL], p_val).items()}
    out.update({f"train_{k}": v for k, v in scores(fit[LABEL], p_fit).items()})
    out.update({"fit_seconds": fit_s, "predict_seconds": predict_s})
    model = pipe.named_steps["model"]
    if kind == "hgb":
        out["n_iter"] = int(model.n_iter_)
    if kind == "logreg":
        out["n_nonzero_coef"] = int(np.sum(np.abs(model.coef_) > 1e-8))
    return out


def summarise_folds(fold_results):
    """Mean over folds of every metric, plus the per-fold validation log loss."""
    df = pd.DataFrame(fold_results)
    out = df.mean(numeric_only=True).to_dict()
    for i, v in enumerate(df["val_log_loss"]):
        out[f"fold{i + 1}_val_log_loss"] = v
    out["val_log_loss_sd"] = float(df["val_log_loss"].std(ddof=1)) if len(df) > 1 else 0.0
    return out


# ---------------------------------------------------------------- compute and experiment tracking

def compute_info():
    """CPU, RAM and GPU of this runtime, logged with every run."""
    ram_gb = None
    try:
        with open("/proc/meminfo") as f:
            ram_gb = round(int(next(l for l in f if l.startswith("MemTotal")).split()[1]) / 1024**2, 1)
    except (OSError, StopIteration):
        pass
    gpu = "none"
    if shutil.which("nvidia-smi"):
        r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True)
        gpu = r.stdout.strip() or "none"
    cpu = platform.processor() or platform.machine()
    try:
        with open("/proc/cpuinfo") as f:
            cpu = next(l for l in f if l.startswith("model name")).split(":", 1)[1].strip()
    except (OSError, StopIteration):
        pass
    return {"cpu": cpu, "cpu_cores": os.cpu_count(), "ram_gb": ram_gb, "gpu": gpu, "platform": platform.platform()}


MLFLOW_DIR = "/content/mlflow"        # same absolute path in every Colab session, so artifact paths stay valid
MLFLOW_PREFIX = "mlflow/"             # copy of the tracking store in the bucket


def mlflow_pull(bucket, local=MLFLOW_DIR, prefix=MLFLOW_PREFIX):
    """Copy the tracking store (SQLite database + artifacts) from the bucket, so earlier runs are kept."""
    n = 0
    for b in bucket.list_blobs(prefix=prefix):
        path = os.path.join(local, b.name[len(prefix):])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        b.download_to_filename(path)
        n += 1
    print(f"tracking store: {n} files copied from gs://.../{prefix}" if n else "tracking store: new (nothing in the bucket yet)")


def mlflow_push(bucket, local=MLFLOW_DIR, prefix=MLFLOW_PREFIX):
    """Copy the tracking store back to the bucket (bucket versioning keeps the earlier copies)."""
    n = 0
    for root, _, files in os.walk(local):
        for name in files:
            path = os.path.join(root, name)
            bucket.blob(prefix + os.path.relpath(path, local)).upload_from_filename(path)
            n += 1
    print(f"tracking store: {n} files copied to gs://.../{prefix}")


def mlflow_setup(mlflow, experiment, local=MLFLOW_DIR):
    """Local SQLite tracking store (the model registry needs a database) with artifacts next to it."""
    os.makedirs(f"{local}/artifacts", exist_ok=True)
    mlflow.set_tracking_uri(f"sqlite:///{local}/mlflow.db")
    if mlflow.get_experiment_by_name(experiment) is None:
        mlflow.create_experiment(experiment, artifact_location=f"file://{local}/artifacts")
    mlflow.set_experiment(experiment)


# ---------------------------------------------------------------- serving: model store, promotion, local service
# Used by notebooks 18 (inference service) and 19 (continuous training). The store layout is the one
# serving/app.py reads: <prefix>/champion.json (which version to serve) and <prefix>/v<N>/{model.joblib,metadata.json}.

SERVING_PREFIX = "models/serving"


def feature_kinds(groups):
    """Input features and how the service validates them: numeric (may be null), flag (0/1) or category (text)."""
    kind = {"category": "category", "flag": "flag"}
    return [{"name": n, "kind": kind.get(g, "numeric"), "group": g} for g, names in groups.items() for n in names]


def json_row(row, cols):
    """One feature row as JSON-ready values (NaN -> null, numpy types -> Python)."""
    out = {}
    for c in cols:
        v = row[c]
        if v is None or (isinstance(v, float) and np.isnan(v)):
            out[c] = None
        elif isinstance(v, (np.integer,)):
            out[c] = int(v)
        elif isinstance(v, (np.floating, float)):
            out[c] = None if np.isnan(v) else float(v)
        else:
            out[c] = v if isinstance(v, (int, str)) else str(v)
    return out


def publish_version(bucket, version, pipeline, meta, prefix=SERVING_PREFIX):
    """Write model version `version` to the serving store, once. If it is already there, the stored files are
    kept (a version never changes) and their metadata is returned."""
    import joblib
    folder = f"{prefix}/v{version}"
    if bucket.blob(f"{folder}/metadata.json").exists():
        stored = json.loads(bucket.blob(f"{folder}/metadata.json").download_as_text())
        print(f"version {version}: already in the serving store (kept as it is)")
        return stored
    buf = io.BytesIO()
    joblib.dump(pipeline, buf)
    raw = buf.getvalue()
    meta = {**meta, "version": int(version), "model_sha256": sha256(raw), "model_bytes": len(raw)}
    bucket.blob(f"{folder}/model.joblib").upload_from_string(raw, if_generation_match=0)
    bucket.blob(f"{folder}/metadata.json").upload_from_string(json.dumps(meta, indent=1, default=float),
                                                             content_type="application/json", if_generation_match=0)
    print(f"version {version}: written to gs://.../{folder}/ ({len(raw) / 1024:.0f} KB)")
    return meta


def read_pointer(bucket, prefix=SERVING_PREFIX):
    blob = bucket.blob(f"{prefix}/champion.json")
    return json.loads(blob.download_as_text()) if blob.exists() else None


def set_champion(bucket, version, reason, mlflow_client=None, model_name=None, prefix=SERVING_PREFIX):
    """Point the service at model `version` (promotion or rollback), keeping a history of every change.
    Also moves the MLflow registry alias 'champion', so the registry and the deployment agree."""
    assert bucket.blob(f"{prefix}/v{version}/metadata.json").exists(), f"version {version} is not in the serving store"
    blob = bucket.blob(f"{prefix}/champion.json")
    old, generation = None, 0
    if blob.exists():
        blob.reload()
        generation = blob.generation
        old = json.loads(blob.download_as_text(if_generation_match=generation))
    history = (old or {}).get("history", [])
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    history.append({"utc": stamp, "from": (old or {}).get("version"), "to": int(version), "reason": reason})
    pointer = {"version": int(version), "path": f"v{version}", "since_utc": stamp, "reason": reason,
               "previous": (old or {}).get("version"), "history": history}
    # if_generation_match: fails instead of overwriting if someone else changed the pointer meanwhile
    blob.upload_from_string(json.dumps(pointer, indent=1), content_type="application/json", if_generation_match=generation)
    if mlflow_client is not None:
        mlflow_client.set_registered_model_alias(model_name, "champion", str(version))
    print(f"champion: version {(old or {}).get('version')} -> {version} ({reason})")
    return pointer


def mirror_store(bucket, local, prefix=SERVING_PREFIX):
    """Copy the serving store to a local folder (for a service that cannot read the bucket itself)."""
    n = 0
    for b in bucket.list_blobs(prefix=prefix + "/"):
        path = os.path.join(local, b.name[len(prefix) + 1:])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        b.download_to_filename(tmp)
        os.replace(tmp, path)                       # atomic: the service never reads a half-written file
        n += 1
    return n


def start_service(store, port=8000, workers=1, poll_seconds=30, token="", app_dir="serving", project=None, timeout=90):
    """Start the prediction service (uvicorn) as a separate process; wait until /health answers.
    Returns (process, seconds until the service was ready)."""
    import sys
    import requests
    env = {**os.environ, "MODEL_STORE": store, "POLL_SECONDS": str(poll_seconds), "RELOAD_TOKEN": token}
    if project:
        env["GOOGLE_CLOUD_PROJECT"] = project
    cmd = [sys.executable, "-m", "uvicorn", "app:app", "--app-dir", app_dir, "--host", "127.0.0.1",
           "--port", str(port), "--workers", str(workers), "--log-level", "warning"]
    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    while time.perf_counter() - t0 < timeout:
        if proc.poll() is not None:
            raise RuntimeError("service stopped:\n" + proc.stdout.read())
        try:
            if requests.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                return proc, time.perf_counter() - t0
        except requests.RequestException:
            pass
        time.sleep(0.2)
    proc.kill()
    raise TimeoutError("service did not become ready")


def stop_service(proc):
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


def worker_versions(url, tries=30):
    """Ask /health repeatedly and collect the model version each worker process reports."""
    import requests
    seen = {}
    for _ in range(tries):
        h = requests.get(f"{url}/health", timeout=5).json()
        seen[h["pid"]] = h["model_version"]
    return seen
