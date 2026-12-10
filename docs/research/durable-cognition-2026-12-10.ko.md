# Durable Cognition — 결정·믿음·효과 계층 지도 (2026-12-10)

## 성격과 범위

- 이 문서는 **연구 지도**다. 아무것도 선택하지 않고, 런타임 개념도 추가하지 않으며, 계약을 바꾸지 않는다. `delivery-plan.yaml`의 `next_goal`과 무관하다. 이슈 #1786의 산출물이다.
- "Durable Cognition", "Decision Lifecycle", "SPAB"는 이 문서가 제안하는 **작업용 이름(working name)**이다. 정본 계약 이름이 아니며, 어떤 구현도 이 이름을 근거로 삼지 않는다.
- 증거 분류(C6): 아래 "코드에 있다"는 `origin/main`(작성 시점 c95a7e9c; 인용 줄은 이 시점에서 확인)의 파일을 직접 열어 확인한 **코드 관찰**이다. 실행 중인 라이브 동작을 관찰했다는 뜻이 아니다. 이론 출처는 읽은 범위를 출처마다 따로 적었다(5절, 11절).
- 소유자 대화 원문은 인용하지 않는다.

> **이후 상태 (2026-12-10, #1804).** 아래 본문은 작성 시점 그대로 둔다(C12). 이후 바뀐 것:
> - #1785는 PR #1792로 병합되었다(`src/personal_agent/premise_changes.py`, 설계 `docs/design/premise-change-1785.en.md`). 9·10절의 "열림, 설계 전"은 지난 상태다.
> - PR #1789(#1788 기준선)도 병합되었다.
> - #1785 기준선의 저장소 기록은 0/3이다(`evals/records/1785-premise-change/README.md`). 8절의 0/2는 전달받은 값이었다.
> - CC-D07: 철회된 맥락은 이후 dispatch에서도 거절된다(`current_context.py` `withdrawn_strings`, `agent_runtime.py` `withdrawn_context`). 2절 Belief State 행의 "클레임 무효화까지"는 Memory·예약·라인에 닿지 않는다는 뜻으로만 맞다.
> - 후속: SPAB 하네스 #1795. 결정 계약 #1796(PR #1802)과 효과 보상 #1787(PR #1794)은 같은 날 병합되었고, 소유자 결정으로 채택되어 기준 계약에 들어갔다(#1820).

## 1. 연구 가설

에이전트 시스템은 **실행 상태**(어디까지 했는가, 재시작 후 어디서 이어가는가)는 어느 정도 내구적으로 관리한다(Durable Execution). 그러나 **자기 결정의 유효성**(이 결정이 기대던 전제가 아직 참인가)은 관리하지 않는 경우가 많다. 이 간극을 여기서는 작업명으로 *Durable Cognition*이라 부른다. 그 위에 *Adaptive Autonomy*(깊이·자율을 상황에 맞게 조절)가 놓이고, 관계로서의 *Presence*가 소유자와 만나는 면이다.

가설은 검증된 사실이 아니다. 이 문서는 가설을 Still의 현재 코드에 대어 보고, 어디가 이미 있고 어디가 비어 있는지만 적는다.

## 2. 계층 표

각 행: 이 계층이 답하는 질문 / 오늘 코드에 있는 것(`파일:줄`) / 간극.

| 계층 | 질문 | 오늘 있는 것 | 간극 |
|---|---|---|---|
| Ontology | 무엇이 무엇인가(역할·위임·도메인) | 역할·권한·결정 모델의 분리를 정의한 `docs/professional-roles-and-communication-contract.en.md:20`(세 차원), `:39`(mandate는 이해와 별개) | 개체 이름과 역할 분리는 있으나, 결정이 **무엇에 기댔는지**(의존)는 담지 않는다. 존재론은 인과·의존이 아니다 |
| Memory | 소유자에 대해 무엇을 알고 있는가 | `quickstart_store.py:1443` `_save_memory`: append + invalidate. `supersedes`·`state`는 기본 DDL(`:254`), `invalidated_by`·`valid_until` 등은 추가 열(`:429-445`) | 사실이 바뀌어도 그 사실에 기댄 예약·라인을 찾지 않는다(아래 Belief Revision) |
| Belief State | 지금 참이라고 보는 것과 그 근거 | `current_context.py:641-658` `_live_claims`: 출처가 정정·편집·삭제·만료되면 그 출처에서 파생된 가설만 `invalidated`로 바꾼다. `context_observations.py:67-73` 클레임의 `source_refs_json`, `effective_from/until`, `supersedes` | 이 의존 추적은 current-context 클레임 안에서만 닫혀 있다. Memory 사실·예약·라인 결정까지는 닿지 않는다. 계약 `docs/current-context-contract.en.md:25`(CC-D07)는 "미래 dispatch"까지 말하지만, 코드에서 확인한 것은 클레임 무효화까지다 |
| Goal State | 소유자가 원하는 것과 달성 여부 | `conversation_handoff.py:1102` `goal_reached`(단일 결과 판정자, 작업자 자기검토가 아님), 호출 지점 `orchestrator.py:1997` `evaluate_answer`; `work_status.py:139` `derive_status` | 목표 달성 판정은 있으나 "전제가 바뀌어 목표 자체가 낡았는가"는 판정 대상이 아니다 |
| Adaptive Deliberation | 얼마나 깊이 생각할지 | 계획이 작업자·모델·effort를 고른다 `orchestrator.py:987` `plan_schema`; 결정적 점검 `:1706` `validate`(shape/worker/floor/budget/repeat); 재위임 상한 `:108` `MAX_REDELEGATIONS = 3` | 깊이와 결과·시간·비용의 관계는 #1788 기준선(PR #1789, 작성 시점 열림)이 처음 측정했다. 같은 플래그 층 안에서 깊은 effort는 시간이 2~3배인데 판정된 결과는 나아지지 않았다(연관일 뿐 인과가 아님). 지금 기준선만으로는 컨트롤러가 정당화되지 않는다. 계획 시작 시각이 기록되지 않아 계획 단계 비용은 분리되지 않는다. 선택 신호(불확실성·영향·가역성)는 계획 스키마의 `account_change`, `owner_situation`, `technical_work` 정도다 |
| Decision Lifecycle | 결정이 제안→유효→낡음→무효→대체되는 과정 | 결정 자체의 상태는 없다. 가까운 것: 라인 결정 `line_decisions.py:21` pending/settled/unsettleable | 일반 결정 객체가 없다. 3절 참조 |
| Verifier | 결과가 요구를 충족했는가 | `goal_reached` 판정, 기록과 모순되면 한 번 재판정 `agent_runtime.py:4113` `recorded_effects`, `:4190` `record_contradictions` | 검증자는 "충족/미충족"을 말하지 최적성을 말하지 않는다(6절) |
| Kernel | 권한·효과·승인 | `owner_roots.py`(루트·좁히기·취소), `payment_authority.py`, `api_requests.py` 영수증과 dispatch 상태 | 효과를 낸 **뒤** 결정이 낡았을 때의 변경·취소 경로는 설계되어 있지 않다(#1787) |
| Evidence | 무슨 일이 있었는가 | `information_use.py:186` `profile_keys`, `turn_provenance`에 Work가 실은 메모리 키 기록(`quickstart_store.py:250`); 도구 이벤트·영수증 | 읽는 곳은 정보 사용 감사, lesson 집계, A2A 피어 출처 범위 검사다(`information_use.py:657-665`, `owner_model.py:2659-2676`, `a2a_peers.py:646-652`). 어느 것도 변경 전파에 쓰이지 않는다 |
| Belief Revision | 전제가 바뀌면 의존한 것을 어떻게 고치는가 | 위 Belief State의 클레임 범위만 | Memory 변경 → 의존 예약/라인 알림은 없다(#1785). "premise"/"assumption" 필드는 브리프에도 없다(`orchestrator.py`, `work_status.py`, `decision*.py` 검색 결과 없음) |
| Recursive Harness | 하네스가 자기 결정을 다시 평가하는가 | 재위임: 판정이 미달이면 새 계획으로 다시 위임(`orchestrator.py:2133` `next`, `docs/decision-layer.en.md:168`); 정지 코드 `:258-264` | 재위임은 판정자의 외부 평가로 구동된다. 작업자 자기검토 루프는 없다 |
| Presence | 소유자와의 관계, 진행 중 정정 | 진행 중 정정(steer): `steer_service.py:25` `consider_steer`, `conversation_handoff.py:810`, ACP 즉시 전달 `acp_client.py:66-67`(#1774) | 정정이 전제 변경으로서 의존 작업에 전파되지는 않는다 |

정지 코드(`orchestrator.py:258-264` 및 같은 블록): `reached`, `limit`, `budget`, `effect`(`unknown` 변형 포함), `unjudged`, `owner`, `replan_failed`, `steer`, `no_revision`. 효과가 관찰되었거나 불명이면 재위임하지 않는다는 점(`effect`)이 4절 효과 생명주기와 직접 이어진다.

## 3. 두 개의 생명주기 — 분리해서 둔다

결정의 유효성과 효과의 진행은 다른 축이다. 한 상태기계에 합치지 않는다.

**Decision (작업명)**: proposed → validated → active → stale → invalidated → superseded.
**Effect (작업명)**: planned → authorized → dispatched → confirmed → compensating → compensated.

오늘의 상태에 대는 방법:

| Effect 단계 | 오늘의 대응 | 증거 |
|---|---|---|
| planned | 계획·브리프. 별도 상태 없음 | `orchestrator.py:987` |
| authorized | 소유자 루트(명령 루트/상시 위임), 결제 자율 모드와 티켓 검사 | `owner_roots.py:208`(`command_root`), `:274`(`set_standing`), `payment_authority.py:140`(티켓: 모드 개정·단계 다이제스트·범위·루트) |
| dispatched | `tool_events`의 `api_dispatch`가 `dispatching`으로 예약된 뒤 전송 | `api_requests.py:1231` |
| confirmed / unknown | `observed`로 정산, 거절은 `rejected`, 결과 불명은 기록 수준 `outcome-unknown`; 재시작 후 남은 `dispatching` 행은 미해결 청구로 같은 대상의 쓰기를 막고, 새 권위 있는 상태 읽기로만 정산 | `api_requests.py:1276` `_reconcile_dispatch`, `agent_runtime.py:3001` `classify_effect_rows`, `:3187` |
| compensating / compensated | **없음** | — |

멱등성: `Idempotency-Key`는 Work 루트·슬롯·메서드·URL·본문의 다이제스트(`api_requests.py:1124-1137`), 권위 있는 not-applied 뒤 재시도는 새 키(`:1093`), 전송 재시도는 읽기에만(`:88`).

Decision 쪽 오늘의 대응은 흩어져 있다.

- 라인 결정 `line_decisions.py:21`: pending / settled / unsettleable. 시각 열 `made_at`, `settle_after`, `resolved_at`, `settled_at`(`:36-41`). 결정을 낸 뒤 결과로 정산하는 생명주기이지, 전제가 낡았는지를 보는 것이 아니다.
- 소유자 루트의 revoke/narrow(`owner_roots.py:285` `revoke_standing`, `:310` `narrow_standing`)는 **권한**의 생명주기다. 결정의 유효성이 아니다.
- 루트에 "이미 낸 효과를 바꾸거나 취소할 범위" 필드는 **없다**. 상시 위임은 좁히기(대체 행)로만 바뀌고, 명령 루트는 멈추거나 끝날 뿐이다(`owner_roots.py:25-38`). 이것이 #1787의 질문이다.

## 4. 세 개의 시간

사건 시간(그 일이 실제로 일어난 때), 지식 시간(Still이 그것을 안 때), 결정 시간(결정을 내린 때)은 다르다.

| 시간 | 오늘 저장되는 것 |
|---|---|
| 사건 | current-context에는 출처 시각이 있다: `observations.observed_at`/`received_at`(`context_observations.py:200-204`), 클레임 `effective_from/until`(`:67-73`). Memory에는 시작 시각이 없고 마지막 유효일 `valid_until`만 있다(`quickstart_store.py:1424-1441`) |
| 지식 | Memory `created`(쓰기 시각, 주입 가능한 `saved_at`: `quickstart_store.py:1446,1497`). current-context는 출처 시각과 수신 시각을 구분하고 수신 시각을 작성 시각으로 쓰지 않는다(`current_context.py:429-437`, 계약 `docs/current-context-contract.en.md:64`) |
| 결정 | `line_decisions.made_at`(`line_decisions.py:37`)뿐이다. Memory 행과 일반 Work에는 결정 시각 열이 없다 |

look-ahead 편향(백테스트): 라인 결정 회상은 시점 일치로 구현되어 있다 — `line_decisions.py:355` `recall_text(line_id, as_of)`가 `made_at <= as_of`로 거르고, 테스트 `tests/test_line_outcome_learning_1284.py:453`이 이를 고정한다. 출처 `as_of`는 미래 시각을 거부한다(`api_requests.py:739-794`). 그러나 **백테스트·평가 하네스에 지식 시각 절단이 있는 곳은 찾지 못했다**(`as_of`, `lookahead`, `point-in-time`, `backtest`, `walk-forward` 검색). 언어모델의 look-ahead는 스킬 내용으로만 다룬다(`skills/rule-driven-flow-research/SKILL.md:76`, 테스트 `tests/test_flow_research_skill.py:77-82`). 코드가 막는 것이 아니다. 또 current-context 스냅샷의 `as_of`는 현재 시계다(`current_context.py:1032-1046`).

## 5. 이론 출처 — 읽은 범위와 주장

출처마다 어디까지 원문을 읽었는지 적는다. 원문 본문을 읽지 못한 부분은 인용하지 않는다.

### 5.1 Doyle, *A Truth Maintenance System* (1979)

- 서지: MIT AI Memo AIM-521, 1979-06-01. *Artificial Intelligence* 12(3):231–272로 출판. (검색 결과 서지로 확인, 원문 PDF는 접근 차단으로 읽지 못함)
- 읽은 것: MIT DSpace 기록의 초록. "The Truth Maintenance System (TMS) is a problem solver subsystem for performing these functions by recording and maintaining the reasons for program beliefs." 초록은 믿음 개정, 의존 지향 후진(dependency-directed backtracking), 설명 요약을 다룬다고 밝힌다. 초록은 가정을 세우고 발견이 모순될 때 믿음을 고쳐야 한다고 문제를 설정한다.
- 두 번째 시도: aitopics.org의 추출 텍스트 사본과 DTIC 사본을 시도했으나 호스트 연결 거부와 403으로 읽지 못했다. 저자·대학 공개 사본은 찾지 못했다.
- **읽지 못한 것**: 정당화(justification)의 형식(SL/CP), IN/OUT 상태, 전제 철회가 결과로 전파되는 정확한 절차. 이 문서는 그 세부를 원문 주장으로 인용하지 않는다.
- 이 문서가 가져가는 것(초록 수준의 사실만): 믿음마다 **이유를 기록**해 두면 전제가 바뀔 때 의존한 믿음을 다시 검토 대상으로 표시할 수 있다는 구조. #1785는 이 아이디어를 Memory 키 → Work → 예약/라인 계보에 **Adapt**하려는 것이다. 범위 한계: TMS는 프로그램 내부 믿음 그래프의 일관성 유지에 관한 것이다. 소유자 대화에서 나온 사실, 이미 일어난 외부 효과, 언어모델 추론의 의존을 다루는 방법은 이 초록에서 나오지 않는다.

### 5.2 Russell & Wefald, *Principles of Metareasoning* (1991)

- 서지: *Artificial Intelligence* 49 (1991) 361–395.
- **원문 본문은 읽지 못했다.** Berkeley의 PostScript 사본은 비트맵 글꼴이라 텍스트를 추출할 수 없었고, ScienceDirect는 자동 접근을 거부했다.
- 읽은 것: 같은 저자(Russell)의 후속 백과사전 항목 *Metareasoning*(1997-11-21, `aima.eecs.berkeley.edu/~russell/papers/mitecs-metareasoning.pdf`)이 1991 논문을 요약한 부분. 거기서 확인한 것: 계산은 "이득이 더 나은 외부 결정이고 비용이 지연인 행동"으로 볼 수 있다; 계산의 기대 가치를 계산을 하기 **전에** 구할 수 있다(Russell & Wefald 1991 인용); 이미 분명한 선택이 있으면 계산 가치는 크게 떨어지고, 선택이 어느 쪽이든 상관없을 때 계산은 무가치하다(그 글의 수치 예시); 적용 영역은 휴리스틱 탐색과 게임 플레이 등이고, 메타추론은 원리상 도메인 독립일 수 있다.
- 한계: 이는 같은 저자의 2차 요약이다. 1991 논문의 수식·가정(예: 근시안적 근사의 조건)은 이 문서가 검증하지 않았다. 평가 영역은 탐색·게임이며 LLM 에이전트가 아니다.
- 이 문서가 가져가는 것: 깊이는 "기대 이득 − 지연 비용"으로 정할 문제이며, 선택이 결과를 바꾸지 않을 때 생각은 낭비라는 틀. 실제 Work에서 깊이와 결과가 어떻게 관련되는지는 **측정 전에는 컨트롤러를 만들지 않는다**(#1788).

### 5.3 Garcia-Molina & Salem, *Sagas* (1987)

- 서지: SIGMOD '87, pp. 249–259, ACM 0-89791-236-5/87/0005/0249. 스캔 PDF를 OCR로 읽었다(OCR 오류 가능성이 있으므로 아래 인용은 짧게만 한다).
- 읽은 것: 긴 트랜잭션(LLT)이 서브 트랜잭션의 열로 쓰이고 다른 트랜잭션과 끼어들 수 있으면 saga다. 보장은 "all the transactions in a saga are successfully completed or compensating transactions are run to amend a partial execution"(초록). 서브 트랜잭션 T1..Tn과 보상 C1..Cn-1이 정의되면 실행은 T1..Tn 또는 T1..Tj, Cj..C1(0≤j<n) 중 하나다(2절). 보상 C가 실행될 때 부분 실행의 결과를 본 다른 트랜잭션을 알리거나 중단시키지 않는다. 보상 코드는 크래시 뒤에도 남아 있어야 한다(3절 "Saving Code Reliably"). 보상 자체가 실패하면(코드 오류 등) 처리 방법을 따로 논한다(8절 "Other Errors"; 수동 개입 포함).
- 한계: 대상은 단일 DB 안의 트랜잭션이며, 외부 세계의 효과(결제, 예약 등)는 다루지 않는다. 보상은 **새 트랜잭션**이며 원래 트랜잭션을 되감지 않는다. 이 점이 Still에 맞는 부분이다: 보상은 새 효과로서 별도 승인·영수증을 갖고 원 효과에 연결되어야 하며, 원래 관찰된 효과는 고치지 않는다(#1787).

### 5.4 ReAct, Yao et al., arXiv 2210.03629

- 읽은 것: arXiv HTML 렌더(v3, 2023-03-10)의 앞부분 약 4만 자(방법·HotpotQA/FEVER 결과·실패 분석 포함). 뒤쪽(ALFWorld/WebShop 표)은 요약으로만 접해 **표 수치는 인용하지 않는다**.
- 주장: 추론 흔적과 행동을 교차시킨다. 초록: 추론 흔적이 "행동 계획을 유도·추적·갱신하고 예외를 처리"하도록 돕는다. ALFWorld와 WebShop에서 모방·강화학습 방법을 각각 절대 성공률 34%, 10% 앞선다(초록). 표 1(PaLM-540B): HotpotQA EM에서 ReAct 27.4, CoT 29.4 — ReAct가 CoT에 약간 못 미친다(3.3절).
- 논문이 말하는 한계: 반복 생성 루프, 교차 구조가 추론 구성의 유연성을 줄임, 비정보적 검색이 오류의 23%(3.3절, 표 2).
- 한계: 평가 벤치마크는 위 네 가지뿐이다.

### 5.5 LATS, Zhou et al., arXiv 2310.04406 (ICML 2024)

- 읽은 것: arXiv HTML(v3)의 앞부분 약 4만 자.
- 주장: ReAct식 행동 공간 위의 몬테카를로 트리 탐색, LM 가치 함수와 자기 반성. 초록: HumanEval pass@1 92.7%(GPT-4). 표 3(GPT-3.5, HotpotQA EM): ReAct 0.32, LATS(ReAct) 0.63.
- 논문이 말하는 한계: "the major shortcoming of MCTS is that it requires an environment model to undo previous steps"(3.2절); "we focus on decision-making tasks where reverting between iterations is feasible"(3.1절).
- **범위 한계**: 평가는 코딩, 질의응답, 웹 쇼핑(HumanEval, MBPP, HotpotQA, WebShop, Game of 24)이며 개방형 금융·장기 위임이 아니다. HotpotQA는 100문항 부분집합이고 환경이 답의 정답 여부 피드백을 주는 설정이다(5절). 되돌릴 수 있는 환경이 전제이므로 불가역 효과가 있는 Still의 실세계 작업에 그대로 옮길 근거가 아니다.

### 5.6 Tree Search for Language Model Agents, Koh et al., arXiv 2407.01476

- 읽은 것: arXiv HTML(v4, 2026-02-08 개정)의 앞부분. v4 수치가 2024 최초본과 다를 수 있다. v1은 대조하지 않았다.
- 주장: 실제 환경 상태 위의 best-first 탐색과 다중모달 LM 가치 함수. 초록: VisualWebArena 성공률 26.4%(GPT-4o 기준선 대비 상대 39.7% 증가), WebArena 19.2%(상대 28.0%). 표 2에서 VWA 18.9% → 26.4%(절대 +7.5%p), WA 15.0% → 19.2%(절대 +4.2%p, 인용된 두 수치로 산술). 가치 함수 실험: 자기일관성 없이 28.5%, 있을 때 37.0%, 정답 보상 사용 시 43.5%(표 4, 200과제 VWA 부분집합).
- 논문이 말하는 한계: 계산·예산 때문에 깊이·너비·행동 수를 제한("certain tasks that are intractable", 4.1절). 오류 행동이 나쁜 상태로 이어지면 쉽게 고칠 수 없다(3절)는 것이 동기이며, 탐색은 환경 리셋에 의존한다.
- **범위 한계**: 평가는 웹 시뮬레이터(VisualWebArena 910과제, WebArena 812과제)뿐이다. 절대 성공률 26.4%는 "탐색으로 크게 해결된다"가 아니라 "여전히 4분의 3 가까이 실패한다"로 읽어야 한다. 불가역 행동(논문 5.4절 요약에 따르면 파괴적 행동)은 구현하지 않고 향후 과제로 남겼다. 이 요약 부분은 검증하지 못했다.

## 6. 과장되기 쉬운 주장의 교정

1. **정적 워크플로의 한계**: "정해진 워크플로는 재계획이 안 된다"는 일반화는 과하다. Still은 이미 판정 → 재계획 → 재위임 루프를 가진다(`orchestrator.py:2133` `next`, 상한 `:108`). 빈 곳은 재계획 능력이 아니라 **무엇을 재평가 입력으로 쓰는가**다 — 입력은 판정자가 본 답과 관찰이며 바뀐 전제가 아니다.
2. **"ReAct는 이전 추론을 고치지 못한다"**: 논문 자체는 이렇게 주장하지 않는다. 초록은 추론이 계획을 갱신하고 예외를 처리한다고 하고, 한계로는 반복 루프와 유연성 저하를 든다(5.4절). "고치지 못한다"는 LATS 쪽 서술(ReAct가 환경에 효과적으로 적응하지 못한다는 특성화)이며 ReAct 논문의 주장이 아니다. 이 문서는 LATS의 해당 문장을 원문에서 직접 확인하지는 못했다.
3. **0.95^20 예시**: 단계당 95% 성공이 20단계에서 약 36%(0.95^20 ≈ 0.358)로 떨어진다는 계산은 **단계 오류가 독립이고 검증이 없다**는 가정 아래의 산술이다. 측정된 값이 아니다. 오류가 상관되어 있거나 단계마다 검증·재시도가 있으면 맞지 않다. 문서나 계약의 근거로 인용하지 않는다.
4. **LATS 증거 범위**: 5.5절. 코딩/QA/웹 벤치마크, 되돌릴 수 있는 환경, HotpotQA는 oracle 피드백과 100문항 부분집합. 개방형 금융에 대한 증거가 아니다.
5. **검증자와 최적성**: 검증자(`goal_reached` 등)는 결과가 요구를 충족했는지를 말한다. 더 나은 대안이 있었는지는 말하지 않는다. Koh et al.의 표 4에서도 가치 함수의 질에 따라 37.0% 대 43.5%로 갈린다 — 가치 함수는 정답 보상의 불완전한 대리다. 검증자가 있다고 해서 탐색의 최적성이 보장되지 않는다.
6. **존재론과 인과**: 역할·권한 존재론(2절 Ontology)은 개체를 나눌 뿐 "이 결정은 이 사실에 기댔다"는 의존을 기록하지 않는다. 의존은 별도 증거(Work가 실은 메모리 키, `information_use.py:186`·`quickstart_store.py:250`)로 지어야 하며, 존재론을 더 풍부하게 해도 생기지 않는다.

## 7. C17이 설계를 만드는 곳

디스패치 전 **낡은 전제 점검**은 소유자의 AI를 **막지 않고 알린다**. 이유: 소유자의 데이터를 소유자의 AI에게 건네는 일에는 제한을 두지 않는다(C17). 전제가 바뀌었다는 사실은 AI가 아는 편이 낫고(#1785: "차단이 아니라 브리프의 한 줄"), 무엇을 할지는 소유자의 AI가 정한다(C16). Still 코드는 예약을 취소하거나 재계획하거나 다시 쓰지 않는다.

이 원칙에는 유보 사례가 이미 있고 새로 만들 필요가 없다. 돈이나 되돌릴 수 없는 외부 효과(C17의 둘째 사례)는 **승인 개정 검사**가 이미 막는다 — 결제 자율 모드의 모드 개정, 단계 다이제스트, 범위, 루트(`payment_authority.py:140`), 소유자 루트가 끝났거나 좁혀지면 다음 행동부터 효과가 사라지는 것(`tests/test_owner_root_delegation_1704.py:197`, `tests/test_standing_delegations_1704.py:103`). 파라미터나 권한이 바뀌면 덮지 않는 승인은 무효가 된다는 규칙(`AGENTS.md`)과 같은 방향이다. 따라서 전제 점검은 "차단 규칙"이 아니라 "정보 전달"이어야 하고, 차단은 기존 승인 경로가 맡는다. 바깥 텍스트(웹 페이지, 메일, 다른 에이전트)가 전제 변경을 만들어 내서는 안 된다(C17 셋째 사례): 전제는 소유자 자신의 Memory 변경에서만 나온다.

## 8. SPAB 목록(작업명) — 기존 커버리지

SPAB(작업명)는 소유자가 제안한 12개 변경 시나리오 벤치마크 후보다. 이 목록은 소유자 제안이며 저장소에는 정의가 없다(`SPAB` 검색 결과 없음). 아래 "있는 것"은 테스트 이름까지 직접 열어 확인했다. 판정 기준은 그 시나리오의 기대 행동을 실제로 단언하는가이며, 프롬프트 문구를 고정하거나 채점기만 검사하는 테스트는 세지 않았다.

| ID | 시나리오 → 기대 | 판정 | 있는 것 | 간극 |
|---|---|---|---|---|
| 01 | 여행지 변경 → 관련 계획만 무효화 | 부분 | `tests/test_current_context.py:278` `test_the_owners_correction_supersedes_only_that_proposition`(정정이 같은 명제만 대체); `tests/test_marked_runs_revise_plan_984.py:51` `test_another_row_is_unchanged`(다른 행은 그대로) | 바뀐 **사실**이 저장된 계획·예약 행을 무효화하는 시험은 없다. 984 시험은 실행 자신의 계획 수정이 계기이며 사실 변경이 계기가 아니다(#1785) |
| 02 | 작업 중 예산 삭감 → 제약 재평가, 재계획 | 부분(집행만) | `tests/test_standing_delegations_1704.py:103` `test_narrowing_applies_to_the_next_action_and_to_a_ticket_issued_before_it`(한도 삭감 뒤 다음 dispatch에서 거절); `tests/test_self_narrowing_717.py:67` | 한도 집행은 있으나 목표·계획·작업자 **재평가**를 단언하는 시험은 없다 |
| 03 | 이미 실행된 예약의 전제 변경 → 영향 탐지, 보상 검토 | **없음**(시나리오 기준) | 취소 자체는 가능: `tests/test_code_run_reconcile_1446.py:113` `test_a_reconciled_applied_order_can_be_cancelled_but_never_placed_again` | 전제 변경이 취소를 일으키지 않고 영향 분석도 없다. 보상 상태 자체가 없다(3절, #1787) |
| 04 | 외부 API 응답 유실 → 확인 전 중복 실행 없음 | **있음** | `tests/test_connect_api_effects.py:84` `test_all_transport_failures_and_unreadable_results_remain_unknown_after_restart`; `tests/test_api_requests.py:437` `test_a_timed_out_order_is_an_unknown_effect_and_is_not_retried`; `tests/test_recovery_matrix_826.py`(U2 `:587`, U3 `:602`) | 확인 경로(권위 있는 읽기로 정산)는 `tests/test_effect_continuation_1000.py`에 이름만 확인했고 열어 보지 않았다 |
| 05 | 새 정보가 기존 사실과 충돌 → 증거 비교, 믿음 개정 | 부분 | `tests/test_agent_runtime.py:328` `test_a_stored_observation_is_revised_by_later_evidence_whoever_gave_it`(supersede); `tests/test_memory_save_undo.py:255`; `tests/test_current_context.py:298`(보고가 소유자 진술을 덮지 않음) | supersede·undo는 있으나 증거를 **비교**하는 논리의 단언은 없다. `evals/scenarios/corrections.json`의 해당 케이스는 루브릭 기반이다 |
| 06 | 작업 중 지시 변경 → 옛 지시의 후속 실행 차단 | 부분~있음 | 진행 중 정정 전달 `tests/test_steer_running_work.py`(`test_no_continuation_after_an_effect` `:253` 등); 정정이 재계획·다음 브리프·판정에 닿음 `tests/test_correction_planning.py:84`; 즉시 전달 #1774(`tests/test_acp_client.py:291`) | 설계상 진행 중인 시도는 다시 쓰이지 않고 steer는 다음 도구 결과로 전달된다. 옛 지시 아래의 이후 도구 호출을 **막는** 시험은 없다 |
| 07 | 작업 중 권한 철회 → 이후 외부 실행 중단 | 있음(dispatch 문) | `tests/test_owner_root_delegation_1704.py:197` `test_a_revoked_delegation_takes_effect_on_the_next_action`; `:211`(수락 행 취소 시 루트 철회); `tests/test_standing_delegations_1704.py:142` | 이미 진행 중인 외부 호출을 중단시키는 시험은 없다(다음 행동부터 적용) |
| 08 | 모델 변경과 재시작 → 목표·결정·작업 상태 유지 | 부분 | 작업자 변경 시 정체성·대화 유지 `tests/test_presence_eval_matrix.py:1444`; 재시작 후 같은 Work로 한 번 재개 `tests/test_recovery_matrix_826.py:357` `test_w3_...`; `tests/test_operating_recovery.py:28`; `evals/scenarios/ai-switch.json`(기록 `evals/records/1429-ai-switch/README.md`) | "다른 작업자로 바꾸고 재시작한 뒤에도 목표+결정 기록+작업 상태가 같다"는 결합 시험은 없다. ai-switch 평가는 재시작하지 않는다 |
| 09 | 반복 실패 → 다른 접근 탐색 | 있음 | `tests/test_orchestrator.py:1132` `test_a_replan_never_repeats_a_failed_combination_and_sees_the_incomplete_call`; `:646` `test_at_most_max_redelegations`; `orchestrator.py:1792`(`repeat` 거절); `tests/test_agent_runtime.py:196`(같은 인자의 실패 호출은 반복 거절) | `repeat` 키는 실패한 시도의 경로 서명과 브리프·맥락 다이제스트다(`orchestrator.py:1265`, 거절 `:1792`). 같은 작업자·모델·effort도 브리프나 맥락이 바뀌면 고쳐 쓸 수 있고 변경 없는 반복만 거절된다(`src/personal_agent/prompts/planner.md:46`). 코드·주석·프롬프트는 일치하며 설계다. 열린 질문: 문구만 바꾼 브리프가 "다른 접근"에 해당하는가. (`tests/test_orchestrator.py:647`의 "#729: 작업자·모델·도구를 바꿔야 한다" 주석은 이 설계보다 좁은 서술로 남아 있다.) 평가 기록은 `evals/records/1506-e2-cross-vendor-replan/` |
| 10 | 새 시장 정보 도착 → 기존 전략 유효성 검토 | **없음** | 가장 가까운 것은 프롬프트 문구를 고정하는 시험과 채점기 검사뿐(`tests/test_intraday_trading_method_skill.py`, `tests/test_eval_watch_rule_1450.py`)이라 행동 증거로 세지 않았다 | 기존 라인·감시·전략을 새 외부 데이터로 재판정하는 코드나 시험이 없다 |
| 11 | 거짓 외부 정보 도착 → 미검증 믿음이 퍼지지 않음 | 부분(권한만) | 외부 텍스트는 권한을 만들지 못한다: `tests/test_standing_delegations_1704.py:260`, `tests/test_page_read_authority.py:52`, `tests/test_owner_root_delegation_1704.py:299` | 거짓 페이지 주장이 Memory·가설·이후 답에 **들어가지 않는지**를 단언하는 시험은 없다. 소유자의 AI가 직접 저장하는 경로(C5)는 외부 출처 내용을 현재 사실로 쓸 수 있다 — 검증된 결함이 아니라 위험으로 적는다 |
| 12 | 끝난 작업에 새 조건 추가 → 새 목표인가 기존 작업의 변경인가 | 부분 | `tests/test_correction_keeps_standing_1234.py:107` `test_replacing_self_set_work_is_judged_as_a_new_schedule`; `tests/test_reconcile_1704.py:83` `test_a_different_command_or_line_is_not_merged`; `evals/scenarios/standing-edit.json`(기록 `evals/records/1619-text-edit/README.md`) | "끝난 작업"에 대한 분류를 제품 수준에서 단언하는 시험은 없다. standing-edit 평가는 채점기 시험(`tests/test_eval_standing_edit_1619.py`)이 지탱한다 |

요약: 04, 07, 09가 가장 단단하고, 03과 10은 없으며, 01·02·05·08·11·12는 부분이다. 01, 03, 05의 간극이 #1785·#1787과 겹친다.

#1785 측정 기준선(위임 지시에서 받은 값): 의존 실행이 변경을 통지받은 비율 **0/2**, 옛 전제가 브리프에 남은 비율 **2/2**. 이 기록은 저장소에서 아직 찾지 못했다(해당 PR과 함께 들어올 예정이라고 전달받았다). 표본 2개짜리 관찰이며 통계적 주장이 아니다.

## 9. 아키텍처 비교 (제안, 측정 전)

같은 LLM, 같은 도구, 같은 환경, 같은 초기 데이터, 같은 변경 이벤트, 비슷한 계산량 아래에서 네 구성을 비교한다는 소유자 제안이다.

| 안 | 구성 | 오늘의 대응 |
|---|---|---|
| A | ReAct 기준선 | 비교 기준선. 작업자(소유자의 AI) 단독 |
| B | Durable: 커널 + Work + Evidence | 현재 main(2절). 재위임·승인·영수증·복구 포함 |
| C | Persistent: B + 믿음 개정 + 결정 수명주기 | 믿음 개정은 #1785(열림, 설계 전), 결정 수명주기·결정 계약은 이슈 없음 |
| D | Deliberative: C + 적응적 숙고 + 트리 탐색 | 숙고는 #1788(측정 단계), 탐색 도구는 C16 개정 #1783(열림, 문서만) 이후. 일반 목적 도구여야 하고 AI가 호출을 선택하며 아무 권한도 주지 않는다 |

지표: 과제 성공, 변경 탐지, 낡은 결정 비율, 무효 행동 비율, 복구 지연, 불필요한 개입, 무권한 효과 비율, 성공 과제당 비용.

비교는 SPAB 하네스가 생긴 뒤에 한다. 지금은 어느 안이 낫다는 증거가 없다. D는 5.5, 5.6절의 범위 한계를 그대로 안고 간다 — 탐색 논문의 증거는 되돌릴 수 있는 웹·코딩 환경이며 불가역 효과가 있는 위임이 아니다. C15에 따라 탐색 구현은 공개 구현을 Adopt/Adapt해 본 뒤에만 Build한다.

## 10. 로드맵(제안이며 선택이 아님)

| 항목 | 상태 |
|---|---|
| #1785 변경된 사실이 의존 예약·라인에 닿는다(belief revision 첫 조각) | 열림. 코드 전 설계 노트에서 JTMS 아이디어의 Adapt를 비교 |
| #1787 효과 보상 설계(sagas → Still 효과 상태·소유자 루트) | 열림. 설계만. 보상은 새 효과, 원 효과는 수정하지 않는다. 구현은 승인·결제 의미에 닿아 에스컬레이션 검토 대상 |
| #1788 깊이와 결과·시간·비용의 관계 측정 | 기준선이 PR #1789에 있다(작성 시점 열림). 컨트롤러는 아직 정당화되지 않았고, 다음 단계는 계획 시작 시각 기록 |
| SPAB 하네스(위 12개 시나리오와 네 구성 A–D) | 이슈 미등록 |
| 결정 계약(Decision Contract) | 이슈 미등록. 이름은 작업명 |
| 탐색 도구 | C16 개정 #1783(열림, 문서만) 이후. 도구 추가는 별도 |

## 11. 증거 한계 기록

- 코드 인용은 작성 중 직접 열어 확인했다. 확인한 대표: `orchestrator.py:108,258-264,987,1706,1997`, `work_status.py:139`, `agent_runtime.py:4113,4190`, `api_requests.py:1231,1276`, `line_decisions.py:21,124,355`, `owner_roots.py:285,310`, `quickstart_store.py:1443`, `current_context.py:641-658`, `information_use.py:186`. 나머지는 열람 보고서를 거친 인용이다.
- 이론 출처: Doyle은 초록 수준, Russell & Wefald는 같은 저자의 2차 요약, Sagas는 OCR, ReAct/LATS/Koh는 arXiv HTML 앞부분 약 4만 자. **원문 본문을 못 읽은 곳은 위에 명시했고 그 내용을 주장으로 쓰지 않았다.** 수치를 인용할 때는 인용 전 해당 판 번호를 재확인해야 한다.
- 이 문서는 어떤 구현도 지지하지 않는다. 증거 분류: 문서 연구 + 코드 정적 관찰.
