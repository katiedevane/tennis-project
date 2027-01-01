"""Tests for the prediction service: run with `pytest -q serving/test_app.py` (notebook 18 runs them).

A small pipeline of the same shape as the real one (imputer + scaler + one-hot encoder + logistic regression)
is fitted on random data and written to a temporary model store, as version 1 and version 2.
"""
import hashlib
import json

import joblib
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

import app as service

FEATURES = [{"name": "log_rank_ratio", "kind": "numeric"}, {"name": "temp", "kind": "numeric"},
            {"name": "a_unranked", "kind": "flag"}, {"name": "surface", "kind": "category"}]
EXAMPLE = {"log_rank_ratio": 0.5, "temp": 20.0, "a_unranked": 0, "surface": "hard"}


def write_version(store, version, C):
    rng = np.random.default_rng(version)
    X = pd.DataFrame({"log_rank_ratio": rng.normal(size=300), "temp": rng.normal(20, 5, 300),
                      "a_unranked": rng.integers(0, 2, 300), "surface": rng.choice(["hard", "clay", "grass"], 300)})
    y = (X["log_rank_ratio"] + rng.normal(size=300) > 0).astype(int)
    pipe = Pipeline([("features", ColumnTransformer([
        ("num", Pipeline([("impute", SimpleImputer(strategy="median")), ("scale", StandardScaler())]), ["log_rank_ratio", "temp"]),
        ("flag", "passthrough", ["a_unranked"]),
        ("cat", OneHotEncoder(handle_unknown="ignore"), ["surface"])])),
        ("model", LogisticRegression(C=C))]).fit(X, y)
    folder = store / f"v{version}"
    folder.mkdir(parents=True)
    joblib.dump(pipe, folder / "model.joblib")
    meta = {"version": version, "model_sha256": hashlib.sha256((folder / "model.joblib").read_bytes()).hexdigest(),
            "features": FEATURES, "example_input": EXAMPLE}
    (folder / "metadata.json").write_text(json.dumps(meta))


def point_to(store, version):
    (store / "champion.json").write_text(json.dumps({"version": version, "path": f"v{version}"}))


@pytest.fixture
def store(tmp_path, monkeypatch):
    write_version(tmp_path, 1, C=1.0)
    write_version(tmp_path, 2, C=0.01)
    point_to(tmp_path, 1)
    monkeypatch.setattr(service, "MODEL_STORE", str(tmp_path))
    monkeypatch.setattr(service, "POLL_SECONDS", 0)
    monkeypatch.setattr(service, "RELOAD_TOKEN", "secret")
    service.SERVING.model = None
    return tmp_path


@pytest.fixture
def client(store):
    with TestClient(service.app) as c:
        yield c


def test_health_reports_the_champion(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["model_version"] == 1


def test_predict_returns_probabilities_and_echoes_ids(client):
    rows = [EXAMPLE | {"id": "m1"}, EXAMPLE | {"id": 7, "log_rank_ratio": -1.0}]
    r = client.post("/predict", json={"matches": rows})
    assert r.status_code == 200
    body = r.json()
    assert body["model_version"] == 1 and body["n"] == 2
    assert [p["id"] for p in body["predictions"]] == ["m1", 7]
    for p in body["predictions"]:
        assert 0 <= p["p_a_wins"] <= 1 and abs(p["p_a_wins"] + p["p_b_wins"] - 1) < 1e-12
    assert body["predictions"][0]["p_a_wins"] > body["predictions"][1]["p_a_wins"]   # better rank ratio, higher chance


def test_same_as_the_pipeline_itself(client, store):
    pipe = joblib.load(store / "v1" / "model.joblib")
    expected = pipe.predict_proba(pd.DataFrame([EXAMPLE]))[0, 1]
    got = client.post("/predict", json={"matches": [EXAMPLE]}).json()["predictions"][0]["p_a_wins"]
    assert abs(got - expected) < 1e-12


def test_null_numeric_is_imputed_and_unseen_category_allowed(client):
    r = client.post("/predict", json={"matches": [EXAMPLE | {"temp": None, "surface": "carpet"}]})
    assert r.status_code == 200


@pytest.mark.parametrize("row, message", [
    ({k: v for k, v in EXAMPLE.items() if k != "temp"}, "missing"),
    (EXAMPLE | {"temp": "warm"}, "must be a number"),
    (EXAMPLE | {"a_unranked": 2}, "must be 0 or 1"),
    (EXAMPLE | {"surface": 3}, "must be text"),
    (EXAMPLE | {"height": 180}, "unknown fields"),
])
def test_invalid_input_is_rejected_with_a_reason(client, row, message):
    r = client.post("/predict", json={"matches": [row]})
    assert r.status_code == 422 and message in json.dumps(r.json())


def test_too_many_matches(client, monkeypatch):
    monkeypatch.setattr(service, "MAX_BATCH", 3)
    assert client.post("/predict", json={"matches": [EXAMPLE] * 4}).status_code == 413


def test_reload_needs_the_token(client, store):
    point_to(store, 2)
    assert client.post("/reload").status_code == 403
    assert client.get("/health").json()["model_version"] == 1


def test_promotion_and_rollback(client, store):
    before = client.post("/predict", json={"matches": [EXAMPLE]}).json()["predictions"][0]["p_a_wins"]
    point_to(store, 2)
    r = client.post("/reload", headers={"X-Reload-Token": "secret"})
    assert r.json()["changed"] and r.json()["model_version"] == 2
    after = client.post("/predict", json={"matches": [EXAMPLE]}).json()
    assert after["model_version"] == 2 and after["predictions"][0]["p_a_wins"] != before
    point_to(store, 1)                                                  # rollback
    client.post("/reload", headers={"X-Reload-Token": "secret"})
    assert client.get("/health").json()["model_version"] == 1


def test_corrupt_model_is_not_swapped_in(client, store):
    (store / "v2" / "model.joblib").write_bytes(b"not a model")
    point_to(store, 2)
    r = client.post("/reload", headers={"X-Reload-Token": "secret"}).json()
    assert not r["changed"] and r["model_version"] == 1 and "checksum" in r["last_reload_error"]
    assert client.post("/predict", json={"matches": [EXAMPLE]}).status_code == 200
