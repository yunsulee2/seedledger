# AX 인재전쟁 본선 — 메디테라피 인플루언서 시딩 엔진 (2026-07-18)

시딩 효과를 **예측하는 대신 검증**할 수 있게 만든 인플루언서 시딩 엔진과 시연용 웹 시뮬레이터입니다.
일부 인플루언서를 무작위 대조군으로 남겨 "매출이 시딩 덕분인지"를 증명 가능하게 설계했고,
집행 전 안전검사(협찬표시·치료 표현·근거 검증)로 위법 후보를 차단합니다.

## 실행 방법

```bash
cd seeding-simulator
python3 app.py        # → http://localhost:8787 자동 오픈
```

- 요구사항: Python 3 표준 라이브러리만 (외부 패키지·API 키 불필요)
- 게이트·무작위 배정·예산 배분·통계 판정은 `plugin/src`의 실제 엔진 계산이며,
  시딩 발송 이후의 성과 시계열만 매출가설 깔때기로 생성한 시뮬레이션입니다.

## 구성

```
seeding-simulator/   시연용 웹 (STEP 0 매출가설 → STEP 5 판정·학습)
├── app.py           서버 — plugin/src 엔진을 직접 import
├── static/          화면
└── logs/            본선 당일 빌드 세션 로그 (Claude Code 훅 자동 저장)
plugin/              예선 제출 플러그인(SeedLedger) — 판정 엔진 원본
├── src/             .codex-plugin / skills / server / eval / references ...
├── README.md        플러그인 상세 (Q3)
└── DESIGN.md        설계 문서
data/real/           매출가설의 실측 기준선
├── cosmetics_2019-Dec_summary.json   실제 화장품몰 353만 이벤트 요약 (전환 6.92%, 재구매 8.69%, AOV $37.3)
├── beauty_influencers.csv            뷰티 인플루언서 42계정 실참여율 (중앙 2.46%)
└── instagram_global_top_1000.csv     원본 (공개 데이터 미러)
```

## 데이터 출처

- REES46 화장품몰 공개 행동 데이터 (2019-12, 3,533,286건):
  https://data.rees46.com/datasets/cosmetics/2019-Dec.csv.gz (77MB 원본은 용량상 미포함 — summary.json에 SHA-256 지문 기록)
- 인스타그램 상위 1000 인플루언서 공개 데이터 미러:
  https://github.com/niteshkuwarbi/instagram-data-analysis
- 안전검사 기준: 식약처 화장품 광고 지침 · 공정위 추천·보증 지침

## 한계

실제 시딩 미집행으로 매출 효과는 사전등록 가설 상태입니다(유일한 가정: 클릭률 1~3%).
환율·배송비·마진율은 이관 시 실값 교체 상수로 화면에 구분 표기했으며,
이관 후 첫 시딩군 vs 대조군 실험이 가설을 검증합니다.
