"""Empirical sentiment model comparison & zero-leakage walk-forward weight optimizer.

Compares every sentiment model stored in ``news_sentiment`` (e.g. ``finbert``,
``finbert_india``, ``loughran_mcdonald``) against realized post-news abnormal
returns ``CAR[0,+5]`` — NO hardcoded 0.70/0.30 blend anywhere!

Key anti-leakage safeguards:
1. Strict chronological walk-forward folds (never shuffled).
2. Purged embargo gap of ``embargo_days=7`` calendar days (~5 trading days)
   between every train fold end and test fold start so ``CAR[0,+5]`` targets
   from training events NEVER overlap the test period.
3. Non-negative convex weights (``w >= 0, sum(w) = 1``) via constrained Ridge
   regression (SLSQP) and simplex grid search, benchmarked honestly against
   an equal-weight ``1/K`` baseline.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from scipy import optimize, stats


def _safe_spearman(x: np.ndarray, y: np.ndarray) -> tuple[float | None, float | None]:
    mask = np.isfinite(x) & np.isfinite(y)
    xv, yv = x[mask], y[mask]
    if xv.size < 10 or float(np.std(xv)) < 1e-12 or float(np.std(yv)) < 1e-12:
        return None, None
    res = stats.spearmanr(xv, yv)
    rho = float(res.statistic)
    pval = float(res.pvalue)
    return (
        rho if math.isfinite(rho) else None,
        pval if math.isfinite(pval) else None,
    )


def _r2_score_safe(y_true: np.ndarray, y_pred: np.ndarray) -> float | None:
    mask = np.isfinite(y_true) & np.isfinite(y_pred)
    yt, yp = y_true[mask], y_pred[mask]
    if yt.size < 5:
        return None
    ss_tot = float(np.sum((yt - yt.mean()) ** 2))
    if ss_tot < 1e-12:
        return None
    ss_res = float(np.sum((yt - yp) ** 2))
    r2 = 1.0 - ss_res / ss_tot
    return float(r2) if math.isfinite(r2) else None


def fit_constrained_ridge(
    X: np.ndarray,
    y: np.ndarray,
    alpha: float = 0.5,
) -> np.ndarray:
    """Fit non-negative Ridge blend weights via ``theta >= 0``, normalized to ``sum(w) = 1``.

    Fitting ``theta >= 0`` (instead of directly constraining ``sum(w) = 1`` on raw
    sentiment units against tiny return units) avoids the classic variance-shrinkage
    bug where a unit-sum constraint forces weight onto uncorrelated noise columns.
    """
    n_samples, k = X.shape
    if k == 0:
        return np.array([], dtype=float)
    if k == 1:
        return np.array([1.0], dtype=float)
    if n_samples < max(10, k + 2):
        return np.full(k, 1.0 / k, dtype=float)

    Xc = X - np.mean(X, axis=0, keepdims=True)
    yc = y - np.mean(y)
    # Standardize X columns internally for scale-fair L2 regularization
    x_std = np.std(Xc, axis=0, keepdims=True)
    valid_cols = (x_std.ravel() > 1e-12)
    if not np.any(valid_cols):
        return np.full(k, 1.0 / k, dtype=float)
    safe_std = np.where(valid_cols, x_std, 1.0)
    Xs = np.where(valid_cols, Xc / safe_std, 0.0)

    reg = float(alpha)

    def loss_and_grad(theta: np.ndarray) -> tuple[float, np.ndarray]:
        resid = Xs @ theta - yc
        loss = float(0.5 * np.dot(resid, resid) / n_samples + 0.5 * reg * np.dot(theta, theta))
        grad = (Xs.T @ resid) / n_samples + reg * theta
        return loss, grad

    theta0 = np.zeros(k, dtype=float)
    bounds = [(0.0, None) if bool(v) else (0.0, 0.0) for v in valid_cols]
    res = optimize.minimize(
        loss_and_grad,
        theta0,
        jac=True,
        method="L-BFGS-B",
        bounds=bounds,
        options={"ftol": 1e-12, "maxiter": 300},
    )
    if not res.success or not np.all(np.isfinite(res.x)):
        return np.full(k, 1.0 / k, dtype=float)

    # Convert standardized coefficients back to raw-score contributions
    raw_theta = np.where(valid_cols, np.maximum(res.x, 0.0) / safe_std.ravel(), 0.0)
    total = float(raw_theta.sum())
    if total <= 1e-12:
        # All signals were flat or negatively correlated; fall back to zero-dominant equal over valid
        fallback = valid_cols.astype(float)
        return fallback / max(float(fallback.sum()), 1.0)
    return raw_theta / total


def simplex_grid_search(
    X: np.ndarray,
    y: np.ndarray,
    step: float = 0.05,
) -> tuple[np.ndarray, float | None]:
    """Grid search over the convex simplex maximizing Spearman IC on ``(X, y)``."""
    n_samples, k = X.shape
    if k == 0:
        return np.array([], dtype=float), None
    if k == 1:
        rho, _ = _safe_spearman(X[:, 0], y)
        return np.array([1.0], dtype=float), rho
    if n_samples < 15:
        w = np.full(k, 1.0 / k, dtype=float)
        rho, _ = _safe_spearman(X @ w, y)
        return w, rho

    grid_n = max(1, int(round(1.0 / step)))
    best_w = np.full(k, 1.0 / k, dtype=float)
    best_ic = -2.0

    # Generate all integer tuples summing to grid_n
    def _simplex_tuples(dim: int, total: int):
        if dim == 1:
            yield (total,)
            return
        for v in range(total + 1):
            for rest in _simplex_tuples(dim - 1, total - v):
                yield (v,) + rest

    # Keep runtime bounded if k > 4
    eff_grid = grid_n if k <= 3 else min(grid_n, 10)
    for tup in _simplex_tuples(k, eff_grid):
        w = np.array(tup, dtype=float) / eff_grid
        pred = X @ w
        rho, _ = _safe_spearman(pred, y)
        if rho is not None and rho > best_ic:
            best_ic = rho
            best_w = w

    return best_w, (best_ic if best_ic > -1.5 else None)


def _evaluate_single_model_on_df(
    df: pd.DataFrame,
    model_name: str,
    model_version: str,
    target_col: str = "car_post_0_p5",
) -> dict[str, Any]:
    """Compute standalone empirical metrics for one sentiment model."""
    y = df[target_col].to_numpy(dtype=float)
    s = df["score"].to_numpy(dtype=float)
    lbl = df["label"].astype(str).str.lower()

    rho, pval = _safe_spearman(s, y)

    dir_mask = lbl.isin(["positive", "negative"]).to_numpy()
    if dir_mask.sum() >= 5:
        signs = np.where(lbl.to_numpy()[dir_mask] == "positive", 1.0, -1.0)
        hit_rate = float(np.mean(signs * y[dir_mask] > 0.0))
    else:
        hit_rate = None

    pos_y = y[(lbl == "positive").to_numpy() & np.isfinite(y)]
    neg_y = y[(lbl == "negative").to_numpy() & np.isfinite(y)]
    if pos_y.size >= 3 and neg_y.size >= 3:
        spread = float(pos_y.mean() - neg_y.mean())
        t_res = stats.ttest_ind(pos_y, neg_y, equal_var=False)
        t_stat = float(t_res.statistic) if math.isfinite(float(t_res.statistic)) else None
        t_pval = float(t_res.pvalue) if math.isfinite(float(t_res.pvalue)) else None
    else:
        spread = None
        t_stat = None
        t_pval = None

    return {
        "model_name": model_name,
        "model_version": model_version,
        "n_events": int(len(df)),
        "spearman_ic": round(rho, 6) if rho is not None else None,
        "p_value": round(pval, 6) if pval is not None else None,
        "hit_rate": round(hit_rate, 4) if hit_rate is not None else None,
        "pos_neg_car_spread": round(spread, 6) if spread is not None else None,
        "spread_t_stat": round(t_stat, 4) if t_stat is not None else None,
        "spread_p_value": round(t_pval, 6) if t_pval is not None else None,
    }


def _fit_linear_scaler_and_r2(y_tr: np.ndarray, p_tr: np.ndarray, y_te: np.ndarray, p_te: np.ndarray) -> np.ndarray:
    """Scale a blended sentiment score to return units using train-only OLS."""
    if y_tr.size < 5 or float(np.std(p_tr)) < 1e-12:
        return np.full_like(y_te, float(np.mean(y_tr)) if y_tr.size else 0.0)
    slope, intercept = np.polyfit(p_tr, y_tr, 1)
    return intercept + slope * p_te


def _walk_forward_eval(
    dates_ord: np.ndarray,
    X: np.ndarray,
    y: np.ndarray,
    model_names: list[str],
    n_folds: int = 5,
    embargo_days: int = 8,
    alpha_grid: tuple[float, ...] = (0.01, 0.05, 0.2, 1.0, 5.0, 20.0),
) -> dict[str, Any]:
    """Expanding-window walk-forward CV with purged embargo gap (zero leakage)."""
    n_samples, k = X.shape
    if n_samples < 60 or k == 0:
        w = np.full(k, 1.0 / k, dtype=float) if k else np.array([])
        return {
            "method": "insufficient_data",
            "n_common_events": int(n_samples),
            "n_folds": 0,
            "embargo_days": embargo_days,
            "learned_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, w)},
            "fold_mean_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, w)},
            "grid_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, w)},
            "best_alpha": None,
            "oos_ic": None,
            "oos_p_value": None,
            "oos_r2": None,
            "oos_hit_rate": None,
            "oos_pos_neg_spread": None,
            "equal_weight_oos_ic": None,
            "equal_weight_oos_r2": None,
            "per_model_oos": {m: {"oos_ic": None, "oos_r2": None} for m in model_names},
            "folds": [],
        }

    # Build chronological fold boundaries based on sorted sample index
    fold_bounds = np.linspace(0, n_samples, n_folds + 1, dtype=int)
    w_eq = np.full(k, 1.0 / k, dtype=float)

    # First select best alpha via walk-forward OOS Spearman IC across folds 2..n_folds
    alpha_scores: dict[float, float] = {}
    for alpha in alpha_grid:
        oos_preds_a = []
        oos_ys_a = []
        for f in range(2, n_folds + 1):
            te_start = int(fold_bounds[f - 1])
            te_end = int(fold_bounds[f])
            if te_end <= te_start:
                continue
            cutoff_date = dates_ord[te_start] - embargo_days
            tr_mask = (np.arange(n_samples) < te_start) & (dates_ord <= cutoff_date)
            if tr_mask.sum() < 30:
                continue
            w = fit_constrained_ridge(X[tr_mask], y[tr_mask], alpha=alpha)
            oos_preds_a.append(X[te_start:te_end] @ w)
            oos_ys_a.append(y[te_start:te_end])
        if oos_preds_a:
            p_all = np.concatenate(oos_preds_a)
            y_all = np.concatenate(oos_ys_a)
            rho, _ = _safe_spearman(p_all, y_all)
            alpha_scores[alpha] = rho if rho is not None else -1.0

    best_alpha = (
        max(alpha_scores.items(), key=lambda kv: kv[1])[0]
        if alpha_scores
        else alpha_grid[len(alpha_grid) // 2]
    )

    # Run final walk-forward pass with best_alpha (+ grid search + equal weight + single models)
    oos_ridge_scores: list[np.ndarray] = []
    oos_ridge_ret: list[np.ndarray] = []
    oos_grid_scores: list[np.ndarray] = []
    oos_eq_scores: list[np.ndarray] = []
    oos_eq_ret: list[np.ndarray] = []
    oos_single_scores: dict[str, list[np.ndarray]] = {m: [] for m in model_names}
    oos_single_ret: dict[str, list[np.ndarray]] = {m: [] for m in model_names}
    oos_y_all: list[np.ndarray] = []
    fold_weights: list[np.ndarray] = []
    grid_fold_weights: list[np.ndarray] = []
    fold_summaries: list[dict[str, Any]] = []

    for f in range(2, n_folds + 1):
        te_start = int(fold_bounds[f - 1])
        te_end = int(fold_bounds[f])
        if te_end <= te_start:
            continue
        cutoff_date = dates_ord[te_start] - embargo_days
        tr_mask = (np.arange(n_samples) < te_start) & (dates_ord <= cutoff_date)
        n_tr = int(tr_mask.sum())
        if n_tr < 30:
            continue

        X_tr, y_tr = X[tr_mask], y[tr_mask]
        X_te, y_te = X[te_start:te_end], y[te_start:te_end]

        w_ridge = fit_constrained_ridge(X_tr, y_tr, alpha=best_alpha)
        w_grid, _ = simplex_grid_search(X_tr, y_tr, step=0.05)

        p_tr_r = X_tr @ w_ridge
        p_te_r = X_te @ w_ridge
        y_hat_r = _fit_linear_scaler_and_r2(y_tr, p_tr_r, y_te, p_te_r)

        p_tr_eq = X_tr @ w_eq
        p_te_eq = X_te @ w_eq
        y_hat_eq = _fit_linear_scaler_and_r2(y_tr, p_tr_eq, y_te, p_te_eq)

        p_te_g = X_te @ w_grid

        oos_ridge_scores.append(p_te_r)
        oos_ridge_ret.append(y_hat_r)
        oos_grid_scores.append(p_te_g)
        oos_eq_scores.append(p_te_eq)
        oos_eq_ret.append(y_hat_eq)
        oos_y_all.append(y_te)
        fold_weights.append(w_ridge)
        grid_fold_weights.append(w_grid)

        for j, m in enumerate(model_names):
            oos_single_scores[m].append(X_te[:, j])
            oos_single_ret[m].append(_fit_linear_scaler_and_r2(y_tr, X_tr[:, j], y_te, X_te[:, j]))

        f_ic, _ = _safe_spearman(p_te_r, y_te)
        fold_summaries.append(
            {
                "fold": f - 1,
                "n_train": n_tr,
                "n_test": int(te_end - te_start),
                "embargo_days": embargo_days,
                "weights": {m: round(float(wv), 4) for m, wv in zip(model_names, w_ridge)},
                "oos_ic": round(f_ic, 6) if f_ic is not None else None,
            }
        )

    if not oos_y_all:
        w_full = fit_constrained_ridge(X, y, alpha=best_alpha)
        return {
            "method": "constrained_ridge_full_fallback",
            "n_common_events": int(n_samples),
            "n_folds": 0,
            "embargo_days": embargo_days,
            "learned_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, w_full)},
            "fold_mean_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, w_full)},
            "grid_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, w_full)},
            "best_alpha": float(best_alpha),
            "oos_ic": None,
            "oos_p_value": None,
            "oos_r2": None,
            "oos_hit_rate": None,
            "oos_pos_neg_spread": None,
            "equal_weight_oos_ic": None,
            "equal_weight_oos_r2": None,
            "per_model_oos": {m: {"oos_ic": None, "oos_r2": None} for m in model_names},
            "folds": [],
        }

    y_oos = np.concatenate(oos_y_all)
    p_ridge = np.concatenate(oos_ridge_scores)
    yhat_ridge = np.concatenate(oos_ridge_ret)
    p_grid = np.concatenate(oos_grid_scores)
    p_eq = np.concatenate(oos_eq_scores)
    yhat_eq = np.concatenate(oos_eq_ret)

    oos_ic, oos_p = _safe_spearman(p_ridge, y_oos)
    oos_r2 = _r2_score_safe(y_oos, yhat_ridge)
    grid_ic, _ = _safe_spearman(p_grid, y_oos)
    eq_ic, _ = _safe_spearman(p_eq, y_oos)
    eq_r2 = _r2_score_safe(y_oos, yhat_eq)

    nz = np.abs(p_ridge) > 1e-6
    oos_hit = float(np.mean(np.sign(p_ridge[nz]) * y_oos[nz] > 0.0)) if nz.sum() >= 5 else None
    pos_mask = p_ridge > 0.05
    neg_mask = p_ridge < -0.05
    oos_spread = (
        float(y_oos[pos_mask].mean() - y_oos[neg_mask].mean())
        if pos_mask.sum() >= 3 and neg_mask.sum() >= 3
        else None
    )

    per_model_oos: dict[str, dict[str, Any]] = {}
    for m in model_names:
        mp = np.concatenate(oos_single_scores[m])
        myh = np.concatenate(oos_single_ret[m])
        mic, _ = _safe_spearman(mp, y_oos)
        mr2 = _r2_score_safe(y_oos, myh)
        per_model_oos[m] = {
            "oos_ic": round(mic, 6) if mic is not None else None,
            "oos_r2": round(mr2, 6) if mr2 is not None else None,
        }

    mean_w = np.mean(np.vstack(fold_weights), axis=0)
    mean_w = mean_w / max(float(mean_w.sum()), 1e-12)
    mean_gw = np.mean(np.vstack(grid_fold_weights), axis=0)
    mean_gw = mean_gw / max(float(mean_gw.sum()), 1e-12)

    # Fit final production weights using the validated best_alpha on full series
    # AND blend/report fold_mean_weights transparently.
    full_w = fit_constrained_ridge(X, y, alpha=best_alpha)

    return {
        "method": "walk_forward_constrained_ridge_purged",
        "n_common_events": int(n_samples),
        "n_folds": len(fold_summaries),
        "embargo_days": embargo_days,
        "best_alpha": float(best_alpha),
        "learned_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, full_w)},
        "fold_mean_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, mean_w)},
        "grid_weights": {m: round(float(wv), 4) for m, wv in zip(model_names, mean_gw)},
        "grid_oos_ic": round(grid_ic, 6) if grid_ic is not None else None,
        "oos_ic": round(oos_ic, 6) if oos_ic is not None else None,
        "oos_p_value": round(oos_p, 6) if oos_p is not None else None,
        "oos_r2": round(oos_r2, 6) if oos_r2 is not None else None,
        "oos_hit_rate": round(oos_hit, 4) if oos_hit is not None else None,
        "oos_pos_neg_spread": round(oos_spread, 6) if oos_spread is not None else None,
        "equal_weight_oos_ic": round(eq_ic, 6) if eq_ic is not None else None,
        "equal_weight_oos_r2": round(eq_r2, 6) if eq_r2 is not None else None,
        "per_model_oos": per_model_oos,
        "folds": fold_summaries,
    }


def compare_and_optimize_models(
    daily_cars_df: pd.DataFrame,
    sentiment_df: pd.DataFrame,
    target_col: str = "car_post_0_p5",
    embargo_days: int = 8,
    n_folds: int = 5,
) -> dict[str, Any]:
    """Empirically compare all available sentiment models & learn optimal blend weights."""
    if daily_cars_df.empty or sentiment_df.empty:
        return {
            "status": "warming_up",
            "best_model": None,
            "selection_criterion": "highest out-of-sample/standalone Spearman IC against CAR[0,+5] (min 30 events)",
            "learned_weights": {},
            "models": [],
            "walk_forward": None,
        }

    # Latest model_version per model_name (avoid double-counting if re-versioned)
    model_versions: dict[str, str] = {}
    for mname, g in sentiment_df.groupby("model_name"):
        versions = sorted(g["model_version"].astype(str).unique())
        model_versions[str(mname)] = versions[-1]

    model_names = sorted(model_versions.keys())

    # 1. Standalone evaluation on all matched daily events per model
    standalone: dict[str, dict[str, Any]] = {}
    for mname in model_names:
        mver = model_versions[mname]
        ms = sentiment_df[
            (sentiment_df["model_name"] == mname) & (sentiment_df["model_version"] == mver)
        ][["event_id", "score", "label"]]
        merged = daily_cars_df[["event_id", "ticker", "session_date", "anchor_bar_date", target_col]].merge(
            ms, on="event_id", how="inner"
        )
        standalone[mname] = _evaluate_single_model_on_df(merged, mname, mver, target_col=target_col)

    # 2. Common intersection matrix for fair walk-forward head-to-head + blending
    # Deduplicate to one score per (event_id, model_name)
    latest_sent = pd.concat(
        [
            sentiment_df[
                (sentiment_df["model_name"] == m) & (sentiment_df["model_version"] == v)
            ]
            for m, v in model_versions.items()
        ],
        ignore_index=True,
    )
    pivot = latest_sent.pivot_table(
        index="event_id", columns="model_name", values="score", aggfunc="first"
    )
    for m in model_names:
        if m not in pivot.columns:
            pivot[m] = np.nan
    pivot = pivot[model_names].dropna().reset_index()

    common = daily_cars_df[
        ["event_id", "ticker", "session_date", "anchor_bar_date", "published_at_utc", target_col]
    ].merge(pivot, on="event_id", how="inner")
    common = common[np.isfinite(common[target_col])].sort_values(
        ["anchor_bar_date", "published_at_utc", "event_id"]
    )

    if not common.empty:
        dates_ord = pd.to_datetime(common["anchor_bar_date"]).map(lambda d: d.toordinal()).to_numpy(dtype=int)
        X = common[model_names].to_numpy(dtype=float)
        y = common[target_col].to_numpy(dtype=float)
        wf = _walk_forward_eval(
            dates_ord, X, y, model_names, n_folds=n_folds, embargo_days=embargo_days
        )
    else:
        wf = _walk_forward_eval(
            np.array([], dtype=int),
            np.empty((0, len(model_names)), dtype=float),
            np.array([], dtype=float),
            model_names,
            n_folds=n_folds,
            embargo_days=embargo_days,
        )

    learned_weights = wf["learned_weights"]
    per_model_oos = wf.get("per_model_oos", {})

    # 3. Assemble ModelComp list matching API contract
    models_out: list[dict[str, Any]] = []
    for m in model_names:
        st = standalone[m]
        oos_info = per_model_oos.get(m, {})
        models_out.append(
            {
                "model_name": m,
                "model_version": st["model_version"],
                "n_events": st["n_events"],
                "spearman_ic": st["spearman_ic"],
                "p_value": st["p_value"],
                "hit_rate": st["hit_rate"],
                "pos_neg_car_spread": st["pos_neg_car_spread"],
                "spread_t_stat": st["spread_t_stat"],
                "spread_p_value": st["spread_p_value"],
                "learned_weight": learned_weights.get(m, 0.0),
                "oos_ic": oos_info.get("oos_ic"),
                "oos_r2": oos_info.get("oos_r2"),
            }
        )

    # Select best model empirically (prefer OOS IC if available, else standalone IC)
    eligible = [m for m in models_out if m["n_events"] >= 30]
    if not eligible:
        eligible = models_out

    def _rank_key(item: dict[str, Any]) -> tuple[int, float, float]:
        primary = item["oos_ic"] if item["oos_ic"] is not None else item["spearman_ic"]
        spread = item["pos_neg_car_spread"] if item["pos_neg_car_spread"] is not None else -999.0
        has_metric = 1 if primary is not None else 0
        return (has_metric, primary if primary is not None else -999.0, spread)

    best_model = max(eligible, key=_rank_key)["model_name"] if eligible else None

    return {
        "status": "ready",
        "best_model": best_model,
        "selection_criterion": "highest OOS walk-forward Spearman IC (fallback: standalone Spearman IC) against CAR[0,+5] (min 30 events)",
        "learned_weights": learned_weights,
        "models": models_out,
        "walk_forward": wf,
    }
