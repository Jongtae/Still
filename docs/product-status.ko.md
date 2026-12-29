# Still 제품 현황

[빠른 시작](QUICKSTART.md) · [운영 안내](guide/operations.en.md) · [English](product-status.en.md)

이 페이지는 **배포본에 포함된 기능**, **이후 소스 변경**, **실제로 확인한 결과**를 구분한다. 아래 표는 자체 날짜와 리비전을 적는다. 전체 기능을 실제 서비스에서 검증한 보고서는 아니다.

## 근거를 읽는 기준

[배포 기록](release-manifest.json)은 각 버전에 포함된 변경, 배포·패키지 검사, 확인하지 못한 범위를 기록한다. 코드가 병합되었거나 모의 환경 테스트가 통과했다고 실제 계정에서 동작했다고 볼 수는 없다. 사용자 녹화는 그 환경과 시점에 화면으로 확인할 수 있는 범위의 근거다. 설계 그림은 구현이나 운영 결과를 입증하지 않는다.

일부 원래 관찰은 비공개 이전 저장소 `Jongtae/agentos`에 속한다. 그 링크와 이슈 번호는 당시의 출처를 유지하며, 같은 번호의 Still 이슈를 뜻하지 않는다. [이름 호환 안내](still-name-compatibility.en.md)를 참고하면 이 구분을 확인할 수 있다.

<!-- readme-section:demo-recording -->
## README 녹화가 보여 주는 것

주 데모는 2026-10-11의 Telegram·브라우저 녹화 일곱 개를 편집하고 2026-10-12에 공개용으로 고른 것이다. 커피 취향, 아마존으로 이어지는 F1 모형 검색, 추천, 로그인 뒤 장바구니에 관한 응답을 보여 준다. [데모 기록](assets/readme/demo/README.md)에 원본 해시와 편집 구간이 남아 있다.

이 자료는 **편집한 화면 녹화**이지 계정 상태나 결제의 독립 검증 기록이 아니다. 빌드와 모델을 특정하거나 배포본 전체의 반복 재현성을 입증하지도 않는다. 별도의 [AI 교체 녹화 기록](assets/readme/ai-switch/manifest.json)은 실행 AI를 바꾼 뒤 대화를 이어가는 모습을 담지만, 보고된 모든 장바구니 변경을 독립적으로 확인한 자료는 아니다.

<!-- readme-section:status -->
## 안정 기능과 실험 기능

이 표는 `main`의 `db50da84`(2026-12-28) 기준이고, 업그레이드, 중지, 승인, 예약 실행 줄은 `92a36e34`(2026-12-29) 기준이다. 전체 흐름을 시험한 보고서는 아니다.

