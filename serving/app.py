"""WTA match prediction service (FastAPI).

Serves the current champion model: a scikit-learn Pipeline (fitted transformer + model) saved with joblib.

Model store layout (a folder, or a gs:// bucket prefix; set with MODEL_STORE):
    champion.json          pointer to the version to serve: {"version": 3, "path": "v3", ...}
    v3/model.joblib        the fitted pipeline
    v3/metadata.json       version, sha256 of model.joblib, input features and their kinds, training data, metrics

Each worker process loads the version named in champion.json at start-up and then checks the pointer every
POLL_SECONDS, so a promotion or a rollback (changing champion.json) reaches every worker without a restart.
POST /reload makes the worker that receives it check at once. A new version is only swapped in after its
checksum and a test prediction pass; otherwise the worker keeps serving the old one.

Environment variables:
    MODEL_STORE    folder or gs://bucket/prefix of the model store (default: model_store)
    POLL_SECONDS   how often each worker re-reads champion.json (default 30; 0 = never)
    RELOAD_TOKEN   required in the X-Reload-Token header of POST /reload (empty = /reload disabled)
    MAX_BATCH      most matches per request (default 1000)
"""
import asyncio
import hashlib
import io
import json
import math
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Optional, Union

import joblib
import numpy as np
import pandas as pd
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

MODEL_STORE = os.environ.get("MODEL_STORE", "model_store")
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "30"))
RELOAD_TOKEN = os.environ.get("RELOAD_TOKEN", "")
MAX_BATCH = int(os.environ.get("MAX_BATCH", "1000"))


# ---------------------------------------------------------------- model store (local folder or GCS)

def read_bytes(relative_path):
    if MODEL_STORE.startswith("gs://"):
        from google.cloud import storage            # only needed when the store is a bucket
        bucket_name, _, prefix = MODEL_STORE[5:].partition("/")
        blob = storage.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT")).bucket(bucket_name).blob(f"{prefix.rstrip('/')}/{relative_path}".lstrip("/"))
        return blob.download_as_bytes()
    with open(os.path.join(MODEL_STORE, relative_path), "rb") as f:
        return f.read()


def read_json(relative_path):
    return json.loads(read_bytes(relative_path))


class LoadedModel:
    """One model version: the pipeline plus what the service needs to validate requests."""

    def __init__(self, pointer):
        meta = read_json(f"{pointer['path']}/metadata.json")
        raw = read_bytes(f"{pointer['path']}/model.joblib")
        if hashlib.sha256(raw).hexdigest() != meta["model_sha256"]:
            raise ValueError(f"model.joblib of version {meta['version']} does not match its checksum")
        t0 = time.perf_counter()
        self.pipeline = joblib.load(io.BytesIO(raw))
        self.meta = meta
        self.version = meta["version"]
        self.features = meta["features"]                       # [{"name", "kind", ...}] in input order
        self.names = [f["name"] for f in self.features]
        self.kinds = {f["name"]: f["kind"] for f in self.features}
        p = self.predict([meta["example_input"]])[0]           # test prediction before it is used
        if not 0 <= p <= 1:
            raise ValueError("test prediction is not a probability")
        self.load_seconds = time.perf_counter() - t0
        self.loaded_utc = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def predict(self, rows):
        frame = pd.DataFrame(rows, columns=self.names)
        for name, kind in self.kinds.items():
            if kind == "category":
                frame[name] = frame[name].astype(object)
            else:
                frame[name] = pd.to_numeric(frame[name], errors="raise").astype(float)
        return self.pipeline.predict_proba(frame)[:, 1]


class Serving:
    """The model this worker serves, swapped atomically under a lock."""

    def __init__(self):
        self.lock = threading.Lock()
        self.model = None
        self.stats = {"requests": 0, "matches": 0, "errors": 0, "predict_seconds": 0.0, "reloads": 0,
                      "failed_reloads": 0, "last_reload_error": None}

    def check_pointer(self):
        """Load the version named in champion.json if it differs from the one being served."""
        pointer = read_json("champion.json")
        if self.model is not None and pointer["version"] == self.model.version:
            return False
        try:
            new = LoadedModel(pointer)
        except Exception as e:                                  # keep serving the old model
            self.stats["failed_reloads"] += 1
            self.stats["last_reload_error"] = f"{type(e).__name__}: {e}"
            if self.model is None:
                raise
            return False
        with self.lock:
            self.model = new
            self.stats["reloads"] += 1
        return True


SERVING = Serving()


async def poll_pointer():
    while True:
        await asyncio.sleep(POLL_SECONDS)
        try:
            await asyncio.to_thread(SERVING.check_pointer)
        except Exception as e:                                  # store unreachable: keep serving, try again later
            SERVING.stats["last_reload_error"] = f"{type(e).__name__}: {e}"


