"""Fixed exploratory window/holding grid using the unchanged cash simulator.

Run from study with ``../.venv/bin/python -m continuation.grid``.  No account
is restarted at a reporting-period boundary.  Individual positions and local
account records stay under the ignored data/processed/continuation directory.
"""

from __future__ import annotations

import argparse
import gc
import importlib.metadata
import json
from pathlib import Path
import platform
import subprocess
import time

import numpy as np
import pandas as pd
from statsmodels.stats.multitest import multipletests

from src.backtest import equal_weight, simulate, spread_return
from src.data import FIELDS, sha256
from src.factors import compute, quantiles
from src.risk import monthly
from src.statistics import model_alpha, performance


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results/continuation"
LOCAL = ROOT / "data/processed/continuation"
START, END = "2015-04-01", "2024-12-31"
WINDOWS, HOLDINGS, COSTS = (5, 10, 20), (5, 10, 20), (0, 10, 30)
PERIODS = {
    "full": (START, END),
    "development": (START, "2020-12-31"),
    "validation_reused": ("2021-01-01", "2021-12-31"),
    "reused_2022_2024": ("2022-01-01", END),
}
ARCHIVE_SHA256 = "38c40f84bb0a7f269b5775d8a80b712cf81138593f5bfb1bae0e91aff3e2228b"
ARCHIVE_BYTES = 1396296954
CONFIGURATIONS = [
    {"factor": factor, "window": window, "rebalance": holding}
    for window in WINDOWS for holding in HOLDINGS for factor in ("PATH", "REV")
] + [{"factor": "PATH_TIME", "window": 5, "rebalance": holding} for holding in HOLDINGS]


def portfolio_name(factor, window, rebalance, group, cost_bps):
    prefix = f"{factor}_W{window}_H{rebalance}"
    return f"{prefix}_c{cost_bps}" if group == "EW" else f"{prefix}_{group}_c{cost_bps}"


def metadata(factor, window, rebalance, group, cost_bps):
    return {"portfolio": portfolio_name(factor, window, rebalance, group, cost_bps),
            "factor": factor, "window": window, "rebalance": rebalance,
            "group": group, "cost_bps": cost_bps}


def formation_rows(index, rebalance, start=START):
    """One fixed phase; the last row cannot execute inside the sample."""
    return list(range(int(index.searchsorted(start)), len(index) - 1, rebalance))


def time_components(returns, window):
    """Concentration and time centroid, retaining missing windows as missing.

    Values at the oldest day receive weight 0 and at the newest day weight 1.
    This is deliberately a small fixed-window arithmetic calculation, with no
    future information, fitting or sign selection.  The public helper retains
    float64 precision; the simulation casts scores to the legacy float32 type.
    """
    if window < 2:
        raise ValueError("Time centroid requires at least two observations")
    r = returns.astype("float64")
    total = r.rolling(window, min_periods=window).sum()
    result = {}
    for name, positive in (("loss", (-r).clip(lower=0)), ("gain", r.clip(lower=0))):
        denom = positive.rolling(window, min_periods=window).sum().replace(0, np.nan)
        numerator = positive * 0.0
        for age in range(window):
            numerator = numerator + positive.shift(age) * ((window - 1 - age) / (window - 1))
        result[f"C_{name}"] = positive.rolling(window, min_periods=window).max() / denom
        result[f"RECENT_{name}"] = numerator / denom
    falling = result["C_loss"] * result["RECENT_loss"]
    rising = result["C_gain"] * result["RECENT_gain"]
    result["PATH_TIME"] = falling.where(total < 0, -rising).where(total != 0, 0).where(total.notna())
    return result


