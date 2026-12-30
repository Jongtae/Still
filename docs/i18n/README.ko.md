<div align="center">

<pre>
   ________________   __ 
  / __/_  __/  _/ /  / / 
 _\ \  / / _/ // /__/ /__
/___/ /_/ /___/____/____/
</pre>

**AI를 바꿔도, 나의 비서는 그대로.**

내 컴퓨터에 설치하는 오픈소스 개인 비서.

[![Latest release](https://img.shields.io/github/v/release/Jongtae/Still?sort=semver&label=release)](https://github.com/Jongtae/Still/releases) [![CI](https://github.com/Jongtae/Still/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/Jongtae/Still/actions/workflows/validate.yml) [![macOS | Linux | WSL2 limited](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20WSL2%20limited-555)](../../docs/QUICKSTART.md) [![License: AGPL 3.0](https://img.shields.io/badge/license-AGPL--3.0--only-blue)](../../LICENSE)

[English](../../README.md) | [한국어](README.ko.md) | [简体中文](README.zh-CN.md) | [日本語](README.ja.md)

[직접 써보기](#빠른-시작) · [지금 할 수 있는 것](#지금-할-수-있는-것) · [내 정보와 권한](#나에게-남는-것) · [피드백 보내기](#문서) · [Engineering](https://jongtae.github.io/Still/engineering/ko.html)

</div>

<!-- readme-parity:v1 -->

<!-- readme-section:hero -->

## AI를 바꿀 때마다, 나를 다시 설명해야 할까요?

**Still은 나에 대한 기억과 진행 중인 일, 맡긴 권한을 일하는 AI와 분리해 내 컴퓨터에 남깁니다.** Codex, Claude Code, 모델 API, Ollama를 연결해 사용할 수 있습니다. 일하는 AI가 바뀌어도, 비서가 이어갈 맥락은 나에게 남습니다.

<p align="center">
  <img src="../../docs/assets/readme/demo/demo-v5.ko.gif" width="800" alt="편집한 실제 대화: 커피 취향 기억, 아마존으로 이어지는 F1 모형 검색, 원두 추천과 로그인 후 장바구니에 관한 답변.">
</p>
<p align="center"><sub>실제 Telegram·브라우저 녹화를 편집했습니다. <a href="../../docs/assets/readme/demo/README.md">녹화 기록</a>.</sub></p>

<details>
<summary>실제로 AI를 바꿔가며 나눈 대화 보기</summary>

Claude Code로 바꾼 뒤 어제의 쇼핑 대화를 묻고, Codex로 바꾼 뒤에는 “스팸 빼 줘.”라고 말합니다. Still은 같은 대화를 이어갑니다.

<p align="center">
  <img src="../../docs/assets/readme/ai-switch/ai-switch-conversation.png" alt="한국어 Telegram 화면 세 장: Claude Code로 바꾼 뒤 이전 장바구니 대화를 기억하고 로그인을 요청합니다. 이후 CJ 스팸 클래식 200g 1개가 있다고 답하면서 일부 단계는 확인하지 못했다고 알립니다. Codex로 바꾼 뒤에는 스팸을 뺐고 22개 상품이 남았다고 답합니다.">
</p>

로그인 링크는 잘라내고 이름은 가렸습니다. [크게 보기](../../docs/assets/readme/ai-switch/ai-switch-conversation.png) · [녹화 근거](../../docs/assets/readme/ai-switch/manifest.json).

*한국어로 진행한 실제 사용자 세션을 편집한 기록입니다. 대화의 연속성을 보여 주며, 장바구니 변경의 독립 검증이나 모든 배포본에서의 재현성을 입증하는 자료는 아닙니다.*

</details>

<!-- readme-section:try-today -->

## 빠른 시작

**macOS, Linux 또는 [WSL2](../../docs/QUICKSTART.md#windows-wsl2)를 사용하는 Windows**와 AI 하나가 필요합니다. Codex, Claude Code, API, 실행 중인 Ollama를 쓸 수 있습니다. AI 구독과 API 사용은 Still과 별도입니다.

[고정된 버전의 설치 스크립트](https://github.com/Jongtae/Still/blob/5cff3a391e991e8b9de9e0285cc3980b25bd2073/scripts/install.sh)를 확인한 뒤, macOS·Linux 터미널 또는 WSL2의 Ubuntu에서 실행하세요.

```sh
curl -LsSf https://raw.githubusercontent.com/Jongtae/Still/5cff3a391e991e8b9de9e0285cc3980b25bd2073/scripts/install.sh | sh
```

터미널에서 AI를 고르고 그 자리에서 대화하거나, 같은 컴퓨터에서 [http://127.0.0.1:8787/](http://127.0.0.1:8787/)을 여세요. **메일, 캘린더, 메신저는 나중에 연결해도 됩니다.** 원격 요청과 예약 작업을 처리하려면 `agentos start`를 켜 두고 컴퓨터가 잠들지 않게 하세요.

<details>
<summary>Apple Silicon Mac에서 Homebrew로 설치하기</summary>

```sh
brew tap jongtae/still https://github.com/Jongtae/Still
brew install jongtae/still/agentos
agentos start
```

Intel Mac에서는 위의 한 줄 설치 명령을 쓰세요. 호환성을 위해 명령 이름은 아직 `agentos`이며, 이 명령으로 Still을 실행합니다.

</details>

**배포 상태:** 두 설치 방법 모두 태그가 붙은 main 커밋으로 빌드한 **v0.11.0**(2026-12-29)을 설치합니다. 데모와 일상 사용 화면은 실제 사용 세션에서 가져온 것으로, 이 배포본을 처음부터 끝까지 검증한 결과는 아닙니다. 구조 그림은 제품 방향을 보여 주는 예시입니다. 정확한 배포 범위와 검증의 한계는 [release manifest](../../docs/release-manifest.json)를 참고하세요.

AI 연결, 첫 작업, Telegram, 백그라운드 서비스, Windows 제약, 업데이트와 제거: [QUICKSTART](../../docs/QUICKSTART.md).

<!-- readme-section:capabilities -->

## 지금 할 수 있는 것

| 하고 싶은 일 | Still이 제공하는 것 |
| --- | --- |
| 다시 설명하지 않고 이어가기 | 저장된 기억과 이전 맥락을 활용합니다. 기억한 내용은 확인하고 고칠 수 있습니다. |
| 다른 AI로 바꾸기 | `/ai`로 바꿉니다. 기억과 작업 기록은 그대로 남습니다. |
| 내 자료로 일하기 | 폴더, Google Drive, Google Calendar, Gmail 검색과 별도로 허용한 메일함 정리. Gmail 발송은 지원하지 않습니다. |
| 웹사이트에서 도움받기 | 내가 로그인한 사이트에서 브라우저 도구를 씁니다. 호환성은 사이트·플랫폼마다 다릅니다. |
| 일하는 도중 요청 바꾸기 | 작업 중에 다른 질문을 하거나 요청을 바로잡을 수 있습니다. |
| 편한 곳에서 대화하기 | 터미널, 브라우저, Telegram, Slack·Mattermost 다이렉트 메시지. |

Still은 계속 개발 중이며, 결과는 모델·권한·웹사이트에 따라 달라집니다. [현재 상태](../../docs/product-status.ko.md)에서 구현된 것, 실제로 관찰한 것, 계획을 구분해 볼 수 있습니다.

<!-- readme-section:ownership -->

## 나에게 남는 것

실제로 일하는 것은 AI입니다. Still은 AI를 바꿔도 사라지지 않아야 할 것을 보관합니다. **기억과 맥락, 끝나지 않은 일, 권한과 승인, 실행 기록**입니다.

**로컬 우선(local-first)이 로컬 전용(local-only)을 뜻하지는 않습니다.** 외부 AI를 쓰면 요청에 필요한 대화와 맥락이 그 제공자에게 전송됩니다. 사용할 폴더와 계정만 연결하세요.

### 권한과 결제

- 연결한 폴더는 쓰기를 허용하지 않으면 읽기 전용입니다. 서비스를 연결한 뒤 모든 변경마다 다시 확인을 받는 것은 아닙니다.
- **기본적으로 결제마다 승인을 받으며, 자율 결제 모드는 꺼져 있습니다.** 켜면 내가 명령하거나 수락한 작업에는 **금액·기간·연결별 한도가 없습니다.** 배포에 포함됐다는 사실이 실제 결제나 증권 주문을 검증했다는 뜻은 아닙니다.
- 일마다 어떤 정보를 사용했고 어디로 보냈는지 기록합니다.
- 비밀번호와 토큰은 대화가 아닌 전용 입력 칸에만 넣으세요.

자율 결제를 켜기 전에 [권한과 결제 안내(영문)](../../docs/guide/permissions.en.md)를, 비밀값은 [보안 안내](../../.github/SECURITY.md)를 참고하세요.

<!-- readme-section:presence -->

## 동작 방식

Still은 비서가 유지할 상태와 요청을 실행하는 AI를 분리합니다. 그래서 AI나 도구가 바뀌어도 하나의 대화가 이어집니다. 설계와 코드, 실험은 [Engineering](https://jongtae.github.io/Still/engineering/ko.html)과 [Research & Evidence](https://jongtae.github.io/Still/engineering/ko.html#research)에서 볼 수 있습니다.

<details>
<summary>아키텍처와 제품 방향 살펴보기</summary>

<picture>
  <source media="(max-width: 600px)" srcset="../../docs/assets/readme/presence-overview.ko.narrow.svg">
  <img src="../../docs/assets/readme/presence-overview.ko.svg" alt="제품 방향을 설명하는 개념도: 소유자의 목표·기억·선호·권한이 전문 관점과 판단 모델에 반영되고, 작업 전반에서 하나의 비서 관계를 유지합니다.">
</picture>

이 그림은 설계 방향입니다. 실제 실행 기록이 아니며, 그림의 모든 역할이 전문 에이전트로 배포됐다는 뜻도 아닙니다. [아키텍처](../../docs/personal-agentos-architecture.en.md) · [Presence](../../docs/presence-experience-contract.en.md) · [왜 만드는가](../../docs/VISION.md).

</details>

<!-- readme-section:conversation -->

## 일상에서 쓰는 모습

*실제 Telegram 대화(한국어 화면)에서 발췌하고 짧은 장면 설명을 붙였습니다.*

장바구니에 대한 답변은 계정 상태를 독립적으로 검증한 기록이 아니며, 담기와 결제는 서로 다른 행동입니다.

<details>
<summary>실제 대화 장면 더 보기</summary>

<picture>
  <source media="(max-width: 600px)" srcset="../../docs/assets/readme/readme-examples-v4.ko.png">
  <img src="../../docs/assets/readme/readme-examples-v4.ko.png" alt="장면 설명을 붙인 실제 Telegram 대화: 커피 취향 기억, 아마존으로 이어지는 F1 모형 검색, Jardin Espresso Blend 500g 1개가 장바구니에 있다고 알리는 답변.">
</picture>

</details>

<!-- readme-section:more -->

## 문서

[QUICKSTART](../../docs/QUICKSTART.md) · [현재 상태](../../docs/product-status.ko.md) · [문서 지도](../../docs/README.md) · [기여 안내](../../.github/CONTRIBUTING.md) · [기여자 시작 안내](../../docs/contributor-onboarding.en.md) · [참고와 감사](../../docs/acknowledgements.en.md)

**써보셨나요?** 어디서 막혔는지, 무엇을 두 번 설명했는지, 내일도 맡기고 싶은 일은 무엇인지 [피드백 양식](https://github.com/Jongtae/Still/issues/new?template=feedback.yml)이나 [Discussions](https://github.com/Jongtae/Still/discussions)에 알려주세요. 인증 정보, 개인 문서, 로그인 링크는 올리지 마세요. 보안 문제는 [SECURITY.md](../../.github/SECURITY.md)의 경로로 알려주세요.

<!-- readme-section:license -->

## 라이선스

[AGPL-3.0-only](../../LICENSE). Still의 이름과 로고에는 [TRADEMARKS.md](../../docs/TRADEMARKS.md)가 적용됩니다.