- **안정**은 [릴리스 정책의 호환 범위](governance/release-policy.en.md#public-compatibility-surface)에 든다는 뜻이다. 1.x 동안 업그레이드해도 그 기능에 관한 주인의 상태와 설정이 계속 동작하며, 깨지면 메이저 릴리스다. 모델의 답이나 말투, 웹사이트의 동작은 약속하지 않는다.
- **실험**은 마이너 릴리스에서 바뀌거나 없어질 수 있다는 뜻이다. 그 기능이 남긴 주인의 데이터는 그대로 보관한다. 아래에 근거를 적지 못한 기능은 실험이다.
- **등급**은 적어 둔 근거가 닿는 가장 높은 [근거 등급](development-constitution.en.md#c6-evidence-before-capability-claims)이다. 2는 정적·스키마, 3은 모의·고정 자료, 4는 로컬 결정적 검사, 6은 샌드박스 세계다. 7과 8(주인 기기나 실제 서비스에서의 관찰)에 의존하는 안정 행은 없다.

이름은 1.x 내내 그대로다. `agentos` 명령(`still`도 같은 명령), 데이터 폴더, `AGENTOS_*` 변수다([이름 호환 안내](still-name-compatibility.en.md)).

| 분야 | 기능 | 상태 | 등급 | 근거 | 한계 |
| --- | --- | --- | --- | --- | --- |
| 설치와 데이터 보존 | 설치 스크립트, Homebrew, `agentos`·`still` 명령. macOS, Linux, WSL2를 통한 Windows | 안정 | 4 | `tests/test_install_script.py`, `.github/workflows/install-smoke.yml`(2026-12-28 실행에서 Linux·WSL2 작업은 성공, macOS 작업은 취소됨), 각 배포본의 기록 `observed` | 주인이 직접 한 Homebrew 업그레이드는 기록되어 있지 않다. |
| | 업그레이드, 복원, 이전 버전 복귀에서 데이터 폴더 유지 | 안정 | 4 | `tests/test_upgrade_safety_net_2137.py`(공개된 모든 릴리스와 그 예약, 맡긴 일, 위임, 폴더 권한) | 설치본의 업그레이드는 기록되지 않았다. |
| | 백업, 복원, 데이터를 남기는 삭제 | 안정 | 4 | `tests/test_backup_scripts.py`, `tests/test_uninstall.py` | 백업에는 자격 증명, 로그인 세션, 폴더 권한이 빠진다. |
| 기억 | 사실 저장, 정정, 되돌리기, 정확한 삭제 | 안정 | 4 | `tests/test_memory_save_undo.py`, `tests/test_owner_forget.py` | 얼마나 잘 떠올리는지는 모델에 달렸다. |
| | 기억 내보내기·가져오기(Still 묶음) | 안정 | 4 | `tests/test_memory_interchange_38.py` | 다른 도구의 묶음은 확인하지 않았다. |
| | 밤마다 하는 되돌아보기, 꿈, 교훈, 주제별 정리 | 실험 | 4 | `tests/test_owner_model_dream.py`, `tests/test_working_lessons.py` | 오프라인 재생뿐이며 실사용 정확도는 주장하지 않는다. |
| 대화 | 터미널과 로컬 웹 앱(설정) | 안정 | 4 | `tests/test_terminal_surface.py`, `tests/test_settings_ui.py` | |
| | Telegram, Slack, Mattermost | 안정 | 3 | `tests/test_telegram_transport_121.py`, `tests/test_slack_surface.py`, `tests/test_mattermost_surface.py` | 실제 계정에서의 관찰은 기록되어 있지 않다. |
| | iMessage | 실험 | 3 | `tests/test_imessage_surface.py` | Mac 한 대와 macOS 한 버전에서만 확인했다(기록 0.9.0). |
| | 시작한 일의 중지와 정정 | 안정 | 4 | `tests/test_stop_ends_running_work_2214.py`, `tests/test_steer_running_work.py` | 승인이 필요 없는 변경은 중지를 읽기 전에 코드 실행에서 나갈 수 있고, 어떤 말이 중지인지 판단하는 동안 결제는 기다리지 않는다. |
| AI 선택 | 메인 AI 고르기와 바꾸기(Codex, Claude Code, 직접 API) | 안정 | 4, 6 | `tests/test_main_ai_routes.py`, `tests/test_main_ai_switch_2139.py`, `tests/test_subscription_engines.py`, 샌드박스 `evals/records/1429-ai-switch/` | 답의 품질은 모델마다 다르며 약속하지 않는다. |
| | Grok 경로, 여러 AI 함께 쓰기 | 실험 | 4 | `tests/test_grok_judgment.py`, `tests/test_combined_ai_1425.py` | 함께 쓰면 결과가 좋아진다는 측정은 없다(기록 0.9.0). |
| 연결 | Google Drive·Gmail 읽기, Gmail 정리, Calendar 변경 | 안정 | 3 | `tests/test_gmail.py`, `tests/test_calendar.py`, `tests/test_google_drive_connect.py` | Gmail 발송은 지원하지 않는다. |
| | 읽기 폴더, 한 번 확인한 뒤의 넓은 폴더 | 안정 | 4 | `tests/test_folder_grants.py`, `tests/test_broad_folder_grants.py` | |
| | 주인이 확인한 MCP 서버 | 안정 | 3 | `tests/test_mcp_setup.py`, `tests/test_mcp_sdk_bridge.py` | |
| | 회사 모드와 지정한 사내 호스트 | 안정 | 3 | `tests/test_work_mode.py` | 망 분리가 아니다. |
| | macOS 브라우저(WebKit, 저장된 로그인) | 안정 | 3 | `tests/test_browser_webkit.py` | 어떤 웹사이트도 보장하지 않는다. 실제 엔진 시험은 `AGENTOS_REAL_BROWSER_TESTS=1`인 Mac에서만 돈다. |
| | Linux 브라우저(Chromium), 휴대전화 로그인 연결 | 실험 | 3 | `tests/test_linux_browser_setup.py`, `tests/test_browser_worker_chromium.py`, `tests/test_phone_input.py` | 실제 Ubuntu 데스크톱 세션이나 실제 휴대전화 로그인은 기록되어 있지 않다(기록 0.6.0). |
| | A2A로 다른 AI 에이전트와 대화 | 실험 | 3 | `tests/test_a2a_peers.py`, `tests/test_a2a_compatibility.py` | 실제 외부 에이전트는 기록되어 있지 않다(기록 0.6.0). |
| 일과 승인 | 결과가 큰 행동의 승인(정확한 한 번, 무엇을 덮는지 함께 표시) | 안정 | 4 | `tests/test_action_bound_approvals_619.py`, `tests/test_approval_says_what_2125.py`, `tests/test_approve_together_2223.py`, `tests/test_ended_approval_asked_again_2206.py`, `tests/test_declined_step_2293.py` | 거절은 같은 요청 안에서 유지된다. 양식이나 페이지 상태가 바뀌면 다른 단계로 본다. |
| | 결제는 행동마다 주인의 승인이 필요 | 안정 | 3 | `tests/test_payment_autonomy_662.py`(가짜 전송) | 실제 결제는 기록되어 있지 않다. |
| | 자율 결제 모드 | 실험 | 3 | `tests/test_payment_autonomy_662.py` | 이 모드의 실제 결제나 증권 주문은 기록되어 있지 않다(기록 0.6.0, 0.10.0). |
| | 실제 사이트에서의 쇼핑과 장바구니 | 실험 | 6 | 배포 기록 0.9.0 `not_claimed`에 적힌 쇼핑 샌드박스 실행, `tests/test_eval_world_shop.py` | 결과는 사이트와 모델에 달렸고, 맞게 한 일이 일부만 완료로 기록될 때가 있다(#2262). |
| | 알림과 수락한 준비(수정, 일시정지, 재개, 복원) | 안정 | 4 | `tests/test_preparations.py`, `tests/test_restore_recent_cancelled_1542.py` | 예약 실행이 제 몫을 했는지는 모델의 판정이라 틀릴 수 있다. 하루치 실제 실행에서는 거짓 완료가 없었고, 이전 버전은 끝난 실행을 미완료로 자주 판정했다. |
| | 하루 앞선 준비 계획과 밤의 제안 | 실험 | 4 | `tests/test_day_plan_780.py` | 실제 인스턴스에서 품질을 측정하지 않았다(기록 0.7.0). |
| | 번들 스킬, 설치한 스킬, 스킬·패키지 매니페스트 | 안정 | 2, 4 | `tests/test_manifests.py`, `tests/test_agentpackage_v01_schemas.py`, `tests/test_skill_supply.py` | 공개 마켓플레이스와 임의의 제3자 패키지 실행은 제공하지 않는다. |
| 맡긴 일 | 읽고 조사해 보고하는 맡긴 일: 조각, 정산, 중지 | 안정 | 4 | `tests/test_entrusted_lines_798.py`, `tests/test_line_pieces_938.py` | 실제 인스턴스에서 여러 날 측정하지 않았다(기록 0.8.0). |
| | 상시 위임과 손실 한도: 설정, 조회, 좁히기, 취소 | 안정 | 4 | `tests/test_standing_delegations_1704.py`, `tests/test_delegation_caps_1832.py` | 어떤 주문을 허용하는지는 다음 행이다. |
| | 자동매매: 주문을 내는 맡긴 일, 조건 검사, 리허설 | 실험 | 4 | `tests/test_condition_check_orders_1194.py`, `tests/test_line_rehearsal_1274.py`, `tests/test_protective_orders_1851.py` | 모의 재생뿐이다. 매매 결과도, 현재 권한 경로에서 낸 실제 주문도 기록되어 있지 않다(기록 0.10.0). |

제공하지 않는 것: 네이티브 Windows([#33](https://github.com/Jongtae/Still/issues/33)), 공개 에이전트 마켓플레이스, 임의의 제3자 패키지 실행. 배포 기록 근거는 [배포 기록](release-manifest.json)의 `carries`, `observed`, `not_claimed` 항목이다. 절차는 [연결](guide/connections.en.md), [회사 환경](guide/workplace.en.md), [플랫폼](guide/platforms.en.md) 안내를 본다.

### 과거 첫 사용자 감사: 현재 기능표가 아님

아래는 이전 저장소의 synthetic first-user audit [#472](https://github.com/Jongtae/agentos/issues/472)를 보존한 요약이다. 모의 통신 수단을 주입한 검사이며, **실제 외부 제공자 운영은 실행하지 않았습니다.** 성공과 실패는 당시 검사에 관한 기록이지 최신 배포본의 상태가 아니다. 이후 수정이 그 검사의 증거 수준을 바꾸지 않으며, 당시 미해결 항목이 지금도 열려 있다는 뜻도 아니다.

| 영역 | 당시 기록된 근거 |
| --- | --- |
| 설치·시작·재시작 | 로컬의 결정적 첫 사용 경로를 통과했다. 새 기기의 Homebrew·launchd 운영은 별도 관문이었다. |
| 파일 | Synthetic **pass-with-friction**. 지정한 요약·저장·재사용 문구는 동작했고, 자연스러운 저장 표현은 놓쳤다(#481). |
| 메일 | Synthetic **pass-with-friction**. 연결·재인증·검색·재개는 동작했지만 찾은 메일을 대화에서 읽는 경로가 남아 있었다(#473, #478). |
| 일정 | Synthetic **pass-with-friction**. 초안·생성·정정·취소·승인 경로를 검사했고, 조회와 초안 승인에 빈틈이 있었다(#475, #482, #483). 과거 초안 설계의 기록이다. |
| 조사 | Synthetic **pass-with-friction**. 출처가 있는 확인·미확인 결과는 동작했지만 추천 표현과 파일 읽기 직후 요청을 잘못 분류했다(#448, #474). |
| 기억 | Synthetic **pass-with-friction**. 기억·조회·정정·보류 후보는 동작했고, 삭제는 웹에서만 가능했다(#479). |
| 정직한 결과 | 당시 Telegram·저장 수정과 웹·위임의 남은 문제는 이전 저장소 #476, #488, #489, #490, #493, #494의 기록이다. |
| 에이전트 배포 | 스키마와 기준 문서가 있었지만 임의의 제3자 패키지 실행과 공개 마켓플레이스는 입증되지 않았다. |

자율 구매, 임의의 컴퓨터 사용, 범용 웹 검증, 실시간 재고·결제 검증, 임의의 제3자 패키지 실행, 공개 에이전트 마켓플레이스에 대한 **현재 주장은 없다.**

<!-- readme-section:release-illustrations -->
<a id="공개-배포본의-여정-설명"></a>
## 과거 여정 설명 그림

모의 서비스를 사용한 v1 파일·일정 여정을 재구성한 그림이다. 실제 계정 화면이나 현재 설정 안내가 아니다. 특히 그림의 일정 초안·승인 흐름은 위에서 설명한 API 기반 경로보다 앞선 설계다.

![과거 synthetic v1 일정·파일 여정 재구성](assets/readme/hero.ko.png)

![과거 synthetic 첫 사용자 여정](assets/readme/scenes.ko.png)

<!-- readme-section:everyday-scene -->
## 제품 방향

<!-- capability:illustrative-product-direction -->

> **Product direction — 현재 지원 기능을 뜻하지 않습니다.**

> **나:** “평소 쓰던 세제나 괜찮은 대안을 찾아서 전체 비용을 비교하고 구매 준비해줘. 주문하기 전에는 물어봐.”
>
> **Still:** 허용된 맥락을 사용하고 근거를 비교하며, 다음 행동을 준비하고 적용되는 승인 경계를 지킨다.

**이 장면은 product direction을 설명하기 위한 예시이며, 현재 자율 구매나 결제가 제공된다는 뜻이 아닙니다.** 그럴듯한 대화나 개별 동작의 성공만으로 전체 구매 여정이 검증되지는 않는다.

<!-- readme-section:delegation-flow -->
## 일을 맡기는 동안의 통제

지향하는 것은 사용자 권한 안에서 유용한 일을 하고, 결과를 사실대로 알리는 경험이다. 현재 정책이 **모든 쓰기 동작 전에 동일한 확인을 요구하는 것은 아니다.** 사용자 자신의 AI가 기억을 저장하는 경우, 허용된 일정 변경, 제3자의 기억 제안, 결제는 서로 다른 규칙을 따른다. [Secretary Agency](secretary-agency-contract.en.md), [Owner Control](owner-control-contract.en.md), [실행 기준](assistant-execution-contract.en.md)이 그 구분을 정의한다. 문서의 요구사항은 모든 연결에서 집행되었다는 증거와 다르다.

<!-- readme-section:chatbot-difference -->
## 다른 제품 전체를 단정하지 않고 비교하기

Still은 일을 수행하는 AI와 사용자 상태를 분리하려 한다. 모델을 바꿔도 관련 기억·진행 중인 일·권한이 유지되는지, 사용자가 이를 확인하고 고칠 수 있는지, 보고한 결과가 실제 변화와 맞는지로 평가해야 한다. 이는 검증할 설계 목표이지, 모든 호스팅 비서에는 대화 기록만 남거나 다른 제품에는 이런 기능이 없다는 주장이 아니다.

<!-- readme-section:under-the-hood -->
## 구조와 소유

아키텍처는 다음 책임을 구분한다.

`Owner · Context · Memory · Artifact · Capability · Runtime · Grant · Work · Event · Evidence`

[사용자 통제 기준](owner-control-contract.en.md)은 확인, 데이터·목적지 선택, 행동 범위, 권한 회수, 사용자 상태 이전을 정의한다. 백업·복원에서 자격 증명·로그인 세션·폴더 허용은 제외되므로 다시 연결해야 한다. 로컬 설치라고 외부 AI 처리와 원격 서비스의 보관까지 로컬에서 통제하는 것은 아니다.

향후 설치형 에이전트에도 `downloaded != installed != enabled != connected != authorized-for-action`이라는 구분이 적용된다. 패키지·마켓플레이스 설계에는 별도의 구현·격리 근거가 필요하다. [개념 해설](concepts/README.md), [아키텍처](personal-agentos-architecture.en.md), [플랫폼 설계](agent-distribution-platform-foundation.en.md)는 이유와 요구사항을 설명하며 출시된 연동 목록을 대신하지 않는다.

<!-- readme-section:release -->
## 공개 배포본

**Homebrew 패키지는 태그가 붙은 main 커밋의 최신 공개 배포본 `v0.10.0`(2026-12-27)을 설치합니다.** [release manifest](release-manifest.json)에 포함 소스와 로컬 설치 검증을 기록했습니다.

기록된 태그 커밋은 `6d26edfdaeb2f1204dc877d62fa9f9e25cf3059b`다. 배포 파일의 해시와 macOS 포뮬러 검사는 실제 Google·메신저·쇼핑 사용이나 재부팅 뒤 동작을 입증하지 않는다. 이 배포본의 사용자 설치 업그레이드는 아직 기록되지 않았다. 한 줄 설치는 [빠른 시작](QUICKSTART.md)을 따르며, Apple silicon의 Homebrew 설치는 다음과 같다.

```sh
brew tap jongtae/still https://github.com/Jongtae/Still
brew install jongtae/still/agentos
agentos start
```

배포는 [배포 절차](release.en.md)를 따른다. 이 페이지 수정은 새 빌드를 공개하는 작업이 아니다.

<!-- readme-section:license -->
## 라이선스

코드는 [AGPL-3.0-only](../LICENSE)를 사용한다. 이름과 로고에는 [상표 고지](TRADEMARKS.md)가 적용된다. 구체적인 조건은 원문을 따른다.

<!-- readme-section:development -->
## 개발과 검증

이슈·브랜치·PR 자동화는 Still을 만드는 도구이지 사용자를 위한 실행 기능이 아니다. 개발은 [기여자 안내](contributor-onboarding.en.md)와 [CONTRIBUTING](../.github/CONTRIBUTING.md)에서 시작한다. CI는 기록된 리비전에서 수행한 검사를 입증할 뿐 관찰하지 않은 사용자 과제의 성공을 입증하지 않는다. 현황을 수정할 때는 구현과 근거를 명시하고 영어판과 한국어판을 함께 갱신한다.