def load_inputs(folder):
    """Check all original field hashes and load only the four account inputs."""
    expected = pd.read_csv(ROOT / "results/data_fields.csv").set_index("field")
    digests, panel = {}, {}
    for field in FIELDS:
        path = folder / f"{field}.feather"
        digest = sha256(path)
        if digest != expected.loc[field, "sha256"]:
            raise ValueError(f"Original field digest mismatch: {field}")
        digests[field] = digest
        if field not in ("open", "close", "volume", "circulating_market_cap_ashare"):
            continue
        frame = pd.read_feather(path)
        frame.index = pd.to_datetime(frame.index)
        frame = frame.sort_index()
        if frame.index.has_duplicates or frame.columns.has_duplicates:
            raise ValueError(f"Duplicate dates/symbols in {field}")
        symbols = [x for x in frame.columns if
                   (str(x).endswith(".SZ") and str(x).startswith(("000", "001", "002", "003", "300", "301")))
                   or (str(x).endswith(".SH") and str(x).startswith(("600", "601", "603", "605", "688", "689")))]
        if len(symbols) != 5362 or len(frame) != 2509:
            raise ValueError(f"Unexpected source dimensions: {field}, {frame.shape}, {len(symbols)}")
        panel[field] = frame.loc[:END, symbols].astype("float32")
    base = panel["close"]
    for field, frame in panel.items():
        if not frame.index.equals(base.index) or not frame.columns.equals(base.columns):
            raise ValueError(f"Misaligned account input {field}")
    return panel, digests


def account_diagnostics(account):
    rows = []
    for period, (start, end) in PERIODS.items():
        a = account.loc[start:end]
        if a.empty:
            continue
        rows.append({"period": period, "n_days": len(a),
                     "gross_actual_annual_mean": (a["return"] + a.fees).mean() * 252,
                     "fee_annual": a.fees.mean() * 252,
                     "turnover_annual": a.turnover.mean() * 252,
                     "cash_weight": a.cash_weight.mean(),
                     "mean_holdings": a.holdings.mean(),
                     "mean_stale_weight": a.stale_weight.mean(),
                     "max_stale_weight": a.stale_weight.max(),
                     "blocked_buy_total": int(a.blocked_buy.sum()),
                     "blocked_sell_total": int(a.blocked_sell.sum()),
                     "minimum_cash_weight": a.cash_weight.min(),
                     "account_type": "cash_long_only",
                     "cash_stale_denominator": "one_account_nav"})
    return rows


def spread_diagnostics(long_account, short_account):
    """The LS has two normalized legs, not a financed cash balance or NAV."""
    rows = []
    for period, (start, end) in PERIODS.items():
        long = long_account.loc[start:end]
        short = short_account.loc[start:end]
        gross = long["return"] + long.fees - short["return"] - short.fees
        rows.append({"period": period, "n_days": len(long),
                     "gross_actual_annual_mean": gross.mean() * 252,
                     "fee_annual": (long.fees + short.fees).mean() * 252,
                     "turnover_annual": (long.turnover + short.turnover).mean() * 252,
                     "cash_weight": ((long.cash_weight + short.cash_weight) / 2).mean(),
                     "mean_holdings": (long.holdings + short.holdings).mean(),
                     "mean_stale_weight": ((long.stale_weight + short.stale_weight) / 2).mean(),
                     "max_stale_weight": max(long.stale_weight.max(), short.stale_weight.max()),
                     "blocked_buy_total": int(long.blocked_buy.sum() + short.blocked_buy.sum()),
                     "blocked_sell_total": int(long.blocked_sell.sum() + short.blocked_sell.sum()),
                     "minimum_cash_weight": min(long.cash_weight.min(), short.cash_weight.min()),
                     "account_type": "synthetic_two_leg_spread",
                     "cash_stale_denominator": "cash_and_mean_stale_are_leg_average_max_is_worst_leg"})
    return rows


def apply_primary_holm(alpha):
    alpha = alpha.copy()
    alpha["primary_family"] = ((alpha["group"] == "LS") & (alpha.cost_bps == 10)
                               & (alpha.model == "Carhart4"))
    alpha["p_holm_21"] = np.nan
    for period in PERIODS:
        mask = alpha.primary_family & alpha.period.eq(period)
        if mask.sum() != 21 or not np.isfinite(alpha.loc[mask, "p"]).all():
            raise ValueError(f"Incomplete prespecified Holm(21) family in {period}")
        alpha.loc[mask, "p_holm_21"] = multipletests(alpha.loc[mask, "p"], method="holm")[1]
    return alpha


