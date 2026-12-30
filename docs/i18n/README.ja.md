<div align="center">

<pre>
   ________________   __ 
  / __/_  __/  _/ /  / / 
 _\ \  / / _/ // /__/ /__
/___/ /_/ /___/____/____/
</pre>

**AI を替えても、あなたのアシスタントはそのまま。**

自分のコンピューターで動く、オープンソースのパーソナルアシスタント。

[![Latest release](https://img.shields.io/github/v/release/Jongtae/Still?sort=semver&label=release)](https://github.com/Jongtae/Still/releases) [![CI](https://github.com/Jongtae/Still/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/Jongtae/Still/actions/workflows/validate.yml) [![macOS | Linux | WSL2 limited](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20WSL2%20limited-555)](../../docs/QUICKSTART.md) [![License: AGPL 3.0](https://img.shields.io/badge/license-AGPL--3.0--only-blue)](../../LICENSE)

[English](../../README.md) | [한국어](README.ko.md) | [简体中文](README.zh-CN.md) | [日本語](README.ja.md)

[試してみる](#クイックスタート) · [いまできること](#いまできること) · [データと権限](#手元に残るもの) · [フィードバック](#ドキュメント) · [Engineering](https://jongtae.github.io/Still/engineering/ja.html)

</div>

<!-- readme-parity:v1 -->

<!-- readme-section:hero -->

## AI を替えるたびに、自分のことを説明し直していませんか？

**Still は、記憶、進行中の作業、権限を、作業を実行する AI から切り離して自分のコンピューターに保存します。** Codex、Claude Code、モデル API、Ollama を接続できます。実行する AI が替わっても、アシスタントが引き継ぐ文脈は手元に残ります。

<p align="center">
  <img src="../../docs/assets/readme/demo/demo-v5.ja.gif" width="800" alt="編集した実際の会話：覚えていたコーヒーの好み、Amazon で続けた F1 モデルの検索、豆のおすすめ、ログイン後のカートについての返答。">
</p>
<p align="center"><sub>実際の Telegram とブラウザーの録画を編集しました。<a href="../../docs/assets/readme/demo/README.md">録画についての説明</a>。</sub></p>

<details>
<summary>実際に AI を切り替えた会話を見る</summary>

ユーザーは Claude Code に切り替えた後で昨日の買い物について尋ね、Codex に切り替えた後で「スパム（缶詰）を外して」と頼みます。それでも Still は同じ会話を続けます。

<p align="center">
  <img src="../../docs/assets/readme/ai-switch/ai-switch-conversation.png" alt="韓国語の Telegram 画面 3 枚。Claude Code に切り替えると前のカートの会話を思い出してログインを求め、CJ スパム クラシック 200g が 1 個あると答えつつ未確認の手順を伝えます。Codex に切り替えた後は、スパムを削除し 22 点残ったと返答します。">
</p>

ログインリンクは切り取り、名前はぼかしています。[原寸で見る](../../docs/assets/readme/ai-switch/ai-switch-conversation.png) · [録画マニフェスト](../../docs/assets/readme/ai-switch/manifest.json)。

*韓国語で行った実際の利用セッションを編集した記録です。会話の継続を示すもので、カート変更の独立検証やリリース全体の再現性を証明するものではありません。*

</details>

<!-- readme-section:try-today -->

## クイックスタート

**macOS、Linux、または [WSL2](../../docs/QUICKSTART.md#windows-wsl2) を使う Windows** と、AI が一つ必要です。Codex、Claude Code、API、起動済みの Ollama サーバーを使えます。AI のサブスクリプションと API の利用料は、Still には含まれません。

[固定リビジョンのインストーラー](https://github.com/Jongtae/Still/blob/5cff3a391e991e8b9de9e0285cc3980b25bd2073/scripts/install.sh)の内容を確認してから、macOS・Linux のターミナル、または WSL2 の Ubuntu 内で実行します。

```sh
curl -LsSf https://raw.githubusercontent.com/Jongtae/Still/5cff3a391e991e8b9de9e0285cc3980b25bd2073/scripts/install.sh | sh
```

ターミナルで AI を選び、そのまま話しかけるか、同じコンピューターで [http://127.0.0.1:8787/](http://127.0.0.1:8787/) を開いてください。**メール、カレンダー、メッセンジャーの接続は任意です。** 離れた場所からの依頼やスケジュールした作業を実行するには、`agentos start` を動かしたままにし、コンピューターをスリープさせないでください。

<details>
<summary>Apple シリコンの Mac で Homebrew を使う</summary>

```sh
brew tap jongtae/still https://github.com/Jongtae/Still
brew install jongtae/still/agentos
agentos start
```

Intel Mac では上の 1 行インストーラーを使ってください。互換性のためコマンド名は引き続き `agentos` ですが、起動するのは Still です。

</details>

**リリース状況：** どちらのインストール方法でも、タグを付けた main コミットの **v0.11.0**（2026-12-29）が入ります。デモと日常利用の画面は実際の利用セッションにもとづくもので、この版の一連の動作を検証したものではありません。構成図は製品の方向性を示す例です。正確なリリース範囲と検証の限界は [release manifest](../../docs/release-manifest.json) を参照してください。

AI の接続、最初の作業、Telegram、バックグラウンドサービス、Windows の制限、更新と削除：[QUICKSTART](../../docs/QUICKSTART.md)。

<!-- readme-section:capabilities -->

## いまできること

| やりたいこと | Still が提供するもの |
| --- | --- |
| 説明を繰り返さず続ける | 保存した記憶と以前の文脈を使います。内容は確認・訂正できます。 |
| 別の AI を使う | `/ai` で切り替えます。記憶と作業記録は残ります。 |
| 自分の資料を使う | フォルダー、Google Drive、Google Calendar、Gmail の検索、別途許可した場合のメールボックス整理。Gmail の送信は非対応です。 |
| Web サイトで助けてもらう | ログインしたサイトでブラウザーツールを使います。互換性はサイト・プラットフォームごとに異なります。 |
| 作業中に依頼を変える | 実行中に別の質問をしたり、依頼を訂正したりできます。 |
| 好きな場所で話す | ターミナル、ブラウザー、Telegram、Slack・Mattermost のダイレクトメッセージ。 |

Still は開発中で、結果はモデル、権限、サイトによって変わります。[製品の状況](../../docs/product-status.en.md)では、実装済みのもの、実際の動作を観測したもの、計画中のものを区別しています。

<!-- readme-section:ownership -->

## 手元に残るもの

作業を実行するのは AI です。AI を替えても失いたくない**記憶と文脈、未完了の作業、権限と承認、実行記録**は、Still が保持します。

**ローカルファースト（local-first）はローカル限定（local-only）ではありません。** 外部 AI を使うと、依頼に必要な会話と文脈はその提供元へ送られます。使う予定のフォルダーとアカウントだけを接続してください。

### 権限と支払い

- 接続したフォルダーは、書き込みを許可しなければ読み取り専用です。サービスを接続しても、変更のたびに確認を求めるとは限りません。
- **支払いには、既定で 1 件ごとの承認が必要です。自律決済モードも既定でオフです。** オンにすると、自分が指示または承諾した作業での支払いには、**金額・期間・接続先ごとの上限がありません。** この機能がリリースに含まれていても、実際の支払いや証券注文での動作が検証済みという意味ではありません。
- 作業ごとに、使った情報とその送信先を記録します。
- パスワードとトークンは、チャットではなく専用の入力欄だけに入れてください。

自律決済をオンにする前に[権限と支払いの案内（英語）](../../docs/guide/permissions.en.md)を、秘密情報については[セキュリティの案内（英語）](../../.github/SECURITY.md)を参照してください。

<!-- readme-section:presence -->

## 仕組み

Still は、アシスタントが保持する状態と、依頼を実行する AI を分離します。そのため、AI やツールが替わっても一つの会話が続きます。設計、コード、実験は [Engineering](https://jongtae.github.io/Still/engineering/ja.html) と [Research & Evidence](https://jongtae.github.io/Still/engineering/ja.html#research) で説明しています。

<details>
<summary>アーキテクチャと製品の方向性を見る</summary>

<picture>
  <source media="(max-width: 600px)" srcset="../../docs/assets/readme/presence-overview.ja.narrow.svg">
  <img src="../../docs/assets/readme/presence-overview.ja.svg" alt="製品の方向性を示す概念図：オーナーの目標・記憶・好み・権限が専門的な視点と判断モデルに反映され、作業全体で一つのアシスタントとの関係を維持します。">
</picture>

この図は目指す設計を示しています。実際の動作の記録ではなく、図中のすべての役割が専門エージェントとして提供済みという意味でもありません。[アーキテクチャ](../../docs/personal-agentos-architecture.en.md) · [Presence](../../docs/presence-experience-contract.en.md) · [Still を作る理由](../../docs/VISION.md)。

</details>

<!-- readme-section:conversation -->

## 日常での使い方

*実際の Telegram の会話画面（韓国語）を抜き出し、短い場面説明とともに並べました。*

カートについての返答は、アカウントの状態を別途確認した結果ではありません。また、カートへの追加と支払いは別の操作です。

<details>
<summary>実際の会話をもっと見る</summary>

<picture>
  <source media="(max-width: 600px)" srcset="../../docs/assets/readme/readme-examples-v4.ja.png">
  <img src="../../docs/assets/readme/readme-examples-v4.ja.png" alt="場面説明付きの実際の Telegram 会話：覚えていたコーヒーの好み、Amazon で続けた F1 モデルの検索、Jardin Espresso Blend 500 g が 1 点カートにあると伝える返答。">
</picture>

</details>

<!-- readme-section:more -->

## ドキュメント

[QUICKSTART](../../docs/QUICKSTART.md) · [製品の状況](../../docs/product-status.en.md) · [ドキュメント一覧](../../docs/README.md) · [コントリビューションガイド](../../.github/CONTRIBUTING.md) · [コントリビューター向け入門](../../docs/contributor-onboarding.en.md) · [謝辞と参考](../../docs/acknowledgements.en.md)

**試してみましたか？** どこでつまずいたか、何を二度説明したか、明日もまた任せたい仕事は何かを、[フィードバックフォーム](https://github.com/Jongtae/Still/issues/new?template=feedback.yml)または [Discussions](https://github.com/Jongtae/Still/discussions) で教えてください。認証情報、個人の文書、ログインリンクは投稿しないでください。セキュリティの問題は [SECURITY.md](../../.github/SECURITY.md) の手順で報告してください。

<!-- readme-section:license -->

## ライセンス

[AGPL-3.0-only](../../LICENSE)。Still の名前とロゴには [TRADEMARKS.md](../../docs/TRADEMARKS.md) が適用されます。
