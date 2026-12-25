"""Harm model: P(acting on a stale view breaks this consumer | observable features).

Online Bayesian logistic regression.  Each label performs one Newton step on the
Laplace approximation, so the posterior stays a Gaussian that can be stored in
the project database and restored after a crash.
"""
from __future__ import annotations

import json
import math

import numpy as np

KINDS = ("doc", "added", "internal", "optional_param", "signature", "removed")
FEATURES = ("bias", *(f"kind={k}" for k in KINDS), "referenced", "declared",
            *(f"ref&{k}" for k in ("internal", "optional_param", "signature", "removed")), "log_size")


def featurize(kind: str, referenced: bool, declared: bool, size_tokens: float) -> np.ndarray:
    x = np.zeros(len(FEATURES))
    x[0] = 1.0
    if kind in KINDS:
        x[1 + KINDS.index(kind)] = 1.0
    x[7], x[8] = float(referenced), float(declared)
    if referenced and kind in KINDS[2:]:
        x[9 + KINDS.index(kind) - 2] = 1.0
    x[13] = math.log1p(max(size_tokens, 0.0)) / 8.0
    return x


class HarmModel:
    def __init__(self, prior_logit: float = -1.0, prior_var: float = 4.0, forget: float = 1.0):
        d = len(FEATURES)
        self.mu = np.zeros(d)
        self.mu[0] = prior_logit
        self.cov = np.eye(d) * prior_var
        self.prior_var, self.forget, self.n = prior_var, forget, 0

    def predict(self, x: np.ndarray) -> float:
        s = float(x @ self.mu)
        v = float(x @ self.cov @ x)
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, s / math.sqrt(1 + math.pi * v / 8)))))

    def update(self, x: np.ndarray, y: float, weight: float = 1.0) -> None:
        if self.forget < 1.0:  # inflate uncertainty so old evidence fades under drift
            self.cov = np.minimum(self.cov / self.forget, self.prior_var * np.eye(len(x)) + np.abs(self.cov))
        s = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, float(x @ self.mu)))))
        h = max(s * (1 - s), 1e-3) * weight
        cx = self.cov @ x
        self.cov -= np.outer(cx, cx) * h / (1.0 + h * float(x @ cx))
        self.mu += self.cov @ x * (y - s) * weight
        self.n += 1

    def dumps(self) -> str:
        return json.dumps({"mu": self.mu.tolist(), "cov": self.cov.tolist(), "n": self.n,
                           "prior_var": self.prior_var, "forget": self.forget})

    @classmethod
    def loads(cls, s: str) -> "HarmModel":
        d = json.loads(s)
        m = cls(prior_var=d["prior_var"], forget=d["forget"])
        m.mu, m.cov, m.n = np.array(d["mu"]), np.array(d["cov"]), d["n"]
        return m