def evaluate_returns(daily, portfolio_metadata, risk):
    # Exactly the legacy monthly product and model implementation.  Missing
    # local risk factors remove the same early months across the three models.
    risk_monthly, returns_monthly = monthly(risk), monthly(daily)
    rf = risk.RF.reindex(daily.index)
    if rf.isna().any():
        raise ValueError("Missing preexisting daily RF")
    stats, alphas = [], []
    for period, (start, end) in PERIODS.items():
        for name, meta in portfolio_metadata.items():
            r = daily[name].loc[start:end]
            ls = meta["group"] == "LS"
            values = performance(r, None if ls else rf)
            benchmark = portfolio_name("EW", meta["window"], meta["rebalance"], "EW", meta["cost_bps"])
            values["annual_excess_RF"] = np.nan if ls else values["annual_excess"]
            values["annual_vs_EW"] = np.nan if ls else (r - daily[benchmark].reindex(r.index)).mean() * 252
            stats.append({**meta, "period": period, **values})
            y = returns_monthly[name].loc[pd.Period(start, "M"):pd.Period(end, "M")]
            for result in model_alpha(y, risk_monthly, long_short=ls):
                alphas.append({**meta, "period": period, "source": "frozen_local_FF_style_proxy", **result})
    return pd.DataFrame(stats), apply_primary_holm(pd.DataFrame(alphas))


def decompose_cost_changes(stats, diagnostics):
    """Compare H10/H20 against H5 at W5, without selecting a winning cell."""
    merged = stats.merge(diagnostics[["portfolio", "period", "gross_actual_annual_mean", "fee_annual"]],
                         on=["portfolio", "period"], validate="one_to_one")
    indexed = merged.set_index(["period", "factor", "window", "rebalance", "group", "cost_bps"])
    rows = []
    for period in PERIODS:
        for factor in ("PATH", "REV", "PATH_TIME", "EW"):
            groups = ("EW",) if factor == "EW" else ("Q1", "Q2", "Q3", "Q4", "Q5", "LS")
            for group in groups:
                base = indexed.loc[(period, factor, 5, 5, group, 10)]
                base_zero = indexed.loc[(period, factor, 5, 5, group, 0)]
                for holding in (10, 20):
                    other = indexed.loc[(period, factor, 5, holding, group, 10)]
                    other_zero = indexed.loc[(period, factor, 5, holding, group, 0)]
                    net = other.annual_mean - base.annual_mean
                    gross = other.gross_actual_annual_mean - base.gross_actual_annual_mean
                    saving = base.fee_annual - other.fee_annual
                    residual = net - gross - saving
                    if abs(residual) > 1e-12:
                        raise ValueError("Cost decomposition does not reconcile")
                    zero = other_zero.annual_mean - base_zero.annual_mean
                    rows.append({"period": period, "factor": factor, "window": 5, "group": group,
                                 "cost_bps": 10, "base_rebalance": 5, "rebalance": holding,
                                 "base_portfolio": base.portfolio, "portfolio": other.portfolio,
                                 "net_change_annual": net, "gross_actual_change_annual": gross,
                                 "fee_saving_annual": saving, "residual": residual,
                                 "zero_cost_net_change_annual": zero,
                                 "gross_path_difference_annual": gross - zero})
    return pd.DataFrame(rows)


def reconcile_legacy(daily):
    old = pd.read_csv(ROOT / "results/daily_portfolio_returns.csv", index_col=0, parse_dates=True)
    if not old.index.equals(daily.index):
        raise ValueError("Legacy and continuation dates differ")
    checks = []
    for factor in ("PATH", "REV", "EW"):
        groups = ("EW",) if factor == "EW" else ("Q1", "Q2", "Q3", "Q4", "Q5", "LS")
        for cost in COSTS:
            for group in groups:
                old_key = f"EW_c{cost}" if factor == "EW" else f"{factor}_{group}_c{cost}"
                if old_key not in old:
                    continue
                new_key = portfolio_name(factor, 5, 5, group, cost)
                errors = (daily[new_key] - old[old_key]).abs()
                maximum = float(errors.max())
                checks.append({"legacy_portfolio": old_key, "portfolio": new_key,
                               "n_days": len(errors), "maximum_absolute_error": maximum,
                               "tolerance": 1e-9, "passed": maximum <= 1e-9})
    if len(checks) != 27 or not all(item["passed"] for item in checks):
        raise ValueError(f"Legacy reconciliation failed: {checks}")
    return checks


