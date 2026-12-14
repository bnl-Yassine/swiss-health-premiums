"""Data pipeline for the project "Swiss basic health insurance premiums" (DSMfM 2026, Group Y).

All functions read the public OFSP files stored unchanged in ``data/raw`` and return pandas objects.
Heavy steps are cached in ``data/processed`` so that the report renders quickly after the first run.
"""
from __future__ import annotations

import io
import os
import re
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

CANTONS = ["AG", "AI", "AR", "BE", "BL", "BS", "FR", "GE", "GL", "GR", "JU", "LU", "NE", "NW",
           "OW", "SG", "SH", "SO", "SZ", "TG", "TI", "UR", "VD", "VS", "ZG", "ZH"]
YEARS_ZIP = range(2019, 2027)          # yearly archives; 2027 comes from Prämien_CHEU.xlsx
COLS = ["Versicherer", "Kanton", "Hoheitsgebiet", "Geschäftsjahr", "Erhebungsjahr", "Region", "Altersklasse",
        "Unfalleinschluss", "Tarif", "Tariftyp", "Altersuntergruppe", "Franchisestufe", "Franchise", "Prämie",
        "isBaseP", "isBaseF", "Tarifbezeichnung"]

# Basic-insurance entities grouped by owner (proposed mapping, to be validated by the group).
MAP_GROUPS = {343: "Groupe Mutuel", 1479: "Groupe Mutuel", 1535: "Groupe Mutuel", 62: "Groupe Mutuel",
              774: "Groupe Mutuel", 1507: "Groupe Mutuel", 1113: "Groupe Mutuel",
              1555: "Visana", 1568: "Visana", 1386: "Visana", 1570: "Visana",
              1562: "Helsana", 994: "Helsana", 1566: "Helsana", 1565: "Helsana",
              8: "CSS", 1529: "CSS", 1569: "CSS", 1577: "CSS",
              1509: "Sanitas", 1575: "Sanitas", 509: "Sympany", 57: "Sympany",
              # insurers absorbed by another insurer (FOPH, KVSTAT table T 5.04, 2019-2024): mapped to the successor
              # so that a portfolio transfer is not counted as growth (sources in the report, Appendix C)
              762: "Sympany",                                  # Kolping -> Vivao Sympany, 1.1.2024
              182: "SWICA", 1384: "SWICA",                     # Provita -> SWICA, 1.1.2024
              558: "OKK", 455: "OKK",                          # KVF -> ÖKK, 1.1.2022
              1331: "rhenusana", 1401: "rhenusana",            # Stoffel Mels -> rhenusana, 1.1.2024
              1142: "Einsiedler", 134: "Einsiedler",           # Ingenbohl -> Einsiedler Krankenkasse, 1.1.2024
              1362: "sodalis", 941: "sodalis"}                 # Simplon -> sodalis, 1.1.2021


# FSO canton numbers 1-26 (order of the federal constitution), used by the swisstopo boundary file
CANTON_BY_NUMBER = ["ZH", "BE", "LU", "UR", "SZ", "OW", "NW", "GL", "ZG", "FR", "SO", "BS", "BL", "SH", "AR", "AI",
                    "SG", "GR", "AG", "TG", "TI", "VD", "VS", "NE", "GE", "JU"]


def canton_shapes(raw_dir: Path) -> list[tuple[str, np.ndarray]]:
    """Outer ring of each canton polygon (swissBOUNDARIES3D, simplified GeoJSON in WGS84), as (canton, lon/lat array).
    Features without geometry (small exclaves dropped by the simplification) are skipped."""
    import json
    g = json.loads((raw_dir / "ch_cantons.geojson").read_text(encoding="utf-8"))
    return [(CANTON_BY_NUMBER[f["properties"]["KANTONSNUM"] - 1], np.array(f["geometry"]["coordinates"][0])[:, :2])
            for f in g["features"] if f["geometry"]]


def group_of(insurer_id: int) -> str:
    """Return the owner group of a basic-insurance entity (the entity itself if not grouped)."""
    return MAP_GROUPS.get(int(insurer_id), f"id{int(insurer_id)}")


