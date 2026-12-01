"""How alike two songs sound (style / feel), from scan_style.py's AST fingerprint (data/style_emb.npz).

Host 12-01: the liked test pairs stayed in one style (kyuchek -> kyuchek, even with a big energy jump); the meh
ones jumped style mid-block (upbeat pop-folk -> a late-night emotional song): "songs kinda unmatching". The
planner only compared the coarse bucket (W/C/R/K/L/P) and the kyuchek-feel flag.

sim(a, b): cosine of the two songs' mean AST embeddings after standardising every dimension over the library (raw
AST embeddings all point the same way - 'it is music' - so raw cosines are 0.9+ for any pair) and a PCA to the
top DIMS directions. z(a, b): the same as a z-score against random library pairs, so a weight means the same
whatever the spread. None when either song has no fingerprint (new requests): no bonus, no penalty."""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np

DATA = Path(__file__).resolve().parent.parent / "data"
EMB = DATA / "style_emb.npz"
DIMS = 32

_S: dict = {"mt": None, "row": {}, "X": None, "mu": 0.0, "sd": 1.0, "checked": 0.0}


def _load() -> dict:
    now = time.monotonic()
    if now - _S["checked"] < 30:      # pick() asks thousands of times (2-step lookahead): stat at most every 30 s
        return _S
    _S["checked"] = now
    try:
        mt = EMB.stat().st_mtime
    except OSError:
        _S.update(mt=None, row={}, X=None)
        return _S
    if mt == _S["mt"]:
        return _S
    try:
        with np.load(EMB) as z:   # closed at once: an open NpzFile locks the file against scan_style's save
            ids, X = z["ids"], z["emb"].astype(np.float64)
    except Exception:  # noqa: BLE001  (half-written file: keep the old one)
        return _S
    if len(ids) < 50:
        _S.update(mt=mt, row={}, X=None)
        return _S
    X = (X - X.mean(axis=0)) / (X.std(axis=0) + 1e-6)
    _, _, vt = np.linalg.svd(X, full_matrices=False)
    X = X @ vt[:DIMS].T
    X /= np.linalg.norm(X, axis=1, keepdims=True) + 1e-9
    rng = np.random.default_rng(0)
    a, b = rng.integers(0, len(X), 4000), rng.integers(0, len(X), 4000)
    keep = a != b
    s = np.einsum("ij,ij->i", X[a[keep]], X[b[keep]])
    _S.update(mt=mt, row={int(i): k for k, i in enumerate(ids)}, X=X, mu=float(s.mean()), sd=float(s.std() or 1.0))
    return _S


def sim(a: int, b: int) -> float | None:
    S = _load()
    ra, rb = S["row"].get(int(a)), S["row"].get(int(b))
    if ra is None or rb is None:
        return None
    return float(S["X"][ra] @ S["X"][rb])


def z(a: int, b: int) -> float | None:
    s = sim(a, b)
    return None if s is None else (s - _S["mu"]) / _S["sd"]


def known(i: int) -> bool:
    return int(i) in _load()["row"]
