---
name: evidence-first-seeding
description: 메디테라피 인플루언서 후보 CSV를 stable creator와 실제 source file·SHA-256에 결박하고, 제품 문구·승인자·도메인은 trusted registry에서만 불러오며, append-only COMMIT 뒤 서버 entropy 대기군과 순서 불변 예산을 공개해 최종 결과를 다음 결정에 반영하는 워크플로. 시딩 집행, 후보 비교, 예산 배분, 증분성 검증, 결과 기록 요청에 사용한다.
---

# Evidence-First Seeding v3

## 필수 판단 계약

1. production 입력의 누락값을 추측하거나 합성하지 않는다.
2. 제품 문구·digest·`approved_at/by`·official domain·snapshot SHA와 canonical `primary_metric`은 caller 입력을 신뢰하지 않고 trusted product registry에서만 읽는다. 공백·대소문자·별칭도 정확한 허용값과 다르면 거절한다.
3. 각 creator 신호는 `stable_creator_id`, 정확한 field/value, allowed root 안의 실제 file, 실제 SHA-256, `captured_at`에 결박한다.
4. 광고관계·제품 표현 gate를 priority보다 먼저 실행한다.
5. `BLOCK_COMPLIANCE`와 `HOLD_EVIDENCE`에는 priority·assignment·budget을 주지 않는다.
6. `decision_priority_not_incrementality`를 매출 예측이나 증분성으로 부르지 않는다.
7. production preview와 `persist=false`에서는 assignment·budget·experiment plan을 노출하지 않는다.
8. `product_id + primary_metric + stable creator cohort + 측정 window`를 randomization namespace로 고정한다. campaign ID·objective·source label·candidate 표시명 같은 presentation-only metadata는 semantic fingerprint에서 제외한다.
9. COMMIT 전에 treatment 수·최소 셀 예산·최대 지분·가장 낮은 `k`개 유효 cap으로 가능한 모든 treatment 조합의 예산 가능성을 증명한다. 불가능하면 event·entropy 없이 `STOP_INFEASIBLE`로 끝내고, 수정된 입력이 첫 COMMIT을 받을 수 있게 한다.
10. active product/metric lifecycle에는 `RANDOMIZATION_COMMIT`과 server entropy를 한 번만 만든다. 같은 namespace·같은 결정 입력·유효한 append-only chain이면 persisted decision을 replay하고, 예산·신호·후보군 등 실질 입력이 다르면 fail-closed conflict로 처리한다. COMMIT 뒤 예기치 않은 infeasible도 새 entropy를 만들지 않는다.
11. 새 실험은 이전 final outcome이 append되어 lifecycle이 닫힌 후, 이전 outcome/window 뒤에 시작하는 비중첩 window에서만 새 COMMIT으로 허용한다.
12. outcome은 caller 계획 window와 `server_committed_at + attribution_window_days`가 모두 지난 뒤, 실제 server receipt time·`measured_at`·결과 file/digest·assigned stable IDs가 모두 맞는 final 1회만 기록한다.
13. server clock은 caller의 시간 소급만 막는다. 결과 발행자나 사업 사실을 인증하지 않으며 SHA도 진위가 아닌 제출 파일 무결성만 증명한다.
14. underpowered이면 유의해도 항상 `PILOT_ONLY_DO_NOT_CLAIM`이다.

## 입력 준비

가능하면 `${PLUGIN_ROOT}/adapters/csv_to_portfolio.py`로 CSV를 변환한다. adapter가 creator별 source JSON과 SHA-256 evidence를 만들고, claim 요청에서는 `claim_id`만 받는다. 문구·공식 URL·승인자·승인시각·snapshot은 `${PLUGIN_ROOT}/references/trusted_product_registry.json` 또는 `SEEDLEDGER_TRUSTED_PRODUCT_REGISTRY`의 접근통제된 registry에서 불러온다. 전체 기계 계약은 `${PLUGIN_ROOT}/schemas/portfolio-input.schema.json`이다.

