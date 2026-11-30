"""Fixed continuation: matched loss geometry and date-weighted breadth moderation.

Published outputs contain aggregate event statistics, never security-level rows.
Events use simple next-open-to-sixth-open returns and are not trading accounts.
The frozen 2026-11-01 research code and its artifacts are not modified.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import subprocess
import time

import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parents[1]
FEATURES = ("C", "RECENT", "CW")
PERIODS = {
    "development": ("2015-04-01", "2020-12-31"),
    "validation_reused": ("2021-01-01", "2021-12-31"),
    "reused_2022_2024": ("2022-01-01", "2024-12-31"),
}
CONTROLS = ("R1", "vol20", "logcap", "lograwprice", "Amihud")
WEAK_TERMS = ("const", "zREV", "B_centered", "zREV_x_B", *CONTROLS)
STRONG_TERMS = (*WEAK_TERMS, "market_R5", "market_vol20")
FIELDS = ("close", "open", "volume", "money", "market_cap_ashare", "close_dr")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def is_original_ashare(symbol: object) -> bool:
    code = str(symbol)
    return ((code.endswith(".SZ") and code.startswith(("000", "001", "002", "003", "300", "301")))
            or (code.endswith(".SH") and code.startswith(("600", "601", "603", "605", "688", "689"))))


def loss_features(returns: np.ndarray) -> dict[str, np.ndarray]:
    """Chronological rows, oldest first. Undefined zero-loss values stay missing."""
    returns = np.asarray(returns, dtype=float)
    if returns.ndim != 2 or returns.shape[0] != 5:
        raise ValueError("Expected five chronological return rows")
    loss = np.maximum(-returns, 0)
    total = loss.sum(axis=0)
    weight = np.divide(loss, total, out=np.full_like(loss, np.nan), where=total > 0)
    concentration = weight.max(axis=0)
    recent = (weight * np.linspace(0, 1, 5)[:, None]).sum(axis=0)
    return {"C": concentration, "RECENT": recent, "CW": concentration * recent}


def quantile_groups(values: pd.Series, number: int) -> pd.Series:
    """Average percentile ranks keep tied values together, irrespective of ticker."""
    return np.ceil(values.rank(pct=True, method="average") * number).astype("Int64")


def formed_groups(frame: pd.DataFrame, feature: str, method: str,
                  minimum_cell: int = 5) -> tuple[pd.DataFrame, int]:
    """Determine usable strata using formation data only; frame must exclude y."""
    if method not in ("matched", "naive"):
        raise ValueError("Unknown sorting method")
    formed = frame[["R5", feature]].dropna().copy()
    if not formed.index.is_unique:
        raise ValueError("Formation securities must be unique")
    if method == "matched":
        formed["stratum"] = quantile_groups(formed.R5, 10)
        formed["quintile"] = formed.groupby("stratum", observed=True)[feature].transform(
            lambda values: quantile_groups(values, 5))
    else:
        formed["stratum"] = 1
        formed["quintile"] = quantile_groups(formed[feature], 5)
    counts = formed.groupby(["stratum", "quintile"], observed=True).size().unstack(fill_value=0)
    counts = counts.reindex(columns=range(1, 6), fill_value=0)
    valid_strata = counts.index[counts.ge(minimum_cell).all(axis=1)]
    formed = formed.loc[formed.stratum.isin(valid_strata)].copy()
    return formed, len(valid_strata)


def sort_events(frame: pd.DataFrame, outcomes: pd.Series, feature: str,
                method: str, minimum_cell: int = 5, return_cells: bool = False):
    """Form first, then attach labels. Spread uses the same observed strata."""
    formed, formed_strata = formed_groups(frame, feature, method, minimum_cell)
    formed["y"] = outcomes.reindex(formed.index).replace([np.inf, -np.inf], np.nan)
    grouped = formed.groupby(["stratum", "quintile"], observed=True)
    cells = grouped.agg(mean_return=("y", "mean"), formed_n=("y", "size"),
                        observed_n=("y", "count"), mean_R5=("R5", "mean"))
    observed_r5 = formed.R5.where(formed.y.notna())
    cells["mean_observed_R5"] = observed_r5.groupby([formed.stratum, formed.quintile], observed=True).mean()
    rows = []
    for quintile in range(1, 6):
        if len(cells) and quintile in cells.index.get_level_values("quintile"):
            cell = cells.xs(quintile, level="quintile")
        else:
            cell = pd.DataFrame(columns=cells.columns)
        formed_n = int(cell.formed_n.sum())
        observed_n = int(cell.observed_n.sum())
        rows.append({"feature": feature, "method": method, "quintile": quintile,
                     "mean_return": cell.mean_return.mean(),
                     "mean_R5": cell.mean_R5.mean(),
                     "mean_observed_R5": cell.mean_observed_R5.mean(),
                     "formed_n": formed_n, "observed_n": observed_n,
                     "missing_n": formed_n - observed_n,
                     "missing_fraction": 1 - observed_n / formed_n if formed_n else np.nan,
                     "formed_strata": formed_strata,
                     "observed_strata": int(cell.mean_return.notna().sum())})
    paired = pd.DataFrame()
    if len(cells):
        means = cells.mean_return.unstack("quintile").reindex(columns=range(1, 6))
        paired = means.loc[means[1].notna() & means[5].notna()]
    if len(paired):
        selected = cells.loc[cells.index.get_level_values("stratum").isin(paired.index)]
        r5 = selected.mean_R5.unstack("quintile")
        observed_r5 = selected.mean_observed_R5.unstack("quintile")
        spread = (paired[5] - paired[1]).mean()
        r5_difference = (r5[5] - r5[1]).mean()
        observed_r5_difference = (observed_r5[5] - observed_r5[1]).mean()
        tails = selected.loc[selected.index.get_level_values("quintile").isin([1, 5])]
        paired_formed_n, paired_observed_n = int(tails.formed_n.sum()), int(tails.observed_n.sum())
    else:
        spread = r5_difference = observed_r5_difference = np.nan
        paired_formed_n = paired_observed_n = 0
    spread_row = {"feature": feature, "method": method, "spread": spread,
                  "R5_difference": r5_difference,
                  "observed_R5_difference": observed_r5_difference,
                  "formed_strata": formed_strata, "paired_strata": len(paired),
                  "paired_formed_n": paired_formed_n, "paired_observed_n": paired_observed_n,
                  "paired_missing_n": paired_formed_n - paired_observed_n,
                  "all_formed_n": len(formed), "all_observed_n": int(formed.y.notna().sum())}
    if return_cells:
        return rows, spread_row, cells.reset_index().assign(feature=feature, method=method)
    return rows, spread_row


def standardized_formed(frame: pd.DataFrame) -> pd.DataFrame:
    """Formation-universe winsorization and sample-standard-deviation scaling."""
    if frame.empty or not np.isfinite(frame.to_numpy(dtype=float)).all():
        raise ValueError("Standardization requires a finite nonempty formed sample")
    clipped = frame.clip(frame.quantile(.01), frame.quantile(.99), axis=1)
    scale = clipped.std(ddof=1)
    if scale.isna().any() or scale.le(1e-12).any():
        raise ValueError("A formation control has zero or undefined scale")
    return (clipped - clipped.mean()) / scale


def breadth_design(frame: pd.DataFrame, breadth: float,
                   market_r5: float, market_vol20: float) -> pd.DataFrame:
    inputs = frame.loc[:, ["R5", *CONTROLS]].copy().rename(columns={"R5": "zREV"})
    inputs["zREV"] = -inputs.zREV
    z = standardized_formed(inputs)
    z.insert(0, "const", 1.)
    z["B_centered"] = breadth - .5
    z["zREV_x_B"] = z.zREV * (breadth - .5)
    z["market_R5"] = market_r5
    z["market_vol20"] = market_vol20
    return z.loc[:, STRONG_TERMS]


def sufficient_statistics(design: np.ndarray, outcomes: np.ndarray) -> tuple[np.ndarray, np.ndarray, int]:
    """Date equal weight WLS: each observed row has weight 1/n for its date."""
    x, y = np.asarray(design, dtype=float), np.asarray(outcomes, dtype=float)
    if x.ndim != 2 or y.ndim != 1 or len(x) != len(y) or len(y) == 0:
        raise ValueError("Need nonempty aligned design and labels")
    if not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError("Nonfinite design or outcomes")
    return x.T @ x / len(y), x.T @ y / len(y), len(y)


def newey_west_meat(scores: np.ndarray, lags: int = 2) -> np.ndarray:
    """Date score HAC with Bartlett kernel; input order is chronological dates."""
    scores = np.asarray(scores, dtype=float)
    meat = scores.T @ scores
    for lag in range(1, min(lags, len(scores) - 1) + 1):
        cross = scores[lag:].T @ scores[:-lag]
        meat += (1 - lag / (lags + 1)) * (cross + cross.T)
    return meat


def fit_date_hac(grams: np.ndarray, crossproducts: np.ndarray,
                 counts: np.ndarray, lags: int = 2) -> dict:
    """Pooled WLS coefficients and date-score HAC; t approximation has T-1 df.

    The sandwich uses the T/(T-1) finite-date correction. With <20 dates the
    coefficient and standard error remain descriptive, while t/p are missing.
    """
    grams, crossproducts = np.asarray(grams, dtype=float), np.asarray(crossproducts, dtype=float)
    counts = np.asarray(counts)
    if grams.ndim != 3 or crossproducts.shape != grams.shape[:2] or len(counts) != len(grams):
        raise ValueError("Misaligned date sufficient statistics")
    if len(grams) == 0 or (counts <= 0).any() or not np.isfinite(grams).all() or not np.isfinite(crossproducts).all():
        raise ValueError("Invalid date sufficient statistics")
    information = grams.sum(axis=0)
    rank = int(np.linalg.matrix_rank(information))
    if rank != information.shape[0]:
        raise ValueError(f"Pooled design rank deficient: rank {rank} of {information.shape[0]}")
    beta = np.linalg.solve(information, crossproducts.sum(axis=0))
    scores = crossproducts - np.einsum("tij,j->ti", grams, beta)
    inverse = np.linalg.inv(information)
    tdates = len(grams)
    covariance = inverse @ newey_west_meat(scores, lags) @ inverse
    if tdates > 1:
        covariance *= tdates / (tdates - 1)
    covariance = (covariance + covariance.T) / 2
    diagonal = np.diag(covariance)
    if (diagonal < -1e-12).any():
        raise ValueError("Negative HAC variance")
    se = np.sqrt(np.maximum(diagonal, 0))
    statistic = np.divide(beta, se, out=np.full_like(beta, np.nan), where=se > 0)
    pvalue = 2 * stats.t.sf(np.abs(statistic), df=tdates - 1) if tdates >= 20 else np.full_like(beta, np.nan)
    if tdates < 20:
        statistic[:] = np.nan
    return {"beta": beta, "se": se, "t": statistic, "p": pvalue,
            "covariance": covariance, "scores": scores, "rank": rank,
            "condition_number": float(np.linalg.cond(information)),
            "n_dates": tdates, "n_obs": int(counts.sum()), "df": tdates - 1}


def hac_mean(series: pd.Series, lags: int = 2) -> dict:
    values = pd.Series(series).replace([np.inf, -np.inf], np.nan).dropna().to_numpy(dtype=float)
    if len(values) == 0:
        return {"mean": np.nan, "se": np.nan, "t": np.nan, "p": np.nan, "n_dates": 0}
    fit = fit_date_hac(np.ones((len(values), 1, 1)), values[:, None], np.ones(len(values), dtype=int), lags)
    return {"mean": float(fit["beta"][0]), "se": float(fit["se"][0]),
            "t": float(fit["t"][0]), "p": float(fit["p"][0]), "n_dates": len(values)}


def holm_fixed_family(pvalues: pd.Series) -> pd.Series:
    """Keep the prespecified family size even if a member has missing inference."""
    values = pvalues.to_numpy(dtype=float)
    filled = np.where(np.isfinite(values), values, 1.)
    order = np.argsort(filled, kind="stable")
    adjusted = np.minimum(1., np.maximum.accumulate(filled[order] * np.arange(len(filled), 0, -1)))
    result = np.empty_like(values)
    result[order] = adjusted
    result[~np.isfinite(values)] = np.nan
    return pd.Series(result, index=pvalues.index)


def period_for_label(date: pd.Timestamp, label_end: pd.Timestamp) -> str | None:
    for period, (start, end) in PERIODS.items():
        if pd.Timestamp(start) <= date <= label_end <= pd.Timestamp(end):
            return period
    return None


def summarize_sorts(events: pd.DataFrame, spreads: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    group_rows = []
    for key, group in events.groupby(["period", "method", "feature", "quintile"], observed=True, sort=True):
        formed_n, observed_n = int(group.formed_n.sum()), int(group.observed_n.sum())
        group_rows.append({**dict(zip(("period", "method", "feature", "quintile"), key)),
                           **hac_mean(group.mean_return), "grid_dates": len(group),
                           "mean_R5": group.mean_R5.mean(),
                           "mean_observed_R5": group.mean_observed_R5.mean(),
                           "formed_n": formed_n, "observed_n": observed_n,
                           "missing_n": formed_n - observed_n,
                           "missing_fraction": 1 - observed_n / formed_n if formed_n else np.nan,
                           "mean_formed_strata": group.formed_strata.mean(),
                           "mean_observed_strata": group.observed_strata.mean()})
    spread_rows = []
    for key, group in spreads.groupby(["period", "method", "feature"], observed=True, sort=True):
        spread_rows.append({**dict(zip(("period", "method", "feature"), key)),
                            **hac_mean(group.spread), "grid_dates": len(group),
                            "mean_R5_difference": group.R5_difference.mean(),
                            "mean_observed_R5_difference": group.observed_R5_difference.mean(),
                            "mean_formed_strata": group.formed_strata.mean(),
                            "mean_paired_strata": group.paired_strata.mean(),
                            "paired_formed_n": int(group.paired_formed_n.sum()),
                            "paired_observed_n": int(group.paired_observed_n.sum()),
                            "paired_missing_n": int(group.paired_missing_n.sum()),
                            "all_formed_n": int(group.all_formed_n.sum()),
                            "all_observed_n": int(group.all_observed_n.sum())})
    summary = pd.DataFrame(spread_rows)
    summary["p_holm_three_features"] = np.nan
    for _, indices in summary.groupby(["period", "method"]).groups.items():
        if len(indices) != 3:
            raise ValueError("Incomplete three-feature sort family")
        summary.loc[indices, "p_holm_three_features"] = holm_fixed_family(summary.loc[indices, "p"])
    return pd.DataFrame(group_rows), summary


def save(frame: pd.DataFrame, output: Path, filename: str) -> None:
    frame.to_csv(output / filename, index=False, float_format="%.12g")


def run(data_dir: Path, output: Path, local_dir: Path) -> dict:
    started = time.time()
    output.mkdir(parents=True, exist_ok=True)
    local_dir.mkdir(parents=True, exist_ok=True)
    paths = {field: data_dir / f"{field}.feather" for field in FIELDS}
    missing = [str(path) for path in paths.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError("Missing actual Feather data: " + ", ".join(missing))
    panels = {}
    for field, path in paths.items():
        frame = pd.read_feather(path)
        frame.index = pd.to_datetime(frame.index)
        frame = frame.sort_index()
        if frame.index.has_duplicates or frame.columns.has_duplicates:
            raise ValueError(f"Duplicate field axes: {field}")
        symbols = [symbol for symbol in frame.columns if is_original_ashare(symbol)]
        panels[field] = frame.loc[:, symbols].astype("float32")
        if field != "close" and (not panels[field].index.equals(panels["close"].index)
                                 or not panels[field].columns.equals(panels["close"].columns)):
            raise ValueError(f"Misaligned actual field: {field}")
    close = panels["close"].where(panels["close"] > 0)
    opening = panels["open"].where(panels["open"] > 0)
    ret = np.log(close / close.shift(1))
    active = close.notna() & panels["volume"].gt(0) & ret.notna()
    warm = close.notna().cumsum().ge(60)
    vol = ret.rolling(20, min_periods=20).std()
    amihud = (ret.abs() / panels["money"].where(panels["money"] > 0)).rolling(20, min_periods=20).mean()
    breadth_n = active.sum(axis=1)
    breadth_daily = ((ret < 0) & active).sum(axis=1) / breadth_n.replace(0, np.nan)
    breadth = breadth_daily.rolling(5, min_periods=5).mean()
    market_daily = ret.where(active).mean(axis=1)
    market_r5 = market_daily.rolling(5, min_periods=5).sum()
    market_vol = market_daily.rolling(20, min_periods=20).std()
    dates = close.index
    first = int(dates.searchsorted("2015-04-01"))
    forming = list(range(first, len(dates), 5))
    forming = [t for t in forming if dates[t] <= pd.Timestamp("2024-12-31")]
    if len(forming) == 0:
        raise ValueError("No formation dates in the fixed research interval")
    group_rows, spread_rows, audits, state_rows, cell_frames = [], [], [], [], []
    sufficient = {period: {"dates": [], "grams": [], "crossproducts": [], "counts": []} for period in PERIODS}
    for step, t in enumerate(forming):
        end_idx = t + 6
        label_end = dates[end_idx] if end_idx < len(dates) else pd.NaT
        period = None if pd.isna(label_end) else period_for_label(dates[t], label_end)
        r = ret.iloc[t - 4:t + 1].to_numpy(dtype=float)
        valid_past = active.iloc[t - 4:t + 1].all(axis=0) & warm.iloc[t]
        controls = pd.DataFrame({"R5": r.sum(axis=0), "R1": r[-1],
                                 "vol20": vol.iloc[t],
                                 "logcap": np.log(panels["market_cap_ashare"].iloc[t].where(lambda s: s > 0)),
                                 "lograwprice": np.log(panels["close_dr"].iloc[t].where(lambda s: s > 0)),
                                 "Amihud": amihud.iloc[t], **loss_features(r)}, index=close.columns)
        frame = controls.loc[valid_past].replace([np.inf, -np.inf], np.nan).dropna(subset=["R5", *CONTROLS])
        if pd.isna(label_end):
            y = pd.Series(np.nan, index=frame.index)
        else:
            y = (opening.iloc[end_idx] / opening.iloc[t + 1] - 1).reindex(frame.index)
            y = y.replace([np.inf, -np.inf], np.nan)
        observed = y.notna()
        losers = frame.loc[frame.R5 < 0]
        audit = {"date": dates[t], "label_end": label_end, "period": period,
                 "status": "included" if period else "excluded_label_boundary",
                 "past_eligible_n": int(valid_past.sum()), "formed_n": len(frame),
                 "observed_n": int(observed.sum()), "missing_n": int((~observed).sum()),
                 "missing_fraction": (~observed).mean() if len(frame) else np.nan,
                 "loser_formed_n": len(losers), "loser_observed_n": int(y.reindex(losers.index).notna().sum()),
                 "breadth": breadth.iloc[t], "breadth_denominator": int(breadth_n.iloc[t]),
                 "market_R5": market_r5.iloc[t], "market_vol20": market_vol.iloc[t],
                 "regression_status": "excluded_label_boundary" if not period else "pending"}
        if not period:
            audits.append(audit)
            continue
        if len(frame) < 100:
            audit["status"] = "excluded_small_formed_pool"
            audit["regression_status"] = "excluded_small_formed_pool"
            audits.append(audit)
            continue
        context = {"date": dates[t], "label_end": label_end, "period": period}
        for feature in FEATURES:
            for method in ("matched", "naive"):
                grouped, spread, cells = sort_events(losers, y, feature, method, return_cells=True)
                group_rows.extend({**context, **row} for row in grouped)
                spread_rows.append({**context, **spread})
                cell_frames.append(cells.assign(**context))
        if frame.empty:
            audit["regression_status"] = "empty_formed_pool"
        elif not np.isfinite([breadth.iloc[t], market_r5.iloc[t], market_vol.iloc[t]]).all():
            audit["regression_status"] = "missing_market_control"
        else:
            try:
                design = breadth_design(frame, breadth.iloc[t], market_r5.iloc[t], market_vol.iloc[t])
            except ValueError as error:
                audit["regression_status"] = "undefined_formed_scale: " + str(error)
            else:
                if not observed.any():
                    audit["regression_status"] = "no_observed_labels"
                else:
                    gram, cross, nobs = sufficient_statistics(design.loc[observed].to_numpy(), y.loc[observed].to_numpy())
                    sufficient[period]["dates"].append(dates[t])
                    sufficient[period]["grams"].append(gram)
                    sufficient[period]["crossproducts"].append(cross)
                    sufficient[period]["counts"].append(nobs)
                    audit["regression_status"] = "included"
        # Fixed breadth states with ordinary reversal quintiles, formed before labels.
        rev = quantile_groups(-frame.R5, 5)
        low = y.loc[rev.eq(1).fillna(False)]
        high = y.loc[rev.eq(5).fillna(False)]
        bvalue = breadth.iloc[t]
        state = "low_lt_0.4" if bvalue < .4 else ("high_gt_0.6" if bvalue > .6 else "middle_0.4_to_0.6")
        state_rows.append({**context, "state": state, "breadth": bvalue,
                           "spread": high.mean() - low.mean(),
                           "Q1_formed_n": len(low), "Q1_observed_n": int(low.notna().sum()),
                           "Q5_formed_n": len(high), "Q5_observed_n": int(high.notna().sum())})
        audits.append(audit)
        if step % 50 == 0:
            print(f"{dates[t].date()}: {len(frame)} formed, {len(losers)} losers; {time.time() - started:.1f}s", flush=True)
    groups, spreads = pd.DataFrame(group_rows), pd.DataFrame(spread_rows)
    if groups.empty:
        raise ValueError("No boundary-valid formation events")
    group_summary, spread_summary = summarize_sorts(groups, spreads)
    coefficient_rows, covariance_rows = [], []
    local_payload = {}
    for period, data in sufficient.items():
        if not data["dates"]:
            raise ValueError(f"No usable regression dates for {period}")
        grams, cross, counts = np.asarray(data["grams"]), np.asarray(data["crossproducts"]), np.asarray(data["counts"])
        local_payload.update({f"{period}_dates": np.array(data["dates"], dtype="datetime64[ns]"),
                              f"{period}_grams": grams, f"{period}_crossproducts": cross,
                              f"{period}_counts": counts})
        for model, terms in (("weak", WEAK_TERMS), ("market_controls", STRONG_TERMS)):
            width = len(terms)
            fit = fit_date_hac(grams[:, :width, :width], cross[:, :width], counts)
            covariance_rows.extend({"period": period, "model": model, "term_i": term_i,
                                    "term_j": term_j, "cov": float(fit["covariance"][i, j])}
                                   for i, term_i in enumerate(terms) for j, term_j in enumerate(terms))
            for j, term in enumerate(terms):
                coefficient_rows.append({"period": period, "model": model, "term": term,
                                         **{name: float(fit[name][j]) for name in ("beta", "se", "t", "p")},
                                         **{name: fit[name] for name in ("n_dates", "n_obs", "df", "rank", "condition_number")},
                                         "hac_lags": 2, "finite_date_correction": fit["n_dates"] / (fit["n_dates"] - 1),
                                         "first_date": data["dates"][0], "last_date": data["dates"][-1]})
    coefficients = pd.DataFrame(coefficient_rows)
    coefficients["p_holm_interaction2"] = np.nan
    for period in PERIODS:
        indices = coefficients.index[coefficients.period.eq(period) & coefficients.term.eq("zREV_x_B")]
        if len(indices) != 2:
            raise ValueError("Incomplete two-model interaction family")
        coefficients.loc[indices, "p_holm_interaction2"] = holm_fixed_family(coefficients.loc[indices, "p"])
    states = pd.DataFrame(state_rows)
    summaries = []
    for period in PERIODS:
        for state in ("low_lt_0.4", "middle_0.4_to_0.6", "high_gt_0.6"):
            part = states.loc[states.period.eq(period) & states.state.eq(state)]
            summaries.append({"period": period, "state": state, **hac_mean(part.spread),
                              "grid_dates": len(part), "mean_breadth": part.breadth.mean(),
                              **{column: int(part[column].sum()) for column in
                                 ("Q1_formed_n", "Q1_observed_n", "Q5_formed_n", "Q5_observed_n")}})
    outputs = {"sort_events.csv": groups, "sort_spread_events.csv": spreads,
               "sort_cells.csv": pd.concat(cell_frames, ignore_index=True),
               "sort_summary.csv": group_summary, "sort_spread_summary.csv": spread_summary,
               "breadth_coefficients.csv": coefficients, "breadth_date_audit.csv": pd.DataFrame(audits),
               "breadth_covariance.csv": pd.DataFrame(covariance_rows),
               "breadth_state_events.csv": states, "breadth_state_summary.csv": pd.DataFrame(summaries)}
    for filename, frame in outputs.items():
        save(frame, output, filename)
    sufficient_path = local_dir / "breadth_sufficient_statistics.npz"
    np.savez_compressed(sufficient_path, **local_payload)
    manifest = {"status": "complete", "created_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
                "seconds": time.time() - started, "n_symbols": len(close.columns),
                "grid_dates": len(forming), "boundary_valid_dates": int(pd.DataFrame(audits).period.notna().sum()),
                "analysis_dates": int(pd.DataFrame(audits).status.eq("included").sum()),
                "regression_dates": int(pd.DataFrame(audits).regression_status.eq("included").sum()),
                "periods": PERIODS, "source_sha256": {field: sha256(path) for field, path in paths.items()},
                "code_sha256": {f"continuation/{name}": sha256(Path(__file__).with_name(name))
                                for name in ("mechanisms.py", "tests_mechanisms.py")},
                "output_sha256": {filename: sha256(output / filename) for filename in outputs},
                "labels": "simple t+1 open to t+6 open returns; not executable, no costs, not annualized",
                "sample_status": "All dates reused; no new holdout. 2025 excluded.",
                "inference": "date equal weight WLS; date-score Bartlett HAC2; T/(T-1); approximate t(T-1); p missing below 20 dates",
                "multiplicity": "Holm3 per period and sort method; Holm2 for weak/market-control interaction per period",
                "market_controls": "equal-weight log returns over the positive-price positive-volume finite-return breadth universe",
                "standardization": "formed all-stock universe; 1%/99% winsorization and sample sd; before label availability"}
    manifest["minimum_formed_stocks"] = 100
    manifest["minimum_formed_stocks_per_sort_cell"] = 5
    manifest["protocol_sha256"] = sha256(ROOT / "CONTINUATION_PROTOCOL.md")
    manifest["archive_sha256"] = sha256(ROOT / "data/AStockData.tar.gz")
    manifest["sufficient_statistics"] = {"path": str(sufficient_path.relative_to(ROOT)),
                                         "sha256": sha256(sufficient_path),
                                         "terms": STRONG_TERMS,
                                         "definition": "per date: grams=X'X/n_observed, crossproducts=X'y/n_observed"}
    manifest["python"] = platform.python_version()
    manifest["dependencies"] = {name: importlib.metadata.version(name) for name in
                                ("numpy", "pandas", "scipy", "statsmodels", "pyarrow")}
    manifest["git_commit"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    manifest["git_status"] = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"],
                                                       cwd=ROOT, text=True).splitlines()
    (output / "mechanisms_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(f"Mechanisms complete: {len(groups)} aggregate quintile rows; {len(coefficients)} pooled coefficients", flush=True)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data/extracted/fire_data")
    parser.add_argument("--output", type=Path, default=ROOT / "results/continuation")
    parser.add_argument("--local", type=Path, default=ROOT / "data/processed/continuation")
    args = parser.parse_args()
    run(args.data, args.output, args.local)


if __name__ == "__main__":
    main()
