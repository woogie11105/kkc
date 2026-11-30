"""Gradient Boosting 회귀로 월세·전세 시세 예측 + 시세 대비 비교.

데이터: 국토교통부 / 서울시 전월세 실거래가 (자치구/법정동, 면적, 층, 건축년도, 보증금, 월세, 신규/갱신 ...).
월세와 전세를 따로 학습한다 (2026-11-30 실험, 최근 계약 20% 검증, 500회 반복):
  - 월세: '같은 보증금일 때의 월세'를 예측 (보증금·월세 비율이 전환율 5.5%와 안 맞아서 환산월세 하나로는 틀림)
          월세 MAE 14.6 → 12.0만, 신규 원룸 10.7 → 8.9만
  - 전세: 전세금을 예측 (보증금이 곧 정답이라 피처에서 뺌). 환산 MAE 16.7 → 15.5만
  - 신규/갱신 피처: 갱신 계약(5% 상한)은 시세보다 싸다. 앱의 매물은 신규 계약으로 보고 예측한다.
비교·오차 범위는 둘 다 '환산 월세' = 월세 + 보증금 × 전환율/12 (만원) 단위.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from kkc.data import col, read_table

CONVERSION_RATE = 0.055  # 전월세 전환율(연). TODO: 한국부동산원 최신 값으로 교체

BASE = ["gu", "dong", "area_m2", "floor", "build_year", "contract_ym", "btype"]
CATEGORICAL = ["gu", "dong", "btype"]
BTYPES = ["단독다가구", "연립다세대", "오피스텔"]  # 서울시 전월세가 '건물용도' (아파트 제외)


def _renew(raw: pd.DataFrame):
    """'신규계약구분'(서울시) / '계약구분'(국토부) → 갱신 1, 신규 0, 모름 NaN. 컬럼이 없는 파일은 전부 NaN."""
    c = next((c for c in raw.columns if "계약구분" in c), None)
    return (raw[c] == "갱신").astype(float).where(raw[c].notna()) if c else np.nan


def load_rent(path) -> pd.DataFrame:
    """전월세 실거래 CSV → 학습용 표(서울만). 두 형식을 받는다:
    - 국토부 실거래가 공개시스템(rt.molit.go.kr): 시군구, 전용면적, 계약년월, 월세금 ...
    - 서울 열린데이터광장 '서울특별시 부동산 전월세가 정보': 자치구명, 법정동명, 임대면적, 계약일, 임대료 ...
      이 파일은 아파트가 섞여 있어서 자취방 시세에 맞게 아파트는 뺀다.
    전세(월세 0)도 환산월세로 같이 쓴다. 층·건축년도 빈 값(단독다가구는 층 없음)은 GBR이 그대로 처리."""
    raw = read_table(path, must="시군구")
    if "자치구명" in raw.columns:
        raw = raw[raw[col(raw, "건물용도")] != "아파트"]
        btype = raw[col(raw, "건물용도")]
        gu, dong = raw["자치구명"], raw["법정동명"]
        area, ym, rent = raw[col(raw, "임대면적")], raw[col(raw, "계약일")] // 100, raw[col(raw, "임대료")]
        seoul = pd.Series(True, index=raw.index)
    else:
        sgg = raw[col(raw, "시군구")].astype(str).str.split()  # "서울특별시 관악구 신림동"
        gu, dong, seoul = sgg.str[1], sgg.str[2], sgg.str[0].str.startswith("서울")
        btype = None  # 국토부 파일은 건물 유형별로 따로 받아서 컬럼 없음 → 결측
        area, ym, rent = raw[col(raw, "전용면적")], raw[col(raw, "계약년월")], raw[col(raw, "월세금")]
    df = pd.DataFrame({
        "gu": gu, "dong": dong, "area_m2": area, "floor": raw[col(raw, "층")],
        "build_year": raw[col(raw, "건축년도")], "contract_ym": ym,
        "deposit": raw[col(raw, "보증금")], "rent": rent, "btype": btype, "renew": _renew(raw),
    })
    return df[seoul].dropna(subset=["gu", "dong", "area_m2", "contract_ym", "deposit", "rent"]).reset_index(drop=True)


def region_rents(model, df: pd.DataFrame, area_m2: float = 20.0, by: tuple = ("gu",),
                 deposit: float = 1000) -> pd.Series:
    """지역별 '표준 원룸'(전용 area_m2, 보증금 deposit 월세 신규 계약, 최근 계약월, 그 지역의 층·건축년도,
    전체 최빈 건물용도) 예측 환산월세(만원). by=("gu",): 자치구별(동은 그 구의 대표 동), by=("gu", "dong"): 동별."""
    agg = {"floor": ("floor", "median"), "build_year": ("build_year", "median")}
    if "dong" not in by:
        agg["dong"] = ("dong", lambda s: s.mode()[0])
    rows = df.groupby(list(by)).agg(**agg).reset_index()
    # 건물용도는 구마다 다르게 두면 오피스텔 많은 구만 비싸 보여서, 전체에서 가장 흔한 용도 하나로 통일
    rows["btype"] = df.btype.mode()[0] if df.btype.notna().any() else None
    rows["area_m2"] = area_m2
    rows["contract_ym"] = df.contract_ym.max()
    rows["deposit"], rows["rent"] = deposit, 1  # rent > 0 = 월세 모델로 (값 자체는 안 씀)
    return pd.Series(model.predict(rows), index=rows.set_index(list(by)).index).round(1)


# shortcut: 방 개수 컬럼이 없어서 면적으로 구분(원룸 ≤ 33㎡=10평, 투룸 33~66㎡). 방 수 데이터가 생기면 그걸로.
ROOMS = {"원룸": "~33㎡", "투룸": "33~66㎡"}
ROOM_BINS = [0, 33, 66]


def region_deal_stats(df: pd.DataFrame, months: int = 12, by: tuple = ("gu",)) -> pd.DataFrame:
    """지역(by: 구 또는 구·동) × 방(원룸/투룸) × 계약(월세/전세)별 보증금·월세 통계(만원), 최근 months개월 실제 계약.
    예측값이 아니라 실제 계약 통계라서 화면에 '보통 이 정도'로 보여주기 좋다."""
    since = int((pd.Period(str(int(df.contract_ym.max())), "M") - (months - 1)).strftime("%Y%m"))
    d = df[df.contract_ym >= since].assign(
        room=lambda x: pd.cut(x.area_m2, ROOM_BINS, labels=list(ROOMS)),
        kind=lambda x: x.rent.gt(0).map({True: "월세", False: "전세"})).dropna(subset=["room"])
    # 보증금은 1000만·500만 같은 딱 떨어지는 값에 몰려서 중앙값이 거의 모든 구에서 1000이 된다 → 가운데 50% 범위도 같이.
    # nearest: 6,793만 같은 보간값 대신 실제 계약에 있는 값으로
    q = lambda p: (lambda s: s.quantile(p, interpolation="nearest"))  # noqa: E731
    return d.groupby([*by, "room", "kind"], observed=True).agg(
        deposit_med=("deposit", "median"), rent_med=("rent", "median"), deals=("rent", "size"),
        deposit_lo=("deposit", q(0.25)), deposit_hi=("deposit", q(0.75)))


def converted_rent(deposit_manwon: pd.Series, rent_manwon: pd.Series) -> pd.Series:
    return rent_manwon + deposit_manwon * CONVERSION_RATE / 12


class RentModel:
    """월세 모델(같은 보증금일 때 월세) + 전세 모델(전세금). predict → 환산월세(만원).
    rent > 0 이면 월세, 0 이면 전세. 입력에 renew가 없으면 신규 계약(0)으로 본다 (앱의 매물 = 지금 나온 신규 매물)."""

    def __init__(self, seed: int = 42):
        self.seed, self.models, self.top = seed, {}, set()

    def _X(self, df: pd.DataFrame, kind: str) -> pd.DataFrame:
        X = df.reindex(columns=BASE).assign(renew=df["renew"] if "renew" in df else 0.0)
        if kind == "월세":
            X["log_dep"] = np.log1p(df.deposit)
        # HGB 범주 최대 255개라 거래 많은 동 255곳만 쓰고 나머지는 결측(=구 정보로 예측). 예측 때 모르는 동도 결측.
        X["dong"] = X.dong.where(X.dong.isin(self.top))
        for c in CATEGORICAL:
            X[c] = X[c].astype("category")
        return X

    def fit(self, df: pd.DataFrame) -> "RentModel":
        self.top = set(df.dong.value_counts().index[:255])
        for kind, d in _by_kind(df):
            if len(d) < 10:  # 이 계약 종류 거래가 없으면 그 모델은 없음 → 예측 NaN
                continue
            # 서울시 전월세가 64만 건, 최근 3개월 검증: 기본 설정 MAE 16.9 → 이 설정 15.8만원 (2026-11-18 실험)
            m = HistGradientBoostingRegressor(categorical_features="from_dtype", random_state=self.seed,
                                              max_iter=2000, max_leaf_nodes=127)
            self.models[kind] = m.fit(self._X(d, kind), d.rent if kind == "월세" else d.deposit)
        return self

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        out = pd.Series(np.nan, index=df.index)
        for kind, d in _by_kind(df):
            if kind in self.models and len(d):
                p = self.models[kind].predict(self._X(d, kind))
                out[d.index] = converted_rent(d.deposit, p) if kind == "월세" else converted_rent(p, 0)
        return out.to_numpy()


def _by_kind(df: pd.DataFrame):
    m = df.rent > 0
    return [("월세", df[m]), ("전세", df[~m])]


def error_band(df: pd.DataFrame, residual: pd.Series, lo: float = 0.1, hi: float = 0.9) -> dict:
    """검증 오차(실제 - 예측)의 하위·상위 분위수를 계약(월세/전세)×방(원룸/투룸)별로. 키 "월세 원룸" 등 + "전체".
    오차 크기가 방마다 크게 달라서(원룸 MAE ≈10만, 투룸 ≈18만) 하나의 기준으로 '싸다/비싸다'를 정하면 안 된다."""
    q = lambda s: (round(float(s.quantile(lo)), 1), round(float(s.quantile(hi)), 1))  # noqa: E731
    res = pd.Series(residual.values, index=df.index)
    kind = df.rent.gt(0).map({True: "월세", False: "전세"})
    room = pd.cut(df.area_m2, ROOM_BINS, labels=list(ROOMS))
    band = {f"{k} {r}": q(s) for (k, r), s in res.groupby([kind, room], observed=True)}
    band["전체"] = q(res)
    return band


def band_for(band: dict, rent: float, area_m2: float, fallback: float = 0.0) -> tuple[float, float]:
    """매물에 맞는 오차 범위. 방 구분 밖(66㎡ 초과)이면 '전체', 밴드가 없는 예전 빌드면 ±fallback(MAE)."""
    room = next((r for r, top in zip(ROOMS, ROOM_BINS[1:]) if area_m2 <= top), None)
    key = f"{'월세' if rent > 0 else '전세'} {room}"
    return tuple(band.get(key) or band.get("전체") or (-fallback, fallback))


def train(df: pd.DataFrame, seed: int = 42):
    """df: BASE + deposit, rent (+ renew) 컬럼. 반환: (RentModel, 검증 MAE[환산 만원], 오차 범위 error_band).
    검증 = 계약월이 가장 최근인 20% (앱은 '지금 시세'를 묻기 때문. 무작위 분할은 같은 건물 반복 계약이
    양쪽에 들어가 MAE가 부풀려짐). 검증 후 전체 데이터로 다시 학습해서 반환."""
    df = df.sort_values("contract_ym", kind="stable").reset_index(drop=True)
    y = converted_rent(df["deposit"], df["rent"])
    cut = int(len(df) * 0.8)
    res = y.iloc[cut:] - RentModel(seed).fit(df.iloc[:cut]).predict(df.iloc[cut:])
    return RentModel(seed).fit(df), float(res.abs().mean()), error_band(df.iloc[cut:], res)


def price_gap(model, listing: pd.DataFrame) -> pd.Series:
    """매물 환산월세 - 예측 시세(만원). 음수면 시세보다 싸다.
    월세 매물은 '같은 보증금일 때 시세 월세'와의 차이 = 월세 차이, 전세 매물은 전세금 차이를 환산한 값."""
    return converted_rent(listing["deposit"], listing["rent"]) - model.predict(listing)
