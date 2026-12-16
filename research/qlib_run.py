"""Qlib data processing and factor-level session IC. No portfolio construction."""

import pandas as pd
from research.overnight import TARGET, SEM, HALVES


def use_handler(samples, features, out):
    import qlib
    from qlib.config import REG_US
    from qlib.data.dataset.handler import DataHandlerLP

    qlib.init(
        region=REG_US,
        kernels=1,
        provider_uri=str(out.resolve()),
        expression_cache=None,
        dataset_cache=None,
    )
    meta = samples.drop(columns=[*TARGET, *features])
    frame = (
        samples[["trade_date", "ticker", *features, *TARGET]]
        .rename(columns={"ticker": "instrument", "trade_date": "datetime"})
        .set_index(["datetime", "instrument"])
        .sort_index()
    )
    frame.columns = pd.MultiIndex.from_tuples(
        [("label" if c in TARGET else "feature", c) for c in frame.columns]
    )
    handler = DataHandlerLP.from_df(frame)
    data = handler.fetch(col_set=DataHandlerLP.CS_RAW).copy()
    data.columns = data.columns.get_level_values(-1)
    result = data.reset_index().rename(
        columns={"instrument": "ticker", "datetime": "trade_date"}
    )
    if len(result) != len(samples):
        raise ValueError("Qlib changed the number of observations")
    return meta.merge(result, on=["trade_date", "ticker"], validate="1:1")


def qlib_diagnostics(samples, features):
    from qlib.contrib.eva.alpha import calc_ic

    data = (
        samples[samples.status == "COMPLETE"]
        .rename(columns={"ticker": "instrument", "trade_date": "datetime"})
        .set_index(["datetime", "instrument"])
        .sort_index()
    )
    result = []
    for f in features:
        for h in (HALVES if f in SEM else (0,)):
            key = f"{f}_h{h}" if h else f
            if key not in data:
                continue
            z = data[[key, "r15"]].dropna()
            z = z[z.groupby(level="datetime")[key].transform("size") >= 3]
            if z.empty or z[key].nunique() < 2:
                continue
            ic, rank = calc_ic(z[key], z.r15)
            result.append(
                pd.DataFrame(
                    dict(ic=ic, rank_ic=rank, factor_id=f, half_life_hours=h)
                ).reset_index()
            )
    return (
        pd.concat(result, ignore_index=True)
        if result
        else pd.DataFrame(
            columns=["datetime", "ic", "rank_ic", "factor_id", "half_life_hours"]
        )
    )
