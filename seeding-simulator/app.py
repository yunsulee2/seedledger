#!/usr/bin/env python3
"""메디테라피 인플루언서 시딩 시뮬레이터 서버.

실제 SeedLedger 엔진(표현 안전검사 · 근거 검증 · 무작위 봉인 · 예산 배분 · 통계 판정)을
그대로 import 해서 호출하고, 시딩 발송 이후의 성과 데이터만 가상으로 생성한다.
즉 게이트/배정/예산/판정 숫자는 전부 엔진 계산이고, 조회수·주문 시계열만 시뮬레이션이다.

실행:  python3 app.py   →  http://localhost:8787
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sys
import webbrowser
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import os

HERE = Path(__file__).resolve().parent
_BUNDLED_ENGINE = HERE.parent / "plugin" / "src"
_DEFAULT_ENGINE = _BUNDLED_ENGINE if _BUNDLED_ENGINE.is_dir() else Path(
    "/Users/junholee/Claude/Projects/AX인재전쟁/메디테라피6/src")
ENGINE_SRC = Path(os.environ.get("SEEDLEDGER_SRC", _DEFAULT_ENGINE))
if not ENGINE_SRC.is_dir():
    raise SystemExit(f"SeedLedger 엔진 경로를 찾을 수 없습니다: {ENGINE_SRC}")
sys.path.insert(0, str(ENGINE_SRC))

from server.core import (  # noqa: E402  (엔진 경로 주입 후 import)
    POLICY_PATH,
    ValidationError,
    analyze_outcome,
    compliance,
    parse_dt,
    run_decision,
    sample_size,
)

PORT = 8787
SIM_SEED = 20260718

# 실데이터: 메디테라피 공식몰 판매가 (2026-07-18 확인, 정가 39,800원)
# https://m.meditherapy.co.kr/product/detail.html?product_no=2148
PRODUCT_PRICE = 26900
REPURCHASE_COHORT_DAY = 45  # 스킨케어 사용 주기(4~8주) 반영한 재구매 판정 시점

# 창작자별 전용 쿠폰코드 — 주문을 창작자 단위로 귀속시키는 채널 (추적링크 UTM과 동일 역할)
COUPON = {
    "demo_creator_01": "MEDI-SURIN",
    "demo_creator_02": "MEDI-JIA",
    "demo_creator_03": "MEDI-HARAM",
    "demo_creator_04": "MEDI-DOYUN",
    "demo_creator_05": "MEDI-SEEUN",
}

# ---------------------------------------------------------------- 실측 데이터 (매출가설의 기준선)

_BUNDLED_DATA = HERE.parent / "data" / "real"
REAL_DIR = _BUNDLED_DATA if _BUNDLED_DATA.is_dir() else Path("/Users/junholee/AX본선_0718/data/real")
SUMMARY_PATH = REAL_DIR / "cosmetics_2019-Dec_summary.json"
INFLUENCER_CSV = REAL_DIR / "beauty_influencers.csv"
REAL = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))

CONVERSION = REAL["visitor_to_buyer_conversion"]      # 방문→구매 0.0692 (실측)
REPURCHASE = REAL["repeat_buyer_within_month"]        # 월내 재구매 0.0869 (실측)
AOV_USD = REAL["avg_order_value_usd"]                 # 평균 주문액 $37.3 (실측)

# 표기용 상수 (가정 아님 '교체 대상'으로 화면에 명시): 환율·배송비·마진율
FX_KRW_PER_USD = 1380
AOV_KRW = int(AOV_USD * FX_KRW_PER_USD)
SHIPPING_COST = 3500
MARGIN_RATE = 0.6                                     # 화장품 통상 공헌마진 — 이관 시 실원가로 교체
SEEDING_COST = PRODUCT_PRICE + SHIPPING_COST          # 무상 시딩 1건 직접원가 = 제품 1개 + 배송
MARGIN_PER_ORDER = int(AOV_KRW * MARGIN_RATE)
BEP_ORDERS = SEEDING_COST / MARGIN_PER_ORDER          # 손익분기 주문 수 / 크리에이터

# 유일한 가정: 콘텐츠 → 상점 클릭률 (실측 불가 구간이므로 3개 시나리오로 못박음)
CTR_SCENARIOS = [("보수", 0.01), ("기준", 0.015), ("낙관", 0.03)]
CTR_BASE = 0.015

# 후보 팔로워 수 (가상 데모 후보의 표시값 — follower_band 20k~80k 안에서 고정)
FOLLOWERS = {
    "demo_creator_01": 45000, "demo_creator_02": 61000, "demo_creator_03": 33000,
    "demo_creator_04": 72000, "demo_creator_05": 38000, "demo_creator_06": 52000,
    "demo_creator_07": 41000, "demo_creator_08": 55000,
}


def load_influencer_benchmark() -> dict:
    """실측 인플루언서 CSV — 대형 계정의 참여율 기준선."""
    rows = []
    lines = INFLUENCER_CSV.read_text(encoding="utf-8").strip().splitlines()
    header = lines[0].split(",")
    fi, ei = header.index("followers"), header.index("engagement_rate")
    for line in lines[1:]:
        parts = line.split(",")
        try:
            rows.append({"followers": int(parts[fi]), "engagement_rate": float(parts[ei])})
        except (ValueError, IndexError):
            continue
    rates = sorted(r["engagement_rate"] for r in rows)
    n = len(rates)
    median = rates[n // 2] if n % 2 else (rates[n // 2 - 1] + rates[n // 2]) / 2
    return {
        "count": n,
        "median_engagement": median,
        "avg_followers": sum(r["followers"] for r in rows) // max(n, 1),
        "sha256": hashlib.sha256(INFLUENCER_CSV.read_bytes()).hexdigest(),
    }


INFLUENCER_BENCH = load_influencer_benchmark()


def candidate_funnel(cid: str) -> dict:
    """후보별 예상 매출 깔때기 — 클릭률만 가정, 나머지는 실측치."""
    sig = INPUT_BY_ID[cid]["signals"]
    followers = FOLLOWERS[cid]
    reach = int(followers * sig["median_engagement_rate"])  # 실질도달 = 팔로워 × 실참여율
    scenarios = {}
    for name, ctr in CTR_SCENARIOS:
        clicks = reach * ctr
        orders_first = clicks * CONVERSION
        orders_total = orders_first * (1 + REPURCHASE)
        scenarios[name] = {
            "ctr": ctr,
            "clicks": round(clicks, 1),
            "orders": round(orders_total, 2),
            "revenue_krw": int(orders_total * AOV_KRW),
            "bep_multiple": round(orders_total / BEP_ORDERS, 2),
        }
    return {"followers": followers, "engagement_rate": sig["median_engagement_rate"],
            "reach": reach, "scenarios": scenarios}


def build_hypothesis() -> dict:
    funnels = {cid: candidate_funnel(cid) for cid in FOLLOWERS}
    return {
        "funnels": funnels,
        "baseline": {
            "conversion": CONVERSION,
            "repurchase": REPURCHASE,
            "aov_usd": AOV_USD,
            "aov_krw": AOV_KRW,
            "total_events": REAL["total_events"],
            "unique_users": REAL["unique_users"],
            "unique_buyers": REAL["unique_buyers"],
            "purchase_events": REAL["events_by_type"]["purchase"],
            "source_desc": REAL["source_desc"],
            "source_url": REAL["source_url"],
            "sha256": REAL["file_sha256"],
        },
        "influencer_bench": INFLUENCER_BENCH,
        "constants": {
            "fx": FX_KRW_PER_USD, "shipping": SHIPPING_COST, "margin_rate": MARGIN_RATE,
            "seeding_cost": SEEDING_COST, "margin_per_order": MARGIN_PER_ORDER,
            "bep_orders": round(BEP_ORDERS, 2), "ctr_base": CTR_BASE,
        },
    }
DEMO_INPUT = json.loads((ENGINE_SRC / "data/demo_input.json").read_text(encoding="utf-8"))
# 심사 Q&A 확인: 메디테라피 평가 리듬은 1주 — 측정 창을 D+7로 조정 (재구매는 D+45 코호트로 분리)
DEMO_INPUT["campaign"]["attribution_window_days"] = 7
POLICY = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
AS_OF = parse_dt(DEMO_INPUT["as_of"], "as_of")
WINDOW_DAYS = DEMO_INPUT["campaign"]["attribution_window_days"]

INPUT_BY_ID = {c["creator"]["stable_creator_id"]: c for c in DEMO_INPUT["candidates"]}
HYPOTHESIS = build_hypothesis()

# 실험 설계 MDE를 매출가설에 정렬: 대조군 자연 전환(8%) 대비, 보수 시나리오 기대주문의
# 포아송 전환확률 효과 절반만 실현돼도 검출되도록. 엔진 sample_size가 이 값으로 필요 표본을 계산한다.
_LAM_CONSERVATIVE = sum(
    f["scenarios"]["보수"]["orders"] for f in HYPOTHESIS["funnels"].values()
) / len(HYPOTHESIS["funnels"])
_P_TREAT = 1 - math.exp(-_LAM_CONSERVATIVE)
DEMO_INPUT["campaign"]["experiment"]["minimum_detectable_lift_absolute"] = round(
    (_P_TREAT - DEMO_INPUT["campaign"]["experiment"]["baseline_event_rate"]) / 2, 2)

# 엔진 결정은 결정적(demo 모드)이므로 기동 시 1회 계산해 두고, 단계별로 공개 범위만 제어한다.
DECISION = run_decision(DEMO_INPUT)
PLAN = DECISION["experiment_plan"]


def build_ops_plan() -> dict:
    """실운영 규모 (심사 Q&A 확인: 월 180~200명, 주 단위 배치) 기준 검정력 계산."""
    exp = DEMO_INPUT["campaign"]["experiment"]
    baseline = exp["baseline_event_rate"]
    mde = exp["minimum_detectable_lift_absolute"]
    required = PLAN["required_units_per_arm_approximation"]  # 엔진 sample_size 계산값 그대로
    assert required == sample_size(exp)
    holdout = DEMO_INPUT["campaign"]["holdout_fraction"]
    weekly_lo, weekly_hi = 45, 50
    weekly_control = int(weekly_lo * holdout)
    weeks_to_power = math.ceil(required / weekly_control)
    return {
        "monthly": "180~200", "weekly": f"{weekly_lo}~{weekly_hi}",
        "holdout": holdout,
        "weekly_treatment": f"{weekly_lo - int(weekly_lo*holdout)}~{weekly_hi - int(weekly_hi*holdout)}",
        "weekly_control": f"{int(weekly_lo*holdout)}~{int(weekly_hi*holdout)}",
        "baseline": baseline, "p_treat_conservative": round(_P_TREAT, 2), "mde": mde,
        "required_per_arm": required, "weeks_to_power": weeks_to_power,
        "monthly_control": f"{int(180*holdout)}~{int(200*holdout)}",
    }


OPS_PLAN = build_ops_plan()

# 시연용 표시 이름(가상). 결정 로직에는 전혀 쓰이지 않는 presentation-only 값.
DISPLAY = {
    "demo_creator_01": ("수린 스킨다이어리", "@surin.skindiary"),
    "demo_creator_02": ("글로우무드 지아", "@glowmood_jia"),
    "demo_creator_03": ("민감피부연구소 하람", "@haram.sensitive"),
    "demo_creator_04": ("뷰티로그 도윤", "@doyun_beautylog"),
    "demo_creator_05": ("새벽루틴 세은", "@dawn_routine_seeun"),
    "demo_creator_06": ("피부일기 무해", "@muhae_skindiary"),
    "demo_creator_07": ("레티놀덕후 리안", "@rian_retinol"),
    "demo_creator_08": ("데일리글로우 서진", "@seojin_dailyglow"),
}

GATE_LABEL = {
    "ELIGIBLE": "통과",
    "HOLD_EVIDENCE": "보류",
    "BLOCK_COMPLIANCE": "제외",
}

FAILURE_KOREAN = {
    "BLOCKED_EXPRESSION:MEDICAL_TREATMENT": "의료적 표현(치료·완치) 감지 — 화장품 광고 금지 표현(식약처 지침)",
    "BLOCKED_EXPRESSION:GUARANTEED_EFFECT": "효과 보증 표현(100%·무조건) 감지 — 금지 표현",
    "BLOCKED_EXPRESSION:UNSUBSTANTIATED_SUPERLATIVE": "근거 없는 최상급 표현 감지 — 금지 표현",
    "MISSING_PROMINENT_ECONOMIC_RELATIONSHIP_DISCLOSURE": "광고·협찬 표시가 캡션 첫 120자 안에 없음(공정위 지침)",
    "NEGATED_OR_CONTRADICTORY_DISCLOSURE": "'내돈내산' 등 광고 표시를 부정하는 문구 감지",
    "UNAPPROVED_OR_UNSUPPORTED_PRODUCT_CLAIM": "승인되지 않은 제품 문구 사용",
    "MISSING_VALID_EVIDENCE:audience_fit": "타깃 적합도 근거 파일 검증 실패",
    "MISSING_VALID_EVIDENCE:median_views": "조회수 근거 파일 검증 실패 — 지표를 증명할 수 없어 보류",
    "MISSING_VALID_EVIDENCE:median_engagement_rate": "참여율 근거 파일 검증 실패",
    "MISSING_VALID_EVIDENCE:prior_experiments": "과거 실험 이력 근거 파일 검증 실패",
}


def korean_reasons(codes: list[str]) -> list[str]:
    return [FAILURE_KOREAN.get(c, c) for c in codes]


def flagged_terms(text: str) -> list[dict]:
    """정책의 금지 표현 패턴이 실제로 매칭된 문자열을 찾아 하이라이트용으로 반환."""
    found = []
    for rule in POLICY["blocked_expressions"]:
        m = re.search(rule["pattern"], text, re.I)
        if m:
            found.append({"code": rule["code"], "text": m.group(0)})
    return found


# ---------------------------------------------------------------- 시뮬레이션


def build_timeline() -> dict:
    """발송 이후 14일간의 가상 성과 시계열. 고정 시드로 항상 같은 결과.

    주문 수는 매출가설의 깔때기(실질도달 × 기준 클릭률 1.5% × 실측 구매전환 6.92%)를
    그대로 따르고 ±25% 노이즈만 얹는다. 재구매는 D+45 코호트로 분리(14일 창에서 제외).
    """
    rng = random.Random(SIM_SEED)
    # 대조군 자연 발생 주문: 첫 번째 대조군 1명에게 D+5 주문 1건 —
    # "대조군이 없었다면 이것도 시딩 성과로 오인했을 것"을 보여주는 장치
    controls = sorted(cid for cid, arm in PLAN["assignment"].items() if arm == "WAITLIST_CONTROL")
    organic_orders = {cid: ({5: 1} if i == 0 else {}) for i, cid in enumerate(controls)}
    timeline = {}
    for cid in sorted(PLAN["assignment"]):
        arm = PLAN["assignment"][cid]
        sig = INPUT_BY_ID[cid]["signals"]
        daily = []
        post_day = None
        if arm == "SEED_NOW":
            post_day = rng.randint(2, 4)
            total_views = int(sig["median_views"] * rng.uniform(1.05, 1.45))
            share = [0.5, 0.22, 0.12, 0.07, 0.05, 0.04]
            views_by_day = {}
            for i, s in enumerate(share):
                d = post_day + i
                if d <= WINDOW_DAYS:
                    views_by_day[d] = int(total_views * s)
            expected_first = HYPOTHESIS["funnels"][cid]["reach"] * CTR_BASE * CONVERSION
            target = max(1, round(expected_first * rng.uniform(0.75, 1.25)))
            order_days = rng.choices(sorted(views_by_day), weights=[views_by_day[d] for d in sorted(views_by_day)], k=target)
            orders_by_day = {d: order_days.count(d) for d in set(order_days)}
            for d in range(1, WINDOW_DAYS + 1):
                daily.append({"day": d, "views": views_by_day.get(d, 0), "orders": orders_by_day.get(d, 0)})
        else:
            for d in range(1, WINDOW_DAYS + 1):
                o = organic_orders.get(cid, {}).get(d, 0)
                daily.append({"day": d, "views": 0, "orders": o})
        timeline[cid] = {"arm": arm, "post_day": post_day, "delivery_day": 1, "daily": daily}
    return timeline


# ---------------------------------------------------------------- 상태


def fresh_state() -> dict:
    return {"stage": "candidates", "day": 0, "timeline": None, "analysis": None,
            "outcome": None, "events": []}


STATE = fresh_state()
STAGE_ORDER = ["candidates", "safety", "committed", "sent", "analyzed"]


def stage_at_least(stage: str) -> bool:
    return STAGE_ORDER.index(STATE["stage"]) >= STAGE_ORDER.index(stage)


def sim_now_iso() -> str:
    return (AS_OF + timedelta(days=STATE["day"])).isoformat()


def add_event(event_type: str, note: str, digest: str) -> None:
    STATE["events"].append({
        "seq": len(STATE["events"]) + 1,
        "type": event_type,
        "at": sim_now_iso(),
        "digest": digest,
        "note": note,
    })


# ---------------------------------------------------------------- 뷰 조립


def candidate_view(row: dict) -> dict:
    cid = row["stable_creator_id"]
    name, handle = DISPLAY[cid]
    sig = INPUT_BY_ID[cid]["signals"]
    proposal = INPUT_BY_ID[cid]["proposal"]
    view = {
        "id": cid,
        "name": name,
        "handle": handle,
        "platform": row["creator"]["platform"],
        "follower_band": row["creator"]["follower_band"],
        "signals": sig,
        "budget_cap": row["budget_cap"],
        "caption": proposal["draft_caption"],
    }
    if stage_at_least("safety"):
        codes = row["compliance_failures"] + row["evidence_failures"]
        view.update({
            "gate": row["gate"],
            "gate_label": GATE_LABEL[row["gate"]],
            "reasons": korean_reasons(codes),
            "flagged": flagged_terms(f"{proposal['hook_text']} {proposal['draft_caption']}"),
            "priority": (row["priority"] or {}).get("score"),
            "priority_components": (row["priority"] or {}).get("components"),
        })
    if stage_at_least("committed") and row["gate"] == "ELIGIBLE":
        view.update({
            "assignment": row["assignment"],
            "allocated_budget": row["allocated_budget"],
            "coupon": COUPON.get(cid) if row["assignment"] == "SEED_NOW" else None,
        })
    if stage_at_least("sent") and STATE["timeline"] and cid in STATE["timeline"]:
        t = STATE["timeline"][cid]
        upto = [x for x in t["daily"] if x["day"] <= STATE["day"]]
        cum_orders = sum(x["orders"] for x in upto)
        cum_views = sum(x["views"] for x in upto)
        if t["arm"] == "SEED_NOW":
            if STATE["day"] < t["delivery_day"]:
                status = "발송됨"
            elif t["post_day"] is None or STATE["day"] < t["post_day"]:
                status = "배송 완료 · 게시 대기"
            else:
                status = f"콘텐츠 게시 (D+{t['post_day']})"
        else:
            status = "발송 안 함 (대기 대조군)"
        view["track"] = {
            "status": status,
            "post_day": t["post_day"],
            "cum_views": cum_views,
            "cum_orders": cum_orders,
            "cum_revenue": cum_orders * PRODUCT_PRICE,
            "coupon": COUPON.get(cid) if t["arm"] == "SEED_NOW" else None,
            "converted": cum_orders > 0,
            "daily": upto,
        }
    return view


def build_view() -> dict:
    c = DEMO_INPUT["campaign"]
    view = {
        "stage": STATE["stage"],
        "day": STATE["day"],
        "window_days": WINDOW_DAYS,
        "as_of": DEMO_INPUT["as_of"],
        "sim_now": sim_now_iso(),
        "campaign": {
            "product_name": c["product_name"],
            "total_budget": c["total_budget"],
            "primary_metric": c["primary_metric"],
            "window_days": WINDOW_DAYS,
            "holdout_fraction": c["holdout_fraction"],
            "minimum_cell_budget": c["minimum_cell_budget"],
            "max_creator_share": c["max_creator_share"],
        },
        "policy": {
            "markers": POLICY["disclosure"]["accepted_markers"],
            "limit": POLICY["disclosure"]["must_appear_within_first_characters"],
            "blocked": [{"code": r["code"], "pattern": r["pattern"]} for r in POLICY["blocked_expressions"]],
        },
        "candidates": [candidate_view(r) for r in DECISION["candidates"]],
        "hypothesis": HYPOTHESIS,
        "ops": OPS_PLAN,
        "events": STATE["events"],
    }
    if stage_at_least("safety"):
        view["safety_summary"] = {
            "eligible": DECISION["summary"]["eligible_count"],
            "hold": DECISION["summary"]["held_evidence_count"],
            "block": DECISION["summary"]["blocked_compliance_count"],
        }
    if stage_at_least("committed"):
        ns = DECISION["randomization_proof"]["randomization_namespace"]
        view["commit"] = {
            "decision_id": DECISION["decision_id"],
            "namespace_id": ns["randomization_namespace_id"],
            "seed_digest": PLAN["canonical_seed_digest"],
            "input_digest": DECISION["input_digest"],
            "experiment_id": PLAN["experiment_id"],
            "allocated_total": DECISION["summary"]["allocated_budget"],
            "treatment_n": PLAN["available_treatment_units"],
            "control_n": PLAN["available_control_units"],
            "required_per_arm": PLAN["required_units_per_arm_approximation"],
            "power_status": PLAN["power_status"],
            "window_start": PLAN["window_start"],
            "window_end": PLAN["window_end"],
            "alpha": PLAN["alpha"],
            "power": PLAN["power"],
        }
    if stage_at_least("sent") and STATE["timeline"]:
        days = list(range(1, STATE["day"] + 1))
        treat_cum, control_cum = [], []
        t_run = c_run = 0
        for d in days:
            for cid, t in STATE["timeline"].items():
                o = t["daily"][d - 1]["orders"]
                if t["arm"] == "SEED_NOW":
                    t_run += o
                else:
                    c_run += o
            treat_cum.append(t_run)
            control_cum.append(c_run)
        view["series"] = {
            "days": days,
            "treatment_cum_orders": treat_cum,
            "control_cum_orders": control_cum,
            "treatment_cum_revenue": [x * PRODUCT_PRICE for x in treat_cum],
            "control_cum_revenue": [x * PRODUCT_PRICE for x in control_cum],
            "post_days": {cid: t["post_day"] for cid, t in STATE["timeline"].items() if t["post_day"]},
        }
        view["totals"] = {
            "treatment_orders": t_run,
            "control_orders": c_run,
            "treatment_revenue": t_run * PRODUCT_PRICE,
            "control_revenue": c_run * PRODUCT_PRICE,
            "incremental_revenue": (t_run - c_run) * PRODUCT_PRICE,
            "seeded_views": sum(x["views"] for t in STATE["timeline"].values() for x in t["daily"] if x["day"] <= STATE["day"]),
            "converted_creators": sum(
                1 for t in STATE["timeline"].values()
                if sum(x["orders"] for x in t["daily"] if x["day"] <= STATE["day"]) > 0
            ),
        }
        view["totals"]["hypothesis_expected_orders"] = round(sum(
            HYPOTHESIS["funnels"][cid]["reach"] * CTR_BASE * CONVERSION
            for cid, t in STATE["timeline"].items() if t["arm"] == "SEED_NOW"), 1)
        view["revenue_model"] = {
            "unit_price": PRODUCT_PRICE,
            "price_source": "메디테라피 공식몰 판매가 (정가 39,800원)",
            "repurchase_cohort_day": REPURCHASE_COHORT_DAY,
        }
    if STATE["analysis"]:
        view["analysis"] = STATE["analysis"]
        view["outcome"] = STATE["outcome"]
    return view


# ---------------------------------------------------------------- 액션


def do_action(payload: dict) -> dict:
    action = payload.get("action")
    global STATE
    if action == "reset":
        STATE = fresh_state()
    elif action == "safety" and STATE["stage"] == "candidates":
        STATE["stage"] = "safety"
        add_event("GATE_CHECK", "표현·근거 안전검사 실행 (배정·예산 계산 전 게이트)", DECISION["input_digest"])
    elif action == "commit" and STATE["stage"] == "safety":
        STATE["stage"] = "committed"
        add_event("RANDOMIZATION_COMMIT", "실험 묶음 봉인 — 서버 난수로 시딩군/대조군 확정", PLAN["canonical_seed_digest"])
        add_event("DECISION", "예산 동시 배분(최대잔여법) 및 실험 계획 사전등록", DECISION["decision_id"])
    elif action == "send" and STATE["stage"] == "committed":
        STATE["stage"] = "sent"
        STATE["timeline"] = build_timeline()
        add_event("SEED_DISPATCH", "시딩군 3명에게 제품 발송 — 대조군 2명은 의도적으로 보류", DECISION["decision_id"])
    elif action == "advance" and STATE["stage"] == "sent":
        days = int(payload.get("days", 1))
        STATE["day"] = min(WINDOW_DAYS, STATE["day"] + max(1, days))
    elif action == "analyze" and STATE["stage"] == "sent" and STATE["day"] >= WINDOW_DAYS:
        run_analysis()
        STATE["stage"] = "analyzed"
    else:
        return {"error": f"현재 단계({STATE['stage']}, D+{STATE['day']})에서 허용되지 않는 액션: {action}"}
    return build_view()


def run_analysis() -> None:
    """시뮬레이션 결과를 실측 파일로 저장·지문 생성 후, 실제 엔진 analyze_outcome에 결박."""
    arms = {"treatment": {"unit_ids": [], "events": 0}, "control": {"unit_ids": [], "events": 0}}
    per_creator = {}
    for cid, t in sorted(STATE["timeline"].items()):
        orders = sum(x["orders"] for x in t["daily"])
        arm = "treatment" if t["arm"] == "SEED_NOW" else "control"
        arms[arm]["unit_ids"].append(cid)
        if orders > 0:
            arms[arm]["events"] += 1
        per_creator[cid] = {
            "arm": t["arm"], "orders": orders, "post_day": t["post_day"],
            "attributed_revenue_krw": orders * PRODUCT_PRICE,
            "attribution_channel": COUPON.get(cid) if t["arm"] == "SEED_NOW" else "organic_baseline",
        }
    export = {
        "experiment_id": PLAN["experiment_id"],
        "metric": DEMO_INPUT["campaign"]["primary_metric"],
        "window_days": WINDOW_DAYS,
        "simulated": True,
        "per_creator": per_creator,
    }
    out_dir = HERE / "sim_out"
    out_dir.mkdir(exist_ok=True)
    export_path = out_dir / "attribution_export.json"
    export_path.write_text(json.dumps(export, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
    sha = hashlib.sha256(export_path.read_bytes()).hexdigest()
    outcome = {
        "decision_id": DECISION["decision_id"],
        "experiment_id": PLAN["experiment_id"],
        "measured_at": (AS_OF + timedelta(days=WINDOW_DAYS)).isoformat(),
        "metric_name": DEMO_INPUT["campaign"]["primary_metric"],
        "measurement_source_uri": f"file://{export_path}",
        "measurement_source_sha256": sha,
        "final": True,
        "arms": arms,
    }
    STATE["analysis"] = analyze_outcome(outcome, PLAN)
    STATE["outcome"] = outcome
    add_event("OUTCOME", "측정 기간 종료 — 최종 결과 1회 기록 및 사전등록 분석", sha)


def check_caption(payload: dict) -> dict:
    """라이브 표현 검사기: 실제 엔진 compliance() 함수를 그대로 호출."""
    caption = str(payload.get("caption", "")).strip()
    if not caption:
        return {"error": "캡션을 입력하세요."}
    # 광고 표시 문구를 캡션 앞부분에서 자동 인식 (없으면 엔진이 '표시 누락'으로 차단)
    limit = POLICY["disclosure"]["must_appear_within_first_characters"]
    prefix = caption[:limit]
    disclosure = next((m for m in POLICY["disclosure"]["accepted_markers"] if m in prefix), "-")
    candidate = {"proposal": {
        "hook_id": "live", "hook_text": caption[:40] or "live", "claim_id": "live",
        "draft_caption": caption, "commercial_relationship": "gifted",
        "disclosure_text": disclosure,
    }}
    failures = compliance(candidate, {"ready": True})
    return {
        "pass": not failures,
        "failures": failures,
        "reasons": korean_reasons(failures),
        "flagged": flagged_terms(caption),
    }


# ---------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:  # noqa: N802
        if self.path in {"/", "/index.html"}:
            body = (HERE / "static/index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/state":
            self._json(build_view())
        else:
            self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        payload = self._read_body()
        try:
            if self.path == "/api/action":
                self._json(do_action(payload))
            elif self.path == "/api/caption":
                self._json(check_caption(payload))
            else:
                self.send_error(404)
        except ValidationError as exc:
            self._json({"error": "VALIDATION_FAILED", "details": exc.errors}, 422)

    def log_message(self, *args) -> None:  # 데모 중 콘솔 소음 제거
        pass


def main() -> None:
    # 호스팅(예: Render)에서는 PORT 환경변수가 주입된다 → 0.0.0.0 바인딩, 브라우저 자동 열기 생략.
    # 로컬 실행은 기존과 동일하게 127.0.0.1:8787 + 브라우저 자동 오픈.
    hosted = bool(os.environ.get("PORT"))
    host = "0.0.0.0" if hosted else "127.0.0.1"
    port = int(os.environ.get("PORT", PORT))
    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://localhost:{port}"
    print(f"메디테라피 시딩 시뮬레이터 실행 중: {url}  (중지: Ctrl+C)")
    if not hosted:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    server.serve_forever()


if __name__ == "__main__":
    main()
