"""Walk forward by whole trading date. Only completed reopens enter training."""

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import Ridge, LinearRegression
from research.overnight import CATALOG, TARGET, WINDOW, HALVES, SEM, labels_at

DEFAULT = sorted(factor["factor_id"] for factor in CATALOG)
KEY = ["trade_date", "ticker"]
MIN_DATES = 5
MIN_ROWS = 10


def fit_predict(x, y, z, alpha=5.0):
    if not x.shape[1]:
        return np.tile(y.mean(axis=0), (len(z), 1)), None, None
    scale = StandardScaler().fit(x)
    model = Ridge(alpha=alpha) if alpha else LinearRegression()
    model.fit(scale.transform(x), y)
    return model.predict(scale.transform(z)), model, scale


def corr(x, y, rank=False):
    if rank:
        x, y = pd.Series(x).rank(), pd.Series(y).rank()
    if len(x) < 3 or np.ptp(np.asarray(x)) == 0 or np.ptp(np.asarray(y)) == 0:
        return np.nan
    return np.corrcoef(x, y)[0, 1]


def evaluate(data, features=DEFAULT, versions=None, *, diagnostics=True):
    samples = data.sort_values(KEY).reset_index(drop=True)
    weights = []
    observations = []
    curves = []
    contributions = []
    experiments = []
    folds = []
    for sid, now in samples.groupby("session"):
        hist = samples[
            (samples.session >= sid - WINDOW)
            & (samples.session < sid)
            & (samples.open_at + pd.Timedelta(minutes=15) <= now.cutoff_at.iloc[0])
        ]
        hist = labels_at(hist, now.cutoff_at.iloc[0], versions)
        hist = hist[hist.status == "COMPLETE"]
        date = now.trade_date.iloc[0]
        cols = [
            f
            for f in features
            if f in hist
            and hist[f].notna().sum() >= max(5, len(hist) * 0.5)
            and hist[f].std() > 1e-10
        ]
        ready = (
            len(hist) >= MIN_ROWS
            and hist.session.nunique() >= MIN_DATES
            and sid >= WINDOW
        )
        folds.append(
            dict(
                trade_date=date,
                history_sessions=min(sid, WINDOW),
                training_dates=hist.session.nunique(),
                rows=len(hist),
                latest_label_end=(
                    (hist.open_at.max() + pd.Timedelta(minutes=15))
                    if len(hist)
                    else None
                ),
                features=",".join(cols),
                model=(
                    ("ridge" if cols else "history_mean") if ready else "insufficient"
                ),
            )
        )
        if not ready:
            for row in now.itertuples():
                observations.append(
                    dict(
                        trade_date=date,
                        ticker=row.ticker,
                        expected_return=None,
                        actual_return=row.r15 if row.status == "COMPLETE" else None,
                        model="insufficient",
                        status=row.status,
                        abs_error=None,
                        zero_abs_error=None,
                    )
                )
            continue
        med = hist[cols].median()
        x = hist[cols].fillna(med).to_numpy(float)
        z = now[cols].fillna(med).to_numpy(float)
        y = hist[TARGET].to_numpy(float)
        pred, reg, scale = fit_predict(x, y, z)
        ols, linear, _ = fit_predict(x, y, z, 0)
        if cols and (
            len(x) <= len(cols) + 1 or np.linalg.cond(scale.transform(x)) > 1000
        ):
            ols[:] = np.nan
            linear = None
        actual = now.r15.where(now.status == "COMPLETE").to_numpy(float)
        for i, row in enumerate(now.itertuples()):
            key = dict(trade_date=date, ticker=row.ticker)
            observations.append(
                dict(
                    **key,
                    expected_return=pred[i, -1],
                    actual_return=actual[i],
                    model="ridge" if cols else "history_mean",
                    status=row.status,
                    abs_error=abs(pred[i, -1] - actual[i]),
                    zero_abs_error=abs(actual[i]),
                    ols_abs_error=abs(ols[i, -1] - actual[i]),
                    mean_abs_error=abs(y[:, -1].mean() - actual[i]),
                    intercept=reg.intercept_[-1] if reg else y[:, -1].mean(),
                )
            )
            for m in range(15):
                curves.append(
                    dict(
                        **key,
                        horizon_min=m + 1,
                        expected_return=pred[i, m],
                        actual_return=getattr(row, TARGET[m]),
                    )
                )
        if not diagnostics or not cols:
            continue
        for j, f in enumerate(cols):
            reduced, _, _ = fit_predict(
                np.delete(x, j, axis=1), y, np.delete(z, j, axis=1)
            )
            for name, m in [("ridge", reg), ("ols", linear)]:
                if m is None:
                    continue
                weights.append(
                    dict(
                        trade_date=date,
                        factor_id=f,
                        model=name,
                        coefficient=m.coef_[-1, j],
                        mean=scale.mean_[j],
                        scale=scale.scale_[j],
                        impute=med[f],
                        intercept=m.intercept_[-1],
                    )
                )
            for i, ticker in enumerate(now.ticker):
                contributions.append(
                    dict(
                        trade_date=date,
                        ticker=ticker,
                        factor_id=f,
                        imputed=pd.isna(now[f].iloc[i]),
                        value=z[i, j],
                        contribution=reg.coef_[-1, j]
                        * (z[i, j] - scale.mean_[j])
                        / scale.scale_[j],
                    )
                )
            for h in HALVES if f in SEM else (0,):
                key = f"{f}_h{h}" if h else f
                xx = x.copy()
                zz = z.copy()
                if h and h != 72:
                    xx[:, j] = hist[key].fillna(hist[key].median())
                    zz[:, j] = now[key].fillna(hist[key].median())
                    alt, _, _ = fit_predict(xx, y, zz)
                else:
                    alt = pred
                mask = np.isfinite(actual) & now[key].notna().to_numpy()
                if not mask.any():
                    continue
                yy = actual[mask]
                v = zz[mask, j]
                err = np.abs(alt[mask, -1] - yy).mean()
                experiments.append(
                    dict(
                        trade_date=date,
                        factor_id=f,
                        half_life_hours=h,
                        n=int(mask.sum()),
                        ic=corr(v, yy),
                        rank_ic=corr(v, yy, True),
                        mae=err,
                        removal_delta=np.abs(reduced[mask, -1] - yy).mean() - err,
                        sign=reg.coef_[-1, j] if h in (0, 72) else np.nan,
                    )
                )

    def table(values, cols):
        return pd.DataFrame(values) if values else pd.DataFrame(columns=cols.split())

    tests = table(
        experiments,
        "trade_date factor_id half_life_hours n ic rank_ic mae removal_delta sign",
    )
    aggregate = tests.groupby(["factor_id", "half_life_hours"], as_index=False).agg(
        dates=("trade_date", "nunique"),
        samples=("n", "sum"),
        valid_ic_dates=("ic", "count"),
        mean_ic=("ic", "mean"),
        mean_rank_ic=("rank_ic", "mean"),
        mae=("mae", "mean"),
        removal_delta=("removal_delta", "mean"),
        mean_weight=("sign", "mean"),
        weight_sd=("sign", "std"),
    )
    return dict(
        validation=aggregate,
        experiments=tests,
        weights=table(
            weights,
            "trade_date factor_id model coefficient mean scale impute intercept",
        ),
        predictions=table(
            observations,
            "trade_date ticker model expected_return actual_return status abs_error zero_abs_error",
        ),
        path_estimates=table(
            curves, "trade_date ticker horizon_min expected_return actual_return"
        ),
        contributions=table(
            contributions, "trade_date ticker factor_id value contribution imputed"
        ),
        windows=table(
            folds, "trade_date history_sessions training_dates rows features model"
        ),
    )