`mode=production`에서는 `synthetic=true`와 `synthetic_demo`가 거절된다. `allowed_input_roots`는 최소 권한 경로만 선언한다. 상태는 `SEEDLEDGER_STATE_DIR` 또는 CLI `--state-dir`로 접근통제된 외부 경로를 사용한다.

## 실행 및 보고 순서

`run_seeding_decision`을 호출하고 다음 순서로 보고한다.

1. mode, semantic input digest, canonical metric, randomization namespace/lifecycle generation, preview/commit/replay 여부
2. preflight 상태와 STOP/HOLD/BLOCK의 정확한 이유
3. claim ledger와 creator field ledger의 path/digest/status
4. 통과 후보의 비인과 priority 성분·가중치·식
5. COMMIT sequence와 entropy commitment; COMMIT 뒤에만 stable-ID 배정과 integer KRW 예산
6. preregistered metric/window/estimand/assigned IDs/power status
7. causal claim이 아직 없는 이유와 다음 수집 조건

`portfolio_status=PREVIEW_COMMIT_REQUIRED`이면 숨겨진 배정을 추측하거나 제안하지 않는다. `STOP_INFEASIBLE`이면 집행안을 제안하지 않는다. `PREFLIGHT_STOP_NO_COMMIT`이면 memory event와 entropy가 없어야 한다.

`RANDOMIZATION_NAMESPACE_INPUT_CONFLICT`는 같은 namespace의 예산·신호·규칙 등이 바뀌었다는 뜻이다. `ACTIVE_RANDOMIZATION_LIFECYCLE_CONFLICT`는 final outcome 전에 cohort/window를 바꾸려 했다는 뜻이다. 두 경우 모두 새 entropy를 만들지 말고 중단한다.

## 최종 결과

사전등록 window와 server receipt 기준 window가 모두 끝난 뒤 결과 JSON을 만든다. `decision_id`, `experiment_id`, 정확한 canonical `metric_name`, `final=true`, treatment/control의 정확한 `unit_ids`와 events를 포함한다. 동일 내용을 가진 결과 file URI와 SHA-256을 함께 전달한다. server clock은 시간 소급만 막고, SHA-256은 제출한 파일이 바뀌지 않았다는 무결성만 보여준다. 둘 다 원천 시스템·발행자·사업 사실을 인증하지 않으므로 운영 causal claim에는 접근통제된 export, 서명 또는 원천 시스템 attestation을 별도로 요구한다.

결과 해석은 다음 경계를 지킨다.

- underpowered → `PILOT_ONLY_DO_NOT_CLAIM`
- plan과 결박되지 않음 → `UNBOUND_ANALYSIS_DO_NOT_CLAIM`
- powered이나 기준 미충족 → `INCONCLUSIVE_DO_NOT_CLAIM`
- powered, preregistered, interval/p-value 기준 충족 → 가정 검토가 필요한 제한적 결과

`read_decision_memory`, `verify_decision_memory`로 COMMIT/DECISION/OUTCOME hash-chain을 확인한다. 새 campaign은 prior outcome 수를 capped learning-saturation 항에 반영한다.

## 실패 및 에스컬레이션

- 허용 경로 밖 source, 파일 digest 불일치, 미래/불일치 시각, 다른 stable creator/field/value는 HOLD한다.
- raw MCP에 caller가 claim 문구·승인자·URL·도메인을 제출해도 trusted registry와 다르면 요청을 validation failure로 거절한다. caller가 registry 필드를 덮어쓰게 하지 않는다.
- 특정 creator의 source/field/value/digest만 불일치하면 전체 claim을 신뢰하지 않는 대신 그 후보만 `HOLD_EVIDENCE`로 보낸다.
- 경제적 이해관계를 부정하는 문구와 치료·완치 표현을 BLOCK한다.
- 규제 자동 게이트는 법률자문이 아니다. 신규·고위험 표현은 책임판매업자/법무로 보낸다.
- 실제 private export가 없으면 실제 uplift를 주장하지 않는다.