# --------------------------------------------------------------------------- reading
def read_csv_bytes(raw: bytes) -> pd.DataFrame:
    """Read an OFSP CSV: separator ';' (2019) or ',' (2020+), encoding UTF-8 with BOM or Latin-1."""
    for enc in ("utf-8-sig", "latin-1"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        first = text.split("\n", 1)[0]
        sep = ";" if first.count(";") > first.count(",") else ","
        return pd.read_csv(io.StringIO(text), sep=sep, dtype=str)
    raise ValueError("unknown encoding")


def read_kvd(raw_dir: Path, name: str) -> pd.DataFrame:
    """Read the data.csv of an export of the OFSP health insurance dashboard (kvd.bag.admin.ch)."""
    with zipfile.ZipFile(raw_dir / f"{name}.zip") as zf:
        return pd.read_csv(zf.open("data.csv"))


def _load_raw_premiums(raw_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    frames = []
    for y in YEARS_ZIP:
        with zipfile.ZipFile(raw_dir / f"Archiv_Praemien_{y}.zip") as zf:
            names = [n for n in zf.namelist() if n == "Prämien_CH.csv"]
            if not names:   # 2024: three versions; keep the full-year file (first match)
                names = [n for n in zf.namelist() if n.startswith("Prämien_CH") and n.endswith(".csv")][:1]
            frames.append(read_csv_bytes(zf.read(names[0]))[COLS])
    d27 = pd.read_excel(raw_dir / "Prämien_CHEU.xlsx", sheet_name="Data", usecols=list(range(18)), dtype=str)
    names27 = d27[["Versicherer", "VersName"]].drop_duplicates()
    names27["Versicherer"] = names27["Versicherer"].astype(int)
    frames.append(d27[COLS])
    return pd.concat(frames, ignore_index=True), names27


OLD_YEARS = range(2011, 2019)


def old_reference_premiums(raw_dir: Path, years=OLD_YEARS) -> pd.DataFrame:
    """Standard reference premium 2011-2018 (adult, accident cover, CHF 300 deductible, standard tariff,
    first premium region of the canton), from the older FOPH formats.
    2011-2014: columns G_ID, C_ID, JAHR, R_ID, M_ID (26 = adults), VAR_ID (05 = with accident), V_TYP, F, P.
    2015-2018: same coding as from 2019 (Versicherer, Kanton, Region, Altersklasse, ...).
    Raises an error if any requested year is missing."""
    out = []
    for y in years:
        path = raw_dir / f"Archiv_Praemien_{y}.zip"
        if not path.exists():
            continue
        with zipfile.ZipFile(path) as zf:
            # the main file: Praemien_CH.csv / Praemien_CH_.csv / Prämien_CH.csv (name stored in an old encoding)
            name = [n for n in zf.namelist() if re.fullmatch(r"Pr.{1,3}mien_CH_?\.csv", n)][0]
            d = read_csv_bytes(zf.read(name))
        d.columns = [c.strip() for c in d.columns]
        if "G_ID" in d.columns:
            d = d[(d["M_ID"].str.strip() == "26") & (d["VAR_ID"].str.strip().str.lstrip("0") == "5")
                  & (d["V_TYP"].str.strip() == "Base")]
            d = pd.DataFrame({"insurer_id": d["G_ID"].astype(int), "canton": d["C_ID"].str.strip(),
                              "region": d["R_ID"].astype(int), "franchise": pd.to_numeric(d["F"]),
                              "premium": pd.to_numeric(d["P"].str.replace(",", ".", regex=False))})
        else:
            tt = "Tarif-Typ" if "Tarif-Typ" in d.columns else "Tariftyp"
            d = d[d["Altersklasse"].str.contains("ERW") & d["Unfalleinschluss"].str.upper().str.startswith("MIT")
                  & (d[tt].str.upper() == "TAR-BASE")]
            d = pd.DataFrame({"insurer_id": d["Versicherer"].astype(int), "canton": d["Kanton"].str.strip(),
                              "region": d["Region"].str.extract(r"(\d)$")[0].astype(int),
                              "franchise": d["Franchise"].str.extract(r"(\d+)$")[0].astype(float),
                              "premium": pd.to_numeric(d["Prämie"].str.replace(",", ".", regex=False))})
        d = d[(d["franchise"] == 300) & d["canton"].isin(CANTONS)]
        d = d[d["region"] == d.groupby("canton")["region"].transform("min")]
        r = d.groupby(["canton", "insurer_id"], as_index=False)["premium"].min().rename(columns={"premium": "prem_std"})
        r["year"] = y
        out.append(r)
    missing = sorted(set(years) - {int(r["year"].iloc[0]) for r in out})
    if missing:   # never run Q2 silently on a shorter period than the one the report describes
        raise FileNotFoundError(f"Premium archives missing in {raw_dir}: {missing}. Run src/download.py first.")
    return pd.concat(out, ignore_index=True)


def harmonize(raw: pd.DataFrame, names27: pd.DataFrame) -> pd.DataFrame:
    """Harmonise the coding schemes of 2019-2026 and 2027 into one tidy panel."""
    p = raw.copy()
    p.columns = ["insurer_id", "canton", "territory", "year", "survey_year", "region_raw", "age_raw", "accident_raw",
                 "tariff_id", "tariff_type_raw", "age_sub", "fr_level", "franchise_raw", "premium", "is_base_p",
                 "is_base_f", "tariff_name"]
    p["insurer_id"] = p["insurer_id"].astype(int)
    p["year"] = p["year"].astype(int)
    p["premium"] = pd.to_numeric(p["premium"].str.replace(",", ".", regex=False), errors="coerce")
    p["franchise"] = p["franchise_raw"].str.extract(r"(\d+)$")[0].astype(float)   # FRA-300 / FRA_01_E_0300 -> 300
    a = p["age_raw"].str.upper()
    p["age_group"] = np.select([a.str.contains("KIN"), a.str.contains("JUG|JUN"), a.str.contains("ERW")],
                               ["child", "young_adult", "adult"], "other")
    p["with_accident"] = p["accident_raw"].str.upper().str.startswith("MIT")
    p["region"] = p["region_raw"].str.extract(r"(\d)$")[0].astype(int)
    t = p["tariff_type_raw"].str.upper().str.replace("TAR-", "", regex=False)       # BASE/HAM/HMO/DIV ; 2027: PRAXIS/TEL_DIG/FLEX
    p["tariff_type"] = t
    p["model"] = np.where(t.eq("BASE"), "standard", "alternative")
    p["is_base_p"] = p["is_base_p"].astype(int)
    p["is_base_f"] = p["is_base_f"].astype(int)
    p["insurer_name"] = p["insurer_id"].map(dict(zip(names27["Versicherer"], names27["VersName"])))
    p = p.drop(columns=["age_raw", "accident_raw", "franchise_raw", "region_raw", "fr_level"])
    for c in ["canton", "territory", "age_group", "tariff_type", "model", "tariff_name", "tariff_id", "age_sub"]:
        p[c] = p[c].astype("category")
    return p


def get_panel(project_root: Path) -> pd.DataFrame:
    """Premium panel 2019-2027 (about 2.2 million rows), cached in data/processed."""
    cache = project_root / "data" / "processed" / "premium_panel.pkl"
    if cache.exists():
        return pd.read_pickle(cache)
    raw, names27 = _load_raw_premiums(project_root / "data" / "raw")
    panel = harmonize(raw, names27)
    cache.parent.mkdir(parents=True, exist_ok=True)
    panel.to_pickle(cache)
    return panel


# --------------------------------------------------------------------------- validation
def validation_table(p: pd.DataFrame) -> pd.DataFrame:
    """Conformity and consistency checks on the premium panel."""
    n = len(p)
    rows = []

    def add(family, test, violations, comment=""):
        rows.append({"family": family, "check": test, "violations": int(violations),
                     "share_%": round(100 * violations / n, 4), "comment": comment})

    canton = p["canton"].astype(str)
    add("conformity", "missing premium, deductible, canton or insurer",
        p[["premium", "franchise", "canton", "insurer_id"]].isna().any(axis=1).sum())
    add("conformity", "premium <= 0", (p["premium"] <= 0).sum())
    add("conformity", "canton code outside the 26 cantons", (~canton.isin(CANTONS)).sum(),
        "ZE/ZR = posted workers, excluded from cantonal analyses")
    bad = ((p["age_group"].isin(["adult", "young_adult"]) & ~p["franchise"].isin([300, 500, 1000, 1500, 2000, 2500]))
           | ((p["age_group"] == "child") & ~p["franchise"].isin([0, 100, 200, 300, 400, 500, 600])))
    add("conformity", "deductible outside the legal values", bad.sum())
    key = ["year", "insurer_id", "canton", "region", "age_group", "age_sub", "with_accident", "tariff_id",
           "tariff_name", "franchise"]
    add("consistency", "duplicate tariff keys", p.duplicated(key).sum())
    d = p.sort_values(key[:-1] + ["franchise"])
    add("consistency", "premium increases with the deductible",
        (d.groupby(key[:-1], observed=True)["premium"].diff() > 1e-6).sum())
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- reference premium
def reference_premiums(p: pd.DataFrame) -> pd.DataFrame:
    """Reference premium per insurer, canton and year: adult, accident cover, CHF 300 deductible,
    first premium region of the canton; standard tariff and cheapest alternative model."""
    P = p[p["canton"].astype(str).isin(CANTONS)]
    A = P[(P["age_group"] == "adult") & P["with_accident"] & (P["franchise"] == 300)].copy()
    A["canton"] = A["canton"].astype(str)
    A["rmin"] = A.groupby(["year", "canton"])["region"].transform("min")
    A = A[A["region"] == A["rmin"]]
    std = (A[A["model"] == "standard"].groupby(["year", "canton", "insurer_id"], as_index=False)
           .agg(prem_std=("premium", "min"), insurer_name=("insurer_name", "first")))
    alt = (A[A["model"] == "alternative"].groupby(["year", "canton", "insurer_id"], as_index=False)
           .agg(prem_alt_min=("premium", "min")))
    ref = std.merge(alt, on=["year", "canton", "insurer_id"], how="left")
    ref["disc_alt"] = 1 - ref["prem_alt_min"] / ref["prem_std"]
    return ref


def rank_stability(ref: pd.DataFrame, min_insurers: int = 5) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Do cheap insurers stay cheap? Relative price = log(reference premium / canton median).
    Returns (1) the Spearman correlation of relative prices between year t-1 and t, by canton and year,
    and (2) the quartile of each insurer in its canton (0 = cheapest), wide by year."""
    r = ref.copy()
    r["relp"] = np.log(r["prem_std"] / r.groupby(["year", "canton"])["prem_std"].transform("median"))
    w = r.pivot_table(index=["canton", "insurer_id"], columns="year", values="relp")
    rows = []
    for y in w.columns[1:]:
        for c, g in w[[y - 1, y]].dropna().groupby(level=0):
            if len(g) >= min_insurers:
                rows.append({"year": y, "canton": c, "rho": g[y - 1].corr(g[y], method="spearman"), "n": len(g)})
    r["quartile"] = r.groupby(["year", "canton"])["relp"].transform(
        lambda x: pd.qcut(x.rank(method="first"), 4, labels=False))
    q = r.pivot_table(index=["canton", "insurer_id"], columns="year", values="quartile")
    return pd.DataFrame(rows), q


def deductible_discounts(p: pd.DataFrame, year: int) -> pd.DataFrame:
    """Premium reduction (%) of each deductible relative to CHF 300, by canton and insurer
    (adult, accident cover, standard tariff, first premium region of the canton)."""
    A = p[p["canton"].astype(str).isin(CANTONS) & (p["age_group"] == "adult") & p["with_accident"]
          & (p["model"] == "standard") & (p["year"] == year)].copy()
    A["rmin"] = A.groupby("canton", observed=True)["region"].transform("min")
    A = A[A["region"] == A["rmin"]]
    dd = A.groupby(["canton", "insurer_id", "franchise"], observed=True)["premium"].min().unstack()
    return (1 - dd.div(dd[300], axis=0)) * 100


# --------------------------------------------------------------------------- Q1: variance decomposition
def variance_decomposition(p: pd.DataFrame, project_root: Path, n_sample: int = 300_000, seed: int = 42) -> pd.DataFrame:
    """Share of the variance of log premiums explained by each factor (alone and unique contribution).
    Sample of adult tariffs with accident cover in the 26 cantons; cached in data/processed."""
    cache = project_root / "data" / "processed" / "q1_variance_decomposition.csv"
    if cache.exists():
        return pd.read_csv(cache)
    canton = p["canton"].astype(str)
    d = p[(p["age_group"] == "adult") & p["with_accident"] & canton.isin(CANTONS) & (p["premium"] > 0)].copy()
    d["lp"] = np.log(d["premium"])
    d["geography"] = d["canton"].astype(str) + "_" + d["region"].astype(str)
    d["year_f"] = d["year"].astype(str)
    d["deductible"] = d["franchise"].astype(int).astype(str)
    d["insurer"] = d["insurer_id"].astype(str)
    d["model_f"] = d["model"].astype(str)
    s = d.sample(min(n_sample, len(d)), random_state=seed)
    y = s["lp"].to_numpy(dtype=float)
    ss = ((y - y.mean()) ** 2).sum()

    def r2(cols):
        X = np.hstack([np.ones((len(s), 1), np.float32)] +
                      [pd.get_dummies(s[c], drop_first=True).astype(np.float32).to_numpy() for c in cols])
        b, *_ = np.linalg.lstsq(X, y, rcond=None)
        return 1 - ((y - X @ b) ** 2).sum() / ss

    factors = {"Geography (canton x region)": "geography", "Deductible": "deductible", "Year": "year_f",
               "Insurance model": "model_f", "Insurer": "insurer"}
    full = r2(list(factors.values()))
    rows = [{"factor": k, "R2_alone": r2([v]), "unique_contribution": full - r2([f for f in factors.values() if f != v])}
            for k, v in factors.items()]
    out = pd.DataFrame(rows)
    out.loc[len(out)] = {"factor": "Full model (all factors)", "R2_alone": full, "unique_contribution": np.nan}
    out.to_csv(cache, index=False)
    return out


# --------------------------------------------------------------------------- insured persons, prices and growth
def insured_by_insurer(raw_dir: Path) -> pd.DataFrame:
    ii = read_kvd(raw_dir, "insured-insurer")
    ii = ii[ii["insurer_no"].astype(str) != "all"]
    S = (ii[ii["region"].isin(CANTONS)]
         .rename(columns={"insurer_no": "insurer_id", "region": "canton", "value": "stock"})
         [["year", "insurer_id", "canton", "stock"]].copy())
    S["insurer_id"] = S["insurer_id"].astype(int)
    S["grp"] = S["insurer_id"].map(group_of)
    return S


def growth_price_panel(ref: pd.DataFrame, S: pd.DataFrame) -> pd.DataFrame:
    """Group x canton x year panel: log growth of insured persons and log relative price
    (reference premium of the group / median of groups in the canton and year)."""
    r = ref.merge(S[["year", "insurer_id", "canton", "stock"]], on=["year", "insurer_id", "canton"], how="left")
    r["grp"] = r["insurer_id"].map(group_of)
    r["stock"] = r["stock"].fillna(1.0).clip(lower=1.0)
    g = (r.groupby(["grp", "canton", "year"])
         .apply(lambda x: pd.Series({"prem": np.average(x["prem_std"], weights=x["stock"])})).reset_index())
    g["relp"] = np.log(g["prem"] / g.groupby(["year", "canton"])["prem"].transform("median"))
    Sg = S.groupby(["grp", "canton", "year"], as_index=False)["stock"].sum().sort_values(["grp", "canton", "year"])
    Sg["stock_lag"] = Sg.groupby(["grp", "canton"])["stock"].shift(1)
    Sg["year_lag"] = Sg.groupby(["grp", "canton"])["year"].shift(1)
    Sg = Sg[Sg["year_lag"] == Sg["year"] - 1].copy()
    Sg["g"] = np.log(Sg["stock"] / Sg["stock_lag"])
    d = Sg.merge(g[["grp", "canton", "year", "relp"]], on=["grp", "canton", "year"])
    d = d[(d["stock_lag"] >= 1000) & np.isfinite(d["g"]) & (d["g"].abs() <= 0.5) & d["relp"].notna()].copy()
    d["size_lag"] = np.log(d["stock_lag"])
    d["cy"] = d["canton"] + "_" + d["year"].astype(str)
    d["ins"] = d["grp"]
    d["quartile"] = d.groupby(["year", "canton"])["relp"].transform(
        lambda x: pd.qcut(x.rank(method="first"), 4, labels=False) if len(x) >= 4 else np.nan)
    return d


def ols(df: pd.DataFrame, y: str, xs: list[str], fe: list[str], cluster: str, weights: str | None = None):
    """OLS with fixed effects (dummy variables) and cluster-robust standard errors.
    Returns (coefficients table, n, number of clusters)."""
    yv = df[y].to_numpy(dtype=float)
    parts = [df[xs].astype(float)] + [pd.get_dummies(df[f], prefix=f, drop_first=True).astype(float) for f in fe]
    X = pd.concat(parts, axis=1)
    X.insert(0, "const", 1.0)
    Xv = X.to_numpy()
    w = np.ones(len(yv)) if weights is None else np.sqrt(df[weights].to_numpy(dtype=float))
    Xw, yw = Xv * w[:, None], yv * w
    beta, *_ = np.linalg.lstsq(Xw, yw, rcond=None)
    u = yw - Xw @ beta
    XtXi = np.linalg.pinv(Xw.T @ Xw)
    cl = df[cluster].to_numpy()
    meat = np.zeros((Xv.shape[1],) * 2)
    for c in np.unique(cl):
        sc = Xw[cl == c].T @ u[cl == c]
        meat += np.outer(sc, sc)
    G = len(np.unique(cl))
    n, k = Xv.shape
    V = XtXi @ meat @ XtXi * (G / (G - 1)) * ((n - 1) / (n - k))
    out = pd.DataFrame({"coef": beta, "se": np.sqrt(np.diag(V))}, index=X.columns).loc[xs]
    out["t"] = out["coef"] / out["se"]
    return out, n, G


def switching_rates(raw_dir: Path) -> pd.DataFrame:
    """Share (%) of insured persons who stay in their canton and change insurer, by year and canton (and CH).
    Dashboard export 'insurer-changes' (FOPH, EFIND data); the period '2022-2023' is labelled 2023, the year
    in which the new insurer and the new premiums apply."""
    c = read_kvd(raw_dir, "insurer-changes")
    a = c[(c["agegroup"] == "all") & (c["sex"] == "all") & (c["region_movement_category"] == "stayed")
          & (c["type_of_change"] == "changed")].copy()
    a["year"] = a["period"].str[-4:].astype(int)
    a["canton"] = a["region"].str.replace("CH-", "", regex=False)
    out = a.pivot_table(index="year", columns="canton", values="type_of_change_pct") * 100
    return out[[c for c in out.columns if c in CANTONS or c == "CH"]]


# --------------------------------------------------------------------------- Q2: costs, results, reserves
def reserves_market(raw_dir: Path) -> pd.DataFrame:
    res = read_kvd(raw_dir, "premium-reserves")
    res = res[res["insurer_no"].astype(str) != "all"]
    m = res.groupby("year").agg(reserves_bn=("reserves", lambda x: x.sum() / 1e3),
                                minimum_bn=("min_reserves", lambda x: x.sum() / 1e3),
                                median_solvency=("solvency_ratio", "median"))
    m["market_solvency"] = m["reserves_bn"] / m["minimum_bn"]
    return m


def market_margin(raw_dir: Path) -> pd.DataFrame:
    """National premiums earned, benefits and administrative costs per insured person (CHF)."""
    e = read_kvd(raw_dir, "premium-expenses_per_person").set_index("year")
    e["margin"] = e["premiums_earned"] - e["total_cost"]
    return e


def cost_vs_premium(raw_dir: Path, ref: pd.DataFrame, canton: str = "GE") -> pd.DataFrame:
    cost = read_kvd(raw_dir, "cost_monitoring-gross_benefit-yearly")
    cost = cost[(cost["costGroup"] == "all") & (cost["sex"] == "all") & (cost["agegroup"] == "all")
                & (cost["method"] == "accounting_year") & (cost["agegroup_type"] == "mokke_detailed")]
    cc = cost.pivot_table(index="year", columns="region", values="value")
    prem = ref.groupby(["year", "canton"])["prem_std"].median().unstack()
    comp = pd.DataFrame({"cost_per_insured": cc[canton], "reference_premium": prem[canton]}).dropna()
    return comp


def costs_by_canton(raw_dir: Path) -> pd.DataFrame:
    """Gross benefits per insured person (CHF per year, accounting year), by year and canton (and CH)."""
    cost = read_kvd(raw_dir, "cost_monitoring-gross_benefit-yearly")
    cost = cost[(cost["costGroup"] == "all") & (cost["sex"] == "all") & (cost["agegroup"] == "all")
                & (cost["method"] == "accounting_year") & (cost["agegroup_type"] == "mokke_detailed")]
    return cost.pivot_table(index="year", columns="region", values="value")


def model_shares(raw_dir: Path) -> pd.DataFrame:
    """Share of adults in an alternative insurance model, by region (canton or CH) and year."""
    M = read_kvd(raw_dir, "insured-insurance_model")
    A = M[(M["agegroup"] == "adults") & (M["insurance_form"] == "all") & (M["insurance_model"] != "all")
          & (M["deductible_level"].astype(str) == "all")]
    sh = A.groupby(["region", "year", "insurance_model"])["value"].sum().unstack().fillna(0)
    sh = sh.div(sh.sum(axis=1), axis=0)
    return (1 - sh["standard"]).unstack(0)


# --------------------------------------------------------------------------- Q3: insurer results by group
KV_COLS = ["insurer_id", "name", "stock", "premium_pp", "net_benefit_pp", "cost_share_pp", "gross_benefit_pp", "ra_pp",
           "admin_pp", "result_pp", "provisions_pp", "reserves_pp", "benefit_ratio", "ra_pct_income"]


def insurer_results(raw_dir: Path, years=range(2019, 2025)) -> pd.DataFrame:
    """Table T 5.01 of the OFSP statistics of compulsory health insurance (values per insured person, CHF)."""
    frames = []
    for year in years:
        with zipfile.ZipFile(raw_dir / f"KVSTAT_{year}.zip") as zf:
            member = [n for n in zf.namelist() if os.path.basename(n).startswith("KV501") and n.lower().endswith(".xlsx")][0]
            x = pd.read_excel(io.BytesIO(zf.read(member)), header=None)
        d = x.iloc[10:, :14].copy()
        d.columns = KV_COLS
        d["insurer_id"] = pd.to_numeric(d["insurer_id"], errors="coerce")
        d = d[d["insurer_id"] > 0]
        for c in KV_COLS[2:]:
            d[c] = pd.to_numeric(d[c], errors="coerce")
        d["insurer_id"] = d["insurer_id"].astype(int)
        d["year"] = year
        frames.append(d)
    K = pd.concat(frames, ignore_index=True)
    K["grp"] = K["insurer_id"].map(group_of)
    return K


# --------------------------------------------------------------------------- Béluga benchmark
def beluga_benchmark(p: pd.DataFrame, S: pd.DataFrame, canton: str = "GE", years=range(2024, 2028),
                     target_discount: float = 0.20) -> pd.DataFrame:
    """Average standard premium (adult, CHF 300 deductible, accident cover) weighted by insured persons,
    the premium implied by a 20% discount, and the existing alternative-model tariffs of the same profile.
    Weights: insured persons of each insurer in the canton (all ages and models), latest available year.
    Counts and shares of alternatives are counts of tariffs (an insurer can offer several), not of insurers or insured."""
    g = p[(p["canton"].astype(str) == canton) & (p["age_group"] == "adult") & p["with_accident"] & (p["franchise"] == 300)]
    rows = []
    last_stock_year = int(S["year"].max())
    for y in years:
        gy = g[g["year"] == y]
        std = gy[gy["model"] == "standard"].groupby("insurer_id")["premium"].min()
        wy = min(y, last_stock_year)
        w = S[(S["canton"] == canton) & (S["year"] == wy)].set_index("insurer_id")["stock"].reindex(std.index).fillna(0)
        avg = float(np.average(std, weights=w))
        alt = gy[gy["model"] == "alternative"]["premium"]
        rows.append({"year": y, "weights_year": wy, "n_insurers_standard": len(std), "weighted_standard_premium": avg,
                     "target_premium_minus_20pct": (1 - target_discount) * avg, "n_alternative_tariffs": len(alt),
                     "cheapest_alternative": float(alt.min()),
                     "n_alternative_tariffs_at_or_below_target": int((alt <= (1 - target_discount) * avg).sum()),
                     "share_of_alternative_tariffs_15pct_below_avg": float((alt <= 0.85 * avg).mean())})
    return pd.DataFrame(rows).set_index("year")
