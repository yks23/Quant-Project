"""Explicit post-result diagnostics, preserving all primary continuation outputs.

The additional moderation specification and common-date comparison are governed
by CONTINUATION_DIAGNOSTICS.md, written after the primary findings were read.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from continuation.mechanisms import (ROOT, PERIODS, FEATURES, STRONG_TERMS, WEAK_TERMS,
                                     fit_date_hac, holm_fixed_family, save, sha256)

MODERATION_TERMS = (*STRONG_TERMS, "zREV_x_market_R5", "zREV_x_market_vol20")


def expand_date_statistics(grams, crossproducts, market_r5, market_vol20):
    """Exact date-specific column map, without changing sample or preprocessing."""
    grams = np.asarray(grams, dtype=float)
    crossproducts = np.asarray(crossproducts, dtype=float)
    r5, vol = np.asarray(market_r5, dtype=float), np.asarray(market_vol20, dtype=float)
    n, width, other = grams.shape
    if width != len(STRONG_TERMS) or other != width or crossproducts.shape != (n, width):
        raise ValueError("Unexpected primary sufficient-statistic dimensions")
    if r5.shape != (n,) or vol.shape != (n,) or not np.isfinite(r5).all() or not np.isfinite(vol).all():
        raise ValueError("Missing or misaligned date market controls")
    transforms = np.zeros((n, width, width + 2))
    transforms[:, :, :width] = np.eye(width)
    reversal = STRONG_TERMS.index("zREV")
    transforms[:, reversal, width] = r5
    transforms[:, reversal, width + 1] = vol
    expanded_grams = np.einsum("tij,tik,tkl->tjl", transforms, grams, transforms)
    expanded_cross = np.einsum("tij,ti->tj", transforms, crossproducts)
    return expanded_grams, expanded_cross, transforms


def common_date_sorts(spreads: pd.DataFrame) -> pd.DataFrame:
    """Compare fixed methods on shared dates; this adds no significance test."""
    rows = []
    for period in PERIODS:
        for feature in FEATURES:
            part = spreads.loc[spreads.period.eq(period) & spreads.feature.eq(feature)]
            if part.duplicated(["method", "date"]).any():
                raise ValueError("Duplicated date/method in primary sort events")
            methods = {method: part.loc[part.method.eq(method)].set_index("date")
                       for method in ("matched", "naive")}
            valid = {method: frame.index[np.isfinite(frame.spread)] for method, frame in methods.items()}
            common = valid["matched"].intersection(valid["naive"]).sort_values()
            for method, frame in methods.items():
                selected = frame.loc[common]
                rows.append({"period": period, "feature": feature, "method": method,
                             "n_dates": len(common), "original_valid_dates": len(valid[method]),
                             "mean": selected.spread.mean(),
                             "mean_R5_difference": selected.R5_difference.mean(),
                             "mean_observed_R5_difference": selected.observed_R5_difference.mean(),
                             "mean_paired_strata": selected.paired_strata.mean(),
                             "first_date": common.min() if len(common) else pd.NaT,
                             "last_date": common.max() if len(common) else pd.NaT})
    return pd.DataFrame(rows)


def fit_or_record(grams, crossproducts, counts):
    """A singular diagnostic is an explicit finding, never silently dropped."""
    information = np.asarray(grams).sum(axis=0)
    rank = int(np.linalg.matrix_rank(information))
    width = information.shape[0]
    if rank == width:
        return {"model_status": "full_rank", **fit_date_hac(grams, crossproducts, counts)}
    return {"model_status": "rank_deficient", "beta": np.full(width, np.nan),
            "se": np.full(width, np.nan), "t": np.full(width, np.nan), "p": np.full(width, np.nan),
            "covariance": np.full((width, width), np.nan), "rank": rank,
            "condition_number": float(np.linalg.cond(information)),
            "n_dates": len(grams), "n_obs": int(np.sum(counts)), "df": len(grams) - 1}


def run(output: Path, local: Path):
    started = time.time()
    amendment = ROOT / "CONTINUATION_DIAGNOSTICS.md"
    if not amendment.is_file():
        raise FileNotFoundError("Write the post-result diagnostic amendment before calculating")
    parent_path = output / "mechanisms_manifest.json"
    parent = json.loads(parent_path.read_text())
    if parent["status"] != "complete":
        raise ValueError("Primary mechanisms are incomplete")
    primary_hash = sha256(parent_path)
    for filename, digest in parent["output_sha256"].items():
        if sha256(output / filename) != digest:
            raise ValueError(f"Primary output changed before diagnostics: {filename}")
    source_stats = ROOT / parent["sufficient_statistics"]["path"]
    if sha256(source_stats) != parent["sufficient_statistics"]["sha256"]:
        raise ValueError("Primary sufficient statistics changed")
    stats = np.load(source_stats, allow_pickle=False)
    audit = pd.read_csv(output / "breadth_date_audit.csv", parse_dates=["date"]).set_index("date")
    spreads = pd.read_csv(output / "sort_spread_events.csv", parse_dates=["date"])
    common = common_date_sorts(spreads)
    coefficients, covariances, payload = [], [], {}
    for period in PERIODS:
        dates = pd.DatetimeIndex(stats[f"{period}_dates"])
        grams, cross, counts = (stats[f"{period}_{key}"] for key in ("grams", "crossproducts", "counts"))
        selected = audit.loc[dates]
        if not selected.period.eq(period).all() or not selected.regression_status.eq("included").all():
            raise ValueError("Primary dates do not match the formation audit")
        r5, vol = selected.market_R5.to_numpy(), selected.market_vol20.to_numpy()
        # Read full precision date constants from A: intercept x market variable.
        # CSV values above are independently checked at export precision.
        r5_exact = grams[:, 0, STRONG_TERMS.index("market_R5")]
        vol_exact = grams[:, 0, STRONG_TERMS.index("market_vol20")]
        np.testing.assert_allclose(r5, r5_exact, rtol=1e-10, atol=1e-13)
        np.testing.assert_allclose(vol, vol_exact, rtol=1e-10, atol=1e-13)
        expanded, expanded_cross, transforms = expand_date_statistics(grams, cross, r5_exact, vol_exact)
        payload.update({f"{period}_dates": dates.to_numpy(), f"{period}_grams": expanded,
                        f"{period}_crossproducts": expanded_cross, f"{period}_counts": counts,
                        f"{period}_column_maps": transforms})
        for model, terms in (("weak", WEAK_TERMS), ("market_controls", STRONG_TERMS),
                             ("moderation_controlled", MODERATION_TERMS)):
            width = len(terms)
            fit = fit_or_record(expanded[:, :width, :width], expanded_cross[:, :width], counts)
            for j, term in enumerate(terms):
                coefficients.append({"period": period, "model": model, "term": term,
                                     **{key: float(fit[key][j]) for key in ("beta", "se", "t", "p")},
                                     **{key: fit[key] for key in ("model_status", "rank", "condition_number", "n_dates", "n_obs", "df")},
                                     "hac_lags": 2, "first_date": dates.min(), "last_date": dates.max()})
            covariances.extend({"period": period, "model": model, "term_i": name_i, "term_j": name_j,
                                "cov": float(fit["covariance"][i, j]), "model_status": fit["model_status"]}
                               for i, name_i in enumerate(terms) for j, name_j in enumerate(terms))
    coef = pd.DataFrame(coefficients)
    interactions = coef.loc[coef.term.eq("zREV_x_B")].copy()
    interactions["p_holm_interaction3"] = np.nan
    for period in PERIODS:
        indices = interactions.index[interactions.period.eq(period)]
        if len(indices) != 3:
            raise ValueError("Incomplete post-result three-model family")
        interactions.loc[indices, "p_holm_interaction3"] = holm_fixed_family(interactions.loc[indices, "p"])
    outputs = {"common_date_sort_diagnostics.csv": common, "moderation_coefficients.csv": coef,
               "moderation_covariance.csv": pd.DataFrame(covariances),
               "moderation_interactions.csv": interactions}
    for filename, frame in outputs.items():
        save(frame, output, filename)
    local.mkdir(parents=True, exist_ok=True)
    target_stats = local / "moderation_sufficient_statistics.npz"
    np.savez_compressed(target_stats, **payload)
    if sha256(parent_path) != primary_hash:
        raise ValueError("Primary manifest changed while diagnostics ran")
    for filename, digest in parent["output_sha256"].items():
        if sha256(output / filename) != digest:
            raise ValueError(f"Diagnostics changed a primary artifact: {filename}")
    manifest = {"status": "complete", "created_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
                "seconds": time.time() - started, "sample_status": "post-result exploratory diagnostic; not prespecified",
                "amendment_sha256": sha256(amendment), "primary_manifest_sha256": primary_hash,
                "archive_sha256": parent["archive_sha256"], "primary_outputs_unchanged": True,
                "primary_sufficient_statistics_sha256": sha256(source_stats),
                "code_sha256": {f"continuation/{name}": sha256(Path(__file__).with_name(name)) for name in
                                ("mechanisms.py", "mechanism_diagnostics.py", "tests_mechanism_diagnostics.py")},
                "output_sha256": {filename: sha256(output / filename) for filename in outputs},
                "sufficient_statistics": {"path": str(target_stats.relative_to(ROOT)), "sha256": sha256(target_stats),
                                          "terms": MODERATION_TERMS,
                                          "column_map": "M_t=[I_11,market_R5_t*e_zREV,market_vol20_t*e_zREV]; A13=M_t' A11 M_t; b13=M_t' b11"},
                "inference": parent["inference"], "common_date_inference": "descriptive means only, no new p values",
                "multiplicity": "Holm3 per period for three breadth interaction specifications; original Holm2 unchanged"}
    (output / "diagnostics_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(interactions[["period", "model", "beta", "p", "p_holm_interaction3", "rank", "condition_number"]].to_string(index=False))
    print("Post-result diagnostics complete; primary outputs unchanged.")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "results/continuation")
    parser.add_argument("--local", type=Path, default=ROOT / "data/processed/continuation")
    args = parser.parse_args()
    run(args.output, args.local)


if __name__ == "__main__":
    main()