@asynccontextmanager
async def lifespan(app):
    SERVING.check_pointer()                                     # fails fast if no valid model can be loaded
    task = asyncio.create_task(poll_pointer()) if POLL_SECONDS > 0 else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="WTA match prediction", version="1.0", lifespan=lifespan,
              description="Probability that player A wins a WTA main-draw singles match, from pre-match features.")


@app.middleware("http")
async def worker_header(request, call_next):
    """Say which worker process answered, so a load test can see how requests are spread over the workers."""
    response = await call_next(request)
    response.headers["x-worker-pid"] = str(os.getpid())
    return response


# ---------------------------------------------------------------- request and response schemas

Value = Optional[Union[float, int, str, bool]]


class PredictRequest(BaseModel):
    matches: list[dict[str, Value]] = Field(..., min_length=1,
                                            description="One object per match: the model's input features "
                                                        "(see GET /model), plus an optional 'id' echoed back.")


class Prediction(BaseModel):
    id: Optional[Union[str, int]] = None
    p_a_wins: float
    p_b_wins: float


class PredictResponse(BaseModel):
    model_version: int
    n: int
    predictions: list[Prediction]
    predict_ms: float


def validate(rows, model):
    """Every feature present, with the right kind of value. Numeric features may be null (the pipeline
    imputes them); flags must be 0 or 1; categories must be text (unseen categories are allowed)."""
    problems = []
    for i, row in enumerate(rows):
        missing = [n for n in model.names if n not in row]
        if missing:
            problems.append(f"match {i}: missing {missing}")
        extra = [k for k in row if k not in model.kinds and k != "id"]
        if extra:
            problems.append(f"match {i}: unknown fields {extra}")
        for name in model.names:
            v, kind = row.get(name), model.kinds[name]
            if kind == "category":
                if not isinstance(v, str):
                    problems.append(f"match {i}: {name} must be text")
            elif kind == "flag":
                if v not in (0, 1) or isinstance(v, str):
                    problems.append(f"match {i}: {name} must be 0 or 1")
            elif v is not None and (isinstance(v, (str, bool)) or not math.isfinite(float(v))):
                problems.append(f"match {i}: {name} must be a number or null")
        if len(problems) > 20:
            break
    return problems


# ---------------------------------------------------------------- endpoints

@app.get("/health")
def health():
    m = SERVING.model
    return {"status": "ok", "model_version": m.version, "loaded_utc": m.loaded_utc, "pid": os.getpid()}


@app.get("/model")
def model_info():
    m = SERVING.model
    return {k: v for k, v in m.meta.items() if k != "example_input"} | {"load_seconds": m.load_seconds,
                                                                         "pid": os.getpid()}


@app.get("/metrics")
def metrics():
    """Counters of this worker process (each worker keeps its own)."""
    s = dict(SERVING.stats)
    s["mean_predict_ms"] = 1000 * s["predict_seconds"] / s["requests"] if s["requests"] else None
    return s | {"pid": os.getpid(), "model_version": SERVING.model.version}


@app.post("/predict", response_model=PredictResponse)
def predict(request: PredictRequest):
    # a plain (not async) function: FastAPI runs it in a thread pool, so slow predictions don't block the server
    model = SERVING.model                                   # one consistent version for the whole request
    rows = request.matches
    if len(rows) > MAX_BATCH:
        SERVING.stats["errors"] += 1
        raise HTTPException(413, f"At most {MAX_BATCH} matches per request")
    problems = validate(rows, model)
    if problems:
        SERVING.stats["errors"] += 1
        raise HTTPException(422, problems)
    t0 = time.perf_counter()
    p = model.predict(rows)
    seconds = time.perf_counter() - t0
    SERVING.stats["requests"] += 1
    SERVING.stats["matches"] += len(rows)
    SERVING.stats["predict_seconds"] += seconds
    return {"model_version": model.version, "n": len(rows), "predict_ms": 1000 * seconds,
            "predictions": [{"id": r.get("id"), "p_a_wins": float(x), "p_b_wins": float(1 - x)} for r, x in zip(rows, p)]}


@app.post("/reload")
def reload(x_reload_token: str = Header(default="")):
    if not RELOAD_TOKEN or x_reload_token != RELOAD_TOKEN:
        raise HTTPException(403, "Reload not allowed")
    changed = SERVING.check_pointer()
    return {"changed": changed, "model_version": SERVING.model.version, "pid": os.getpid(),
            "last_reload_error": SERVING.stats["last_reload_error"]}