def git_state():
    def read(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()
    return {"commit": read("rev-parse", "HEAD"),
            "tracked_changes_vs_HEAD": read("diff", "HEAD", "--name-only").splitlines(),
            "untracked": read("ls-files", "--others", "--exclude-standard").splitlines(),
            "status": read("status", "--porcelain=v1").splitlines()}


def source_hashes():
    names = ["continuation/grid.py", "continuation/tests_grid.py", "src/backtest.py", "src/factors.py",
             "src/data.py", "src/risk.py", "src/statistics.py", "config/study.json"]
    return {name: sha256(ROOT / name) for name in names}


def write_manifest(manifest):
    (OUT / "grid_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def run_grid(data_folder, archive):
    started = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    LOCAL.mkdir(parents=True, exist_ok=True)
    manifest = {"status": "running", "sample_status": "prespecified_finite_exploration_of_previously_viewed_periods",
                "protocol_sha256": sha256(ROOT / "CONTINUATION_PROTOCOL.md"),
                "source_sha256": source_hashes(), "git": git_state(),
                "configurations": CONFIGURATIONS, "costs_bps": list(COSTS), "periods": PERIODS,
                "start": START, "end": END, "python": platform.python_version(),
                "dependencies": {package: importlib.metadata.version(package)
                                 for package in ("numpy", "pandas", "scipy", "statsmodels", "pyarrow")},
                "account_backend": "unmodified_src.backtest.simulate",
                "primary_family": "21 c10 LS Carhart4 tests per reporting period; two-sided Holm",
                "RF_annual_assumed": 0.015, "execution_limit_proxy": .095,
                "warmup_observations": 60, "minimum_stocks": 100,
                "account_count_expected": 342, "return_series_count_expected": 405,
                "period_boundaries_reset_accounts": False,
                "risk_factors_sha256": sha256(ROOT / "results/risk_factors_local_daily.csv"),
                "legacy_daily_returns_sha256": sha256(ROOT / "results/daily_portfolio_returns.csv"),
                "legacy_data_fields_sha256": sha256(ROOT / "results/data_fields.csv"),
                "market_reference_sha256": sha256(ROOT / "results/market_reference_returns.csv")}
    write_manifest(manifest)
    try:
        if archive.stat().st_size != ARCHIVE_BYTES or sha256(archive) != ARCHIVE_SHA256:
            raise ValueError("Archive is not the verified original F.I.R.E. download")
        manifest["archive_sha256"] = ARCHIVE_SHA256
        manifest["archive_bytes"] = ARCHIVE_BYTES
        panel, digests = load_inputs(data_folder)
        manifest["input_fields_sha256"] = digests
        close = panel["close"].where(panel["close"] > 0)
        opening = panel["open"].where(panel["open"] > 0)
        available = panel["volume"].gt(0)
        manifest["input_dimensions"] = {"dates_through_end": len(close), "securities": close.shape[1],
                                        "first_date": str(close.index[0].date()), "last_date": str(close.index[-1].date())}
        returns, metas, diagnostics, account_receipts, formation_audits = {}, {}, [], [], []

        def record_account(meta, target, rows):
            name = meta["portfolio"]
            account = simulate(opening, close, target, rows, pd.Timestamp(START), pd.Timestamp(END),
                               cost_bps=meta["cost_bps"], limit=.095, execution_available=available)
            path = LOCAL / f"{name}_account.parquet"
            account.to_parquet(path)
            returns[name] = account["return"]
            metas[name] = meta
            diagnostics.extend({**meta, **row} for row in account_diagnostics(account))
            account_receipts.append({**meta, "path": str(path.relative_to(ROOT)), "sha256": sha256(path),
                                     "n_days": len(account), "first_date": str(account.index[0].date()),
                                     "last_date": str(account.index[-1].date())})
            return account

        for window in WINDOWS:
            print(f"Compute fixed W{window} signals", flush=True)
            factors = compute(close, panel["volume"], panel["circulating_market_cap_ashare"], window=window)
            eligible = factors["eligible"] & factors["eligible"].sum(axis=1).ge(100).to_numpy()[:, None]
            scores = {factor: factors[factor].where(eligible) for factor in ("PATH", "REV")}
            if window == 5:
                times = time_components(factors["r1"], window)
                scores["PATH_TIME"] = times["PATH_TIME"].where(eligible).astype("float32")
                del times
            del factors
            gc.collect()
            eligible_target = equal_weight(eligible)
            # Keep one target at a time instead of retaining 15 dense matrices.
            for holding in HOLDINGS:
                rows = formation_rows(close.index, holding)
                for cost in COSTS:
                    record_account(metadata("EW", window, holding, "EW", cost), eligible_target, rows)
            del eligible_target
            for factor, score in scores.items():
                groups = quantiles(score)
                for holding in HOLDINGS:
                    rows = formation_rows(close.index, holding)
                    for t in rows:
                        formation_audits.append({"factor": factor, "window": window, "rebalance": holding,
                                                 "date": close.index[t], "eligible_n": int(eligible.iloc[t].sum()),
                                                 **{f"Q{q}_n": int(groups.iloc[t].eq(q).sum()) for q in range(1, 6)}})
                for q in range(1, 6):
                    target = equal_weight(groups.eq(q))
                    for holding in HOLDINGS:
                        rows = formation_rows(close.index, holding)
                        for cost in COSTS:
                            record_account(metadata(factor, window, holding, f"Q{q}", cost), target, rows)
                    del target
                for holding in HOLDINGS:
                    for cost in COSTS:
                        long = pd.read_parquet(LOCAL / f"{portfolio_name(factor, window, holding, 'Q5', cost)}_account.parquet")
                        short = pd.read_parquet(LOCAL / f"{portfolio_name(factor, window, holding, 'Q1', cost)}_account.parquet")
                        meta = metadata(factor, window, holding, "LS", cost)
                        name = meta["portfolio"]
                        returns[name] = spread_return(long["return"], short["return"], short.fees)
                        metas[name] = meta
                        diagnostics.extend({**meta, **row} for row in spread_diagnostics(long, short))
                print(f"Completed {factor} W{window}; {len(account_receipts)}/342 accounts, {time.time()-started:.1f}s", flush=True)
                del groups
            del eligible, scores
            gc.collect()

        daily = pd.DataFrame(returns)
        if len(account_receipts) != 342 or daily.shape[1] != 405 or not np.isfinite(daily.to_numpy()).all():
            raise ValueError("Incomplete or nonfinite grid")
        manifest["legacy_reconciliation"] = reconcile_legacy(daily)
        print("All 27 legacy PATH/REV/EW columns reconciled; evaluating complete grid", flush=True)
        risk = pd.read_csv(ROOT / "results/risk_factors_local_daily.csv", index_col=0, parse_dates=True).loc[:END]
        stats, alpha = evaluate_returns(daily, metas, risk)
        diagnostic_frame = pd.DataFrame(diagnostics)
        decomposition = decompose_cost_changes(stats, diagnostic_frame)
        daily.to_csv(OUT / "grid_daily_returns.csv", index_label="date", float_format="%.15g")
        tables = {"grid_performance.csv": stats, "grid_alpha.csv": alpha,
                  "grid_diagnostics.csv": diagnostic_frame, "grid_cost_decomposition.csv": decomposition,
                  "grid_formations.csv": pd.DataFrame(formation_audits)}
        for name, table in tables.items():
            table.to_csv(OUT / name, index=False, float_format="%.15g")
        if source_hashes() != manifest["source_sha256"]:
            raise ValueError("Grid source changed during computation")
        manifest.update(status="complete", elapsed_seconds=time.time() - started,
                        accounts=account_receipts, return_portfolios=list(metas.values()),
                        result_rows={name: len(table) for name, table in tables.items()},
                        daily_return_rows=len(daily), accounts_completed=len(account_receipts),
                        outputs_sha256={name: sha256(OUT / name) for name in ["grid_daily_returns.csv", *tables]},
                        git_at_completion=git_state())
        write_manifest(manifest)
        print(f"Grid complete: {len(account_receipts)} accounts, {daily.shape[1]} return series, {time.time()-started:.1f}s", flush=True)
    except BaseException as error:
        manifest.update(status="failed", error=f"{type(error).__name__}: {error}", elapsed_seconds=time.time() - started)
        write_manifest(manifest)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data/extracted/fire_data")
    parser.add_argument("--archive", type=Path, default=ROOT / "data/AStockData.tar.gz")
    args = parser.parse_args()
    run_grid(args.data, args.archive)


if __name__ == "__main__":
    main()
