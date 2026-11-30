"""Independently reconcile the continuation's published evidence and local accounts.

This verifier recomputes statistics from daily returns, event cells, and date-level
sufficient statistics. It does not trust a producer's recorded ``passed`` flag.
The original study's files are checked against the baseline Git objects.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from pathlib import Path
import subprocess

import numpy as np
import pandas as pd
from scipy import stats
import statsmodels.api as sm
from statsmodels.stats.multitest import multipletests

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
BASE_COMMIT = "2927f4382c6fa9cd05e31e1d7531725fc4ba3376"
PERIODS = {
    "full": ("2015-04-01", "2024-12-31"),
    "development": ("2015-04-01", "2020-12-31"),
    "validation_reused": ("2021-01-01", "2021-12-31"),
    "reused_2022_2024": ("2022-01-01", "2024-12-31"),
}
MECHANISM_PERIODS = {key: value for key, value in PERIODS.items() if key != "full"}
WEAK_TERMS = ["const", "zREV", "B_centered", "zREV_x_B", "R1", "vol20", "logcap", "lograwprice", "Amihud"]
STRONG_TERMS = WEAK_TERMS + ["market_R5", "market_vol20"]
MODELS = {"CAPM": ["MKT"], "FF3": ["MKT", "SMB", "HML"], "Carhart4": ["MKT", "SMB", "HML", "MOM"]}


def require(condition, message):
    if not bool(condition):
        raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def table(path, required, unique):
    frame = pd.read_csv(path)
    require(not frame.empty, f"Empty evidence table: {path}")
    require(set(required).issubset(frame.columns), f"Missing columns in {path}: {set(required) - set(frame.columns)}")
    require(not frame.duplicated(unique).any(), f"Duplicate evidence keys in {path}: {unique}")
    return frame


def close(actual, expected, label, atol=2e-8, rtol=3e-7):
    a, e = np.asarray(actual, dtype=float), np.asarray(expected, dtype=float)
    require(a.shape == e.shape, f"Shape mismatch for {label}: {a.shape}, {e.shape}")
    if not np.allclose(a, e, atol=atol, rtol=rtol, equal_nan=True):
        differences=np.abs(a-e)
        finite=differences[np.isfinite(differences)]
        detail=float(finite.max()) if finite.size else "nonfinite or empty difference"
        raise ValueError(f"Numerical mismatch: {label}; max finite error {detail}")


def expected_grid():
    configurations = [(f, w, h) for f in ("PATH", "REV") for w in (5, 10, 20) for h in (5, 10, 20)]
    configurations += [("PATH_TIME", 5, h) for h in (5, 10, 20)]
    accounts, spreads = {}, {}
    for factor, window, rebalance in configurations:
        for cost in (0, 10, 30):
            for group in [f"Q{q}" for q in range(1, 6)] + ["LS"]:
                key = f"{factor}_W{window}_H{rebalance}_{group}_c{cost}"
                metadata = {"factor": factor, "window": window, "rebalance": rebalance, "cost_bps": cost, "group": group}
                (spreads if group == "LS" else accounts)[key] = metadata
    for window, rebalance, cost in itertools.product((5, 10, 20), (5, 10, 20), (0, 10, 30)):
        accounts[f"EW_W{window}_H{rebalance}_c{cost}"] = {"factor": "EW", "window": window, "rebalance": rebalance, "cost_bps": cost, "group": "EW"}
    return configurations, accounts, spreads


def mean_hac(values, lags, t_reference=False):
    y = pd.Series(values).replace([np.inf, -np.inf], np.nan).dropna().to_numpy(float)
    require(len(y) > 0, "Empty series cannot pass mean verification")
    if t_reference:
        residual = y - y.mean()
        long_run = residual @ residual
        for lag in range(1, min(lags, len(y)-1)+1):
            long_run += 2 * (1 - lag / (lags + 1)) * (residual[lag:] @ residual[:-lag])
        variance = long_run / len(y)**2 * len(y) / (len(y)-1) if len(y)>1 else 0
        se = np.sqrt(max(variance, 0))
        statistic = y.mean()/se if se>0 and len(y)>=20 else np.nan
        pvalue = 2*stats.t.sf(abs(statistic), len(y)-1) if len(y)>=20 else np.nan
        return dict(mean=y.mean(), se=se, t=statistic, p=pvalue, n_dates=len(y))
    if len(y) < 20:
        return dict(mean=y.mean(), t=np.nan, p=np.nan, n=len(y))
    fit = sm.OLS(y, np.ones((len(y),1))).fit(cov_type="HAC", cov_kwds={"maxlags":min(lags,len(y)-2),"use_correction":True})
    return dict(mean=float(fit.params[0]), t=float(fit.tvalues[0]), p=float(fit.pvalues[0]), n=len(y))


def verify_history():
    paths = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", BASE_COMMIT, "study"], cwd=REPO, text=True).splitlines()
    require(len(paths) > 80, "Historical Git study evidence unexpectedly incomplete")
    for name in paths:
        original = subprocess.check_output(["git", "show", f"{BASE_COMMIT}:{name}"], cwd=REPO)
        expected = hashlib.sha256(original).hexdigest()
        require((REPO/name).is_file(), f"Deleted historical research artifact: {name}")
        require(digest(REPO/name) == expected, f"Changed historical research artifact: {name}")
    snapshot=json.loads((ROOT/"config/integrated_report_snapshot.json").read_text())
    require(len(snapshot["evidence_sha256"])==37,"Unexpected historical evidence snapshot size")
    for name,expected in snapshot["evidence_sha256"].items():
        require(digest(ROOT/name)==expected,f"Historical snapshot mismatch: {name}")
    reports={name:digest(ROOT/"reports"/name) for name in ("factor_study_report.pdf","mechanism_execution_supplement.pdf","integrated_research_report.pdf")}
    return {"baseline_commit": BASE_COMMIT, "unchanged_study_files": len(paths),"frozen_snapshot_files":37,"unchanged_reports_sha256":reports}


def verify_grid(output, local):
    configurations, accounts, spreads = expected_grid()
    all_metadata = {**accounts, **spreads}
    daily = pd.read_csv(output/"grid_daily_returns.csv", index_col=0, parse_dates=True)
    require(not daily.empty and daily.index.is_unique and daily.index.is_monotonic_increasing, "Invalid daily return index")
    require(set(daily.columns)==set(all_metadata), "Incomplete or extra grid portfolio series")
    require(np.isfinite(daily.to_numpy(float)).all(), "Nonfinite grid daily returns")
    require((daily.to_numpy(float)>-1).all(), "Synthetic or cash NAV has nonpositive compounding factor")
    reference = pd.read_csv(ROOT/"results/daily_portfolio_returns.csv", index_col=0, parse_dates=True)
    require(daily.index.equals(reference.index), "Grid dates differ from fixed historical interval")
    legacy_count=0
    for factor in ("PATH", "REV"):
        for cost in (0,10,30):
            for group in [f"Q{q}" for q in range(1,6)]+["LS"]:
                old=f"{factor}_{group}_c{cost}"
                if old in reference:
                    close(daily[f"{factor}_W5_H5_{group}_c{cost}"], reference[old], old, atol=1e-9, rtol=0)
                    legacy_count += 1
    for cost in (0,10,30):
        close(daily[f"EW_W5_H5_c{cost}"], reference[f"EW_c{cost}"], f"EW baseline {cost}", atol=1e-9, rtol=0)
        legacy_count += 1
    perf=table(output/"grid_performance.csv", ["period","portfolio","n_days","annual_mean","annual_excess","cagr","sharpe","max_drawdown","total_return","annual_excess_RF","annual_vs_EW"], ["period","portfolio"])
    alpha=table(output/"grid_alpha.csv", ["period","portfolio","model","alpha_month","alpha_annual","t","p","n_months","p_holm_21"], ["period","portfolio","model"])
    expected_keys={(period,portfolio) for period in PERIODS for portfolio in all_metadata}
    require(set(map(tuple,perf[["period","portfolio"]].to_numpy()))==expected_keys, "Performance grid missing or extra keys")
    require(set(map(tuple,alpha[["period","portfolio","model"]].to_numpy()))=={(*key,model) for key in expected_keys for model in MODELS}, "Alpha grid missing or extra keys")
    risk=pd.read_csv(ROOT/"results/risk_factors_local_daily.csv", index_col=0, parse_dates=True)
    rf=risk.RF.reindex(daily.index)
    require(rf.notna().all(), "Missing daily RF requires explicit treatment")
    monthly_returns=(1+daily).groupby(daily.index.to_period("M")).prod(min_count=1)-1
    monthly_risk=(1+risk).groupby(risk.index.to_period("M")).prod(min_count=1)-1
    perf_index=perf.set_index(["period","portfolio"])
    alpha_index=alpha.set_index(["period","portfolio","model"])
    for period,(start,end) in PERIODS.items():
        for portfolio,meta in all_metadata.items():
            r=daily[portfolio].loc[start:end]
            require(len(r)>0, f"No returns for {period} {portfolio}")
            excess=r if meta["group"]=="LS" else r-rf.reindex(r.index)
            nav=(1+r).cumprod()
            mean_test=mean_hac(excess,10)
            expected={"n_days":len(r),"annual_mean":r.mean()*252,"annual_excess":excess.mean()*252,
                      "cagr":nav.iloc[-1]**(252/len(r))-1,"sharpe":excess.mean()/excess.std(ddof=1)*np.sqrt(252),
                      "max_drawdown":(nav/nav.cummax().clip(lower=1)-1).min(),"total_return":nav.iloc[-1]-1,
                      "mean_t":mean_test["t"],"mean_p":mean_test["p"],
                      "annual_excess_RF":np.nan if meta["group"]=="LS" else excess.mean()*252,
                      "annual_vs_EW":np.nan if meta["group"]=="LS" else (r-daily[f'EW_W{meta["window"]}_H{meta["rebalance"]}_c{meta["cost_bps"]}'].reindex(r.index)).mean()*252}
            row=perf_index.loc[(period,portfolio)]
            for field,value in expected.items():
                close(row[field],value,f"performance {period} {portfolio} {field}")
            y=monthly_returns[portfolio].loc[pd.Period(start,"M"):pd.Period(end,"M")]
            joined=pd.concat([y.rename("portfolio"),monthly_risk],axis=1).dropna()
            dep=joined.portfolio if meta["group"]=="LS" else joined.portfolio-joined.RF
            for model,factors in MODELS.items():
                fit=sm.OLS(dep,sm.add_constant(joined[factors],has_constant="add")).fit(cov_type="HAC",cov_kwds={"maxlags":3,"use_correction":True})
                target=alpha_index.loc[(period,portfolio,model)]
                for field,value in {"alpha_month":fit.params["const"],"alpha_annual":fit.params["const"]*12,
                                    "t":fit.tvalues["const"],"p":fit.pvalues["const"],"r2":fit.rsquared,"n_months":len(joined)}.items():
                    close(target[field],value,f"alpha {period} {portfolio} {model} {field}")
        primary=alpha.loc[alpha.period.eq(period)&alpha.model.eq("Carhart4")&alpha.portfolio.isin([f"{f}_W{w}_H{h}_LS_c10" for f,w,h in configurations])]
        require(len(primary)==21 and np.isfinite(primary.p).all(), f"Incomplete Holm21 family for {period}")
        close(primary.p_holm_21,multipletests(primary.p,method="holm")[1],f"Holm21 {period}")
    fees={}
    diagnostic=table(output/"grid_diagnostics.csv", ["period","portfolio","fee_annual","gross_actual_annual_mean"], ["period","portfolio"]).set_index(["period","portfolio"])
    require(set(diagnostic.index)==expected_keys, "Incomplete diagnostic grid")
    for portfolio,meta in accounts.items():
        account=pd.read_parquet(local/f"{portfolio}_account.parquet")
        require(account.index.equals(daily.index), f"Account dates differ: {portfolio}")
        require(np.isfinite(account.to_numpy(float)).all(),f"Nonfinite account: {portfolio}")
        require((account.nav>0).all() and (account.fees>=0).all() and (account.cash_weight>=-1e-10).all(), f"Invalid cash/fees/NAV: {portfolio}")
        close(account["return"], daily[portfolio], f"account return {portfolio}", atol=1e-10,rtol=0)
        independently_compounded=(1+daily[portfolio]).cumprod()
        close(account.nav,independently_compounded,f"account NAV {portfolio}",atol=1e-9,rtol=1e-8)
        if meta["cost_bps"]==0:
            require(account.fees.eq(0).all(),f"Nonzero fees at zero cost: {portfolio}")
        if meta["group"]=="Q1":
            fees[portfolio]=account.fees
        for period,(start,end) in PERIODS.items():
            part=account.loc[start:end]
            row=diagnostic.loc[(period,portfolio)]
            for field,value in {"fee_annual":part.fees.mean()*252,"gross_actual_annual_mean":(part["return"]+part.fees).mean()*252,
                                "turnover_annual":part.turnover.mean()*252,"cash_weight":part.cash_weight.mean(),
                                "mean_holdings":part.holdings.mean(),"max_stale_weight":part.stale_weight.max(),
                                "blocked_buy_total":part.blocked_buy.sum(),"blocked_sell_total":part.blocked_sell.sum()}.items():
                close(row[field],value,f"diagnostic {period} {portfolio} {field}")
    for portfolio,meta in spreads.items():
        prefix=f'{meta["factor"]}_W{meta["window"]}_H{meta["rebalance"]}'
        q1=f'{prefix}_Q1_c{meta["cost_bps"]}'
        q5=f'{prefix}_Q5_c{meta["cost_bps"]}'
        expected=daily[q5]-daily[q1]-2*fees[q1]
        close(daily[portfolio],expected,f"two-leg fee identity {portfolio}",atol=1e-10,rtol=0)
        for period in PERIODS:
            long=diagnostic.loc[(period,q5)]
            short=diagnostic.loc[(period,q1)]
            row=diagnostic.loc[(period,portfolio)]
            close(row.fee_annual,long.fee_annual+short.fee_annual,f"both leg fees {period} {portfolio}")
            close(row.gross_actual_annual_mean,long.gross_actual_annual_mean-short.gross_actual_annual_mean,f"LS actual gross {period} {portfolio}")
            close(row.turnover_annual,long.turnover_annual+short.turnover_annual,f"two leg turnover {period} {portfolio}")
    decomposition=table(output/"grid_cost_decomposition.csv", ["period","factor","group","rebalance","net_change_annual","gross_actual_change_annual","fee_saving_annual","residual"], ["period","factor","group","rebalance"])
    close(decomposition.net_change_annual,decomposition.gross_actual_change_annual+decomposition.fee_saving_annual,"cost decomposition identity",atol=1e-10,rtol=0)
    close(decomposition.residual,np.zeros(len(decomposition)),"cost decomposition residual",atol=1e-10,rtol=0)
    for row in decomposition.itertuples(index=False):
        current=(f"EW_W5_H{row.rebalance}_c10" if row.group=="EW" else f"{row.factor}_W5_H{row.rebalance}_{row.group}_c10")
        base=("EW_W5_H5_c10" if row.group=="EW" else f"{row.factor}_W5_H5_{row.group}_c10")
        start,end=PERIODS[row.period]
        close(row.net_change_annual,(daily[current].loc[start:end]-daily[base].loc[start:end]).mean()*252,"cost decomposition daily net delta")
        close(row.fee_saving_annual,diagnostic.loc[(row.period,base),"fee_annual"]-diagnostic.loc[(row.period,current),"fee_annual"],"decomposition fee saving")
        close(row.gross_actual_change_annual,diagnostic.loc[(row.period,current),"gross_actual_annual_mean"]-diagnostic.loc[(row.period,base),"gross_actual_annual_mean"],"decomposition actual gross delta")
        zero_delta=(daily[current[:-2]+"0"].loc[start:end]-daily[base[:-2]+"0"].loc[start:end]).mean()*252
        close(row.zero_cost_net_change_annual,zero_delta,"zero cost path delta")
        close(row.gross_path_difference_annual,row.gross_actual_change_annual-zero_delta,"position path effect")
    require(len(decomposition)==152,"Incomplete cost decomposition grid")
    formations=table(output/"grid_formations.csv",["factor","window","rebalance","date","eligible_n",*[f"Q{q}_n" for q in range(1,6)]],["factor","window","rebalance","date"])
    require(set(map(tuple,formations[["factor","window","rebalance"]].drop_duplicates().to_numpy()))==set(configurations),"Incomplete formation grid")
    close(formations[[f"Q{q}_n" for q in range(1,6)]].sum(axis=1),formations.eligible_n,"Quintile assignment universe count",atol=0,rtol=0)
    for (factor,window,rebalance),part in formations.groupby(["factor","window","rebalance"]):
        dates=pd.DatetimeIndex(pd.to_datetime(part.date))
        require(dates.equals(daily.index[:-1:rebalance]),f"Incorrect formation phase: {factor} W{window} H{rebalance}")
    return {"daily_rows":len(daily),"portfolio_series":len(daily.columns),"actual_cash_accounts":len(accounts),
            "synthetic_spread_series":len(spreads),"legacy_series_reconciled":legacy_count,
            "performance_rows_recomputed":len(perf),"all_model_alpha_rows_recomputed":len(alpha)}


def verify_manifest(output, name):
    manifest=json.loads((output/name).read_text())
    require(manifest.get("status")=="complete",f"Incomplete run manifest: {name}")
    require(manifest.get("protocol_sha256")==digest(ROOT/"CONTINUATION_PROTOCOL.md"), f"Protocol fingerprint mismatch: {name}")
    outputs=manifest.get("outputs_sha256",manifest.get("output_sha256",{}))
    require(len(outputs)>=5,f"Missing output fingerprints: {name}")
    for filename,expected in outputs.items():
        require(digest(output/filename)==expected,f"Output fingerprint mismatch: {name}: {filename}")
    code=manifest.get("code_sha256",manifest.get("source_sha256",{}) if name.startswith("grid") else {})
    if code:
        for filename,expected in code.items():
            require(digest(ROOT/filename)==expected,f"Code fingerprint mismatch: {filename}")
    fields=manifest.get("input_fields_sha256",{})
    if not fields and name.startswith("mechanisms"):
        fields=manifest.get("source_sha256",{})
    require(len(fields)>=4,f"Missing field fingerprints: {name}")
    if "sufficient_statistics" in manifest:
        receipt=manifest["sufficient_statistics"]
        require(digest(ROOT/receipt["path"])==receipt["sha256"],"Sufficient statistics fingerprint mismatch")
    for filename,expected in fields.items():
        path=ROOT/"data/extracted/fire_data"/(filename if filename.endswith(".feather") else filename+".feather")
        require(digest(path)==expected,f"Field fingerprint mismatch: {filename}")
    require(manifest.get("archive_sha256")=="38c40f84bb0a7f269b5775d8a80b712cf81138593f5bfb1bae0e91aff3e2228b",f"Archive fingerprint mismatch: {name}")
    if name.startswith("grid"):
        require(len(manifest.get("accounts",[]))==342,"Incomplete account receipt set")
        for receipt in manifest["accounts"]:
            require(digest(ROOT/receipt["path"])==receipt["sha256"],f"Local account fingerprint mismatch: {receipt['path']}")
    return len(outputs)


def verify_mechanisms(output, local):
    # Implemented against aggregate cells so paired strata can be rederived.
    keys=["date","feature","method","quintile"]
    events=table(output/"sort_events.csv",keys+["label_end","period","mean_return","formed_n","observed_n"],keys)
    spreads=table(output/"sort_spread_events.csv",["date","feature","method","period","label_end","spread"],["date","feature","method"])
    cells=table(output/"sort_cells.csv",["date","feature","method","stratum","quintile","mean_return","mean_R5","formed_n","observed_n"],["date","feature","method","stratum","quintile"])
    for frame in (events,spreads,cells):
        frame["date"]=pd.to_datetime(frame.date)
        if "label_end" in frame:
            frame["label_end"]=pd.to_datetime(frame.label_end)
            require(frame.label_end.gt(frame.date).all(),"Invalid event label chronology")
            for period,(start,end) in MECHANISM_PERIODS.items():
                part=frame.loc[frame.period.eq(period)]
                require(not part.empty,f"Missing mechanism period {period}")
                require(part.date.ge(start).all() and part.label_end.le(end).all(),f"Cross-period event leakage in {period}")
        if "formed_n" in frame:
            require((frame.observed_n<=frame.formed_n).all() and (frame.observed_n>=0).all(),"Impossible outcome coverage")
    audit=table(output/"breadth_date_audit.csv",["date","label_end","status","regression_status","formed_n","observed_n"],["date"])
    audit["date"]=pd.to_datetime(audit.date)
    require((audit.observed_n<=audit.formed_n).all(),"Impossible formation audit coverage")
    included=audit.loc[audit.status.eq("included")]
    require(included.formed_n.ge(100).all(),"A too-small mechanism pool was included")
    require(set(events.date)==set(included.date),"Event dates differ from included formation audit")
    require(events.groupby("date").size().eq(30).all() and spreads.groupby("date").size().eq(6).all(),"Missing event configuration/date")
    require(set(map(tuple,events.loc[events.formed_n.gt(0),keys].to_numpy()))==set(map(tuple,cells[keys].drop_duplicates().to_numpy())),"Event/cell coverage mismatch")
    require(set(events.feature)=={"C","RECENT","CW"} and set(events.method)=={"matched","naive"} and set(events.quintile)==set(range(1,6)),"Missing sort feature/method/group")
    require(cells.formed_n.ge(5).all(),"A formation cell below the prespecified five-stock minimum was included")
    # Each formed stratum must retain all quintiles despite missing future labels.
    require(cells.groupby(["date","feature","method","stratum"]).quintile.nunique().eq(5).all(),"Incomplete formed stratum")
    event_index=events.set_index(keys)
    spread_index=spreads.set_index(["date","feature","method"])
    for key,group in cells.groupby(["date","feature","method"],sort=True):
        for quintile,part in group.groupby("quintile"):
            row=event_index.loc[(*key,quintile)]
            for field,value in {"mean_return":part.mean_return.mean(),"mean_R5":part.mean_R5.mean(),
                                "formed_n":part.formed_n.sum(),"observed_n":part.observed_n.sum(),
                                "formed_strata":part.stratum.nunique(),"observed_strata":part.mean_return.notna().sum()}.items():
                close(row[field],value,f"sort cell aggregation {key} {quintile} {field}")
        pivot=group.pivot(index="stratum",columns="quintile",values="mean_return")
        paired=pivot.loc[pivot[1].notna()&pivot[5].notna()]
        expected=(paired[5]-paired[1]).mean()
        row=spread_index.loc[key]
        close(row.spread,expected,f"paired spread {key}")
        close(row.paired_strata,len(paired),f"paired strata count {key}")
    groups=table(output/"sort_summary.csv",["period","method","feature","quintile","mean","se","t","p","n_dates"],["period","method","feature","quintile"])
    sums=table(output/"sort_spread_summary.csv",["period","method","feature","mean","se","t","p","n_dates","p_holm_three_features"],["period","method","feature"])
    require(len(groups)==3*2*3*5 and len(sums)==3*2*3,"Incomplete mechanism summary grid")
    for target,source,keyfields,seriesfield in ((groups,events,["period","method","feature","quintile"],"mean_return"),(sums,spreads,["period","method","feature"],"spread")):
        indexed=target.set_index(keyfields)
        for key,part in source.groupby(keyfields,sort=True):
            values=part.sort_values("date")[seriesfield]
            nonmissing=values.dropna()
            expected=mean_hac(values,2,t_reference=True) if len(nonmissing) else {"mean":np.nan,"se":np.nan,"t":np.nan,"p":np.nan,"n_dates":0}
            row=indexed.loc[key]
            for field,value in expected.items():
                close(row[field],value,f"sort HAC summary {key} {field}")
    for key,part in sums.groupby(["period","method"]):
        require(len(part)==3,f"Incomplete Holm3 family {key}")
        raw=part.p.fillna(1)
        expected=multipletests(raw,method="holm")[1]
        expected[part.p.isna().to_numpy()]=np.nan
        close(part.p_holm_three_features,expected,f"Holm3 {key}")
    coefficients=table(output/"breadth_coefficients.csv",["period","model","term","beta","se","t","p","n_dates","n_obs","p_holm_interaction2"],["period","model","term"])
    require(len(coefficients)==3*(len(WEAK_TERMS)+len(STRONG_TERMS)),"Incomplete breadth model coefficients")
    covariance_table=table(output/"breadth_covariance.csv",["period","model","term_i","term_j","cov"],["period","model","term_i","term_j"])
    require(len(covariance_table)==3*(len(WEAK_TERMS)**2+len(STRONG_TERMS)**2),"Incomplete covariance grid")
    sufficient=np.load(local/"breadth_sufficient_statistics.npz",allow_pickle=False)
    for period in MECHANISM_PERIODS:
        dates=pd.to_datetime(sufficient[f"{period}_dates"])
        require(dates.is_unique and dates.is_monotonic_increasing,"Invalid sufficient-statistic dates")
        g=sufficient[f"{period}_grams"]
        b=sufficient[f"{period}_crossproducts"]
        counts=sufficient[f"{period}_counts"]
        require(len(g)==len(dates) and (counts>0).all(),"Invalid sufficient statistic sample size")
        for model,terms in (("weak",WEAK_TERMS),("market_controls",STRONG_TERMS)):
            width=len(terms)
            gram=g[:,:width,:width]
            cross=b[:,:width]
            information=np.sum(gram,axis=0)
            require(np.linalg.matrix_rank(information)==width,"Rank-deficient pooled model")
            inverse=np.linalg.inv(information)
            beta=inverse@cross.sum(axis=0)
            scores=np.array([cross[j]-gram[j]@beta for j in range(len(dates))])
            meat=scores.T@scores
            for lag in (1,2):
                covariance=scores[lag:].T@scores[:-lag]
                meat += (1-lag/3)*(covariance+covariance.T)
            vcov=inverse@meat@inverse.T*len(dates)/(len(dates)-1)
            se=np.sqrt(np.maximum(np.diag(vcov),0))
            statistic=beta/se
            pvalues=2*stats.t.sf(abs(statistic),len(dates)-1)
            row=coefficients.loc[coefficients.period.eq(period)&coefficients.model.eq(model)].set_index("term").loc[terms]
            for field,value in {"beta":beta,"se":se,"t":statistic,"p":pvalues}.items():
                close(row[field].to_numpy(),value,f"date HAC breadth {period} {model} {field}",atol=2e-7,rtol=1e-6)
            published_covariance=covariance_table.loc[covariance_table.period.eq(period)&covariance_table.model.eq(model)].pivot(index="term_i",columns="term_j",values="cov").loc[terms,terms]
            close(published_covariance.to_numpy(),vcov,f"published covariance {period} {model}",atol=2e-10,rtol=2e-6)
            require(row.n_dates.eq(len(dates)).all() and row.n_obs.eq(counts.sum()).all(),"Inflated pooled degrees of freedom")
        primary=coefficients.loc[coefficients.period.eq(period)&coefficients.term.eq("zREV_x_B")]
        require(len(primary)==2,"Incomplete breadth interaction family")
        close(primary.p_holm_interaction2,multipletests(primary.p,method="holm")[1],f"Holm2 {period}")
    return {"sort_cell_rows":len(cells),"quintile_event_rows":len(events),"paired_spread_event_rows":len(spreads),
            "sort_summary_rows_recomputed":len(groups)+len(sums),"breadth_coefficients_recomputed":len(coefficients)}


def verify_diagnostics(output, local):
    """Independently rederive the disclosed post-result comparisons."""
    manifest=json.loads((output/"diagnostics_manifest.json").read_text())
    require(manifest.get("status")=="complete","Post-result diagnostics incomplete")
    require(manifest["amendment_sha256"]==digest(ROOT/"CONTINUATION_DIAGNOSTICS.md"),"Diagnostic amendment changed")
    require(manifest["primary_manifest_sha256"]==digest(output/"mechanisms_manifest.json"),"Diagnostic parent changed")
    for name,expected in manifest["code_sha256"].items():
        require(digest(ROOT/name)==expected,f"Diagnostic source changed: {name}")
    for name,expected in manifest["output_sha256"].items():
        require(digest(output/name)==expected,f"Diagnostic evidence changed: {name}")
    receipt=manifest["sufficient_statistics"]
    require(digest(ROOT/receipt["path"])==receipt["sha256"],"Diagnostic sufficient statistics changed")
    primary=np.load(local/"breadth_sufficient_statistics.npz",allow_pickle=False)
    expanded=np.load(ROOT/receipt["path"],allow_pickle=False)
    terms=STRONG_TERMS+["zREV_x_market_R5","zREV_x_market_vol20"]
    require(receipt["terms"]==terms,"Unexpected additional moderation terms")
    coefficients=table(output/"moderation_coefficients.csv",["period","model","term","beta","se","t","p","model_status"],["period","model","term"])
    covariance=table(output/"moderation_covariance.csv",["period","model","term_i","term_j","cov"],["period","model","term_i","term_j"])
    interactions=table(output/"moderation_interactions.csv",["period","model","term","p_holm_interaction3"],["period","model","term"])
    require(len(coefficients)==99 and len(covariance)==1113 and len(interactions)==9,"Incomplete three-model diagnostic output")
    for period in MECHANISM_PERIODS:
        g=primary[f"{period}_grams"]
        b=primary[f"{period}_crossproducts"]
        n=primary[f"{period}_counts"]
        require(np.array_equal(primary[f"{period}_dates"],expanded[f"{period}_dates"]) and np.array_equal(n,expanded[f"{period}_counts"]),"Diagnostic changed the date/sample selection")
        maps=np.zeros((len(g),11,13))
        maps[:,:,:11]=np.eye(11)
        maps[:,1,11]=g[:,0,9]
        maps[:,1,12]=g[:,0,10]
        expected_g=np.stack([m.T@a@m for m,a in zip(maps,g)])
        expected_b=np.stack([m.T@a for m,a in zip(maps,b)])
        close(expanded[f"{period}_column_maps"],maps,f"exact date column map {period}",atol=1e-14,rtol=1e-12)
        close(expanded[f"{period}_grams"],expected_g,f"exact expanded Gram {period}",atol=1e-13,rtol=1e-12)
        close(expanded[f"{period}_crossproducts"],expected_b,f"exact expanded crossproduct {period}",atol=1e-13,rtol=1e-12)
        for model,names in (("weak",WEAK_TERMS),("market_controls",STRONG_TERMS),("moderation_controlled",terms)):
            k=len(names)
            a=expected_g[:,:k,:k]
            x=expected_b[:,:k]
            information=a.sum(axis=0)
            target=coefficients.loc[coefficients.period.eq(period)&coefficients.model.eq(model)].set_index("term").loc[names]
            rank=np.linalg.matrix_rank(information)
            require(target["rank"].eq(rank).all(),"Diagnostic model rank differs")
            if rank<k:
                require(target.model_status.eq("rank_deficient").all() and target[["beta","se","t","p"]].isna().all().all(),"Singular model was not reported as such")
                continue
            require(target.model_status.eq("full_rank").all(),"Full-rank model mislabeled")
            inverse=np.linalg.inv(information)
            beta=np.linalg.solve(information,x.sum(axis=0))
            scores=np.stack([xt-at@beta for xt,at in zip(x,a)])
            meat=scores.T@scores
            for lag in (1,2):
                lagged=scores[lag:].T@scores[:-lag]
                meat+=(1-lag/3)*(lagged+lagged.T)
            vcov=inverse@meat@inverse.T*len(a)/(len(a)-1)
            se=np.sqrt(np.maximum(np.diag(vcov),0))
            tstat=beta/se
            pvalues=2*stats.t.sf(abs(tstat),len(a)-1)
            for field,value in {"beta":beta,"se":se,"t":tstat,"p":pvalues}.items():
                close(target[field].to_numpy(),value,f"diagnostic date HAC {period} {model} {field}",atol=2e-7,rtol=1e-6)
            published=covariance.loc[covariance.period.eq(period)&covariance.model.eq(model)].pivot(index="term_i",columns="term_j",values="cov").loc[names,names]
            close(published.to_numpy(),vcov,f"diagnostic covariance {period} {model}",atol=2e-10,rtol=2e-6)
            require(target.n_dates.eq(len(a)).all() and target.n_obs.eq(n.sum()).all(),"Diagnostic inflated sample size")
        family=interactions.loc[interactions.period.eq(period)]
        expected=multipletests(family.p.fillna(1),method="holm")[1]
        expected[family.p.isna().to_numpy()]=np.nan
        close(family.p_holm_interaction3,expected,f"diagnostic Holm3 {period}")
    common=table(output/"common_date_sort_diagnostics.csv",["period","feature","method","n_dates","mean","mean_R5_difference"],["period","feature","method"])
    require(len(common)==18,"Incomplete common-date comparisons")
    events=pd.read_csv(output/"sort_spread_events.csv",parse_dates=["date"])
    for period,feature in itertools.product(MECHANISM_PERIODS,("C","RECENT","CW")):
        part=events.loc[events.period.eq(period)&events.feature.eq(feature)]
        pivot=part.pivot(index="date",columns="method",values="spread")
        dates=pivot.dropna(subset=["matched","naive"]).index
        for method in ("matched","naive"):
            source=part.loc[part.method.eq(method)&part.date.isin(dates)]
            row=common.loc[common.period.eq(period)&common.feature.eq(feature)&common.method.eq(method)].iloc[0]
            close(row.n_dates,len(dates),"common date count",atol=0,rtol=0)
            close(row["mean"],source.spread.mean(),"common date spread")
            close(row.mean_R5_difference,source.R5_difference.mean(),"common date R5 difference")
            close(row.mean_observed_R5_difference,source.observed_R5_difference.mean(),"common observed R5 difference")
    return {"common_date_rows_recomputed":len(common),"moderation_coefficients_recomputed":len(coefficients),"covariance_cells_recomputed":len(covariance),"three_model_interactions":len(interactions),"primary_sample_preserved":True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=ROOT/"results/continuation")
    parser.add_argument("--local",type=Path,default=ROOT/"data/processed/continuation")
    args=parser.parse_args()
    result={"status":"running","historical_evidence":verify_history()}
    result["grid"]=verify_grid(args.output,args.local)
    result["mechanisms"]=verify_mechanisms(args.output,args.local)
    result["post_result_diagnostics"]=verify_diagnostics(args.output,args.local)
    result["fingerprinted_outputs"]={name:verify_manifest(args.output,name) for name in ("grid_manifest.json","mechanisms_manifest.json")}
    archive=ROOT/"data/AStockData.tar.gz"
    require(archive.stat().st_size==1396296954 and digest(archive)=="38c40f84bb0a7f269b5775d8a80b712cf81138593f5bfb1bae0e91aff3e2228b","Actual archive verification failed")
    result["actual_archive_sha256"]="38c40f84bb0a7f269b5775d8a80b712cf81138593f5bfb1bae0e91aff3e2228b"
    result.update(status="passed",verifier_sha256=digest(Path(__file__)),protocol_sha256=digest(ROOT/"CONTINUATION_PROTOCOL.md"),
                  limitations="Numerical and provenance verification, not a certification of raw-data completeness, trade feasibility, causal mechanisms, or unseen-sample performance.")
    (args.output/"verification.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
