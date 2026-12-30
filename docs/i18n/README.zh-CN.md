<div align="center">

<pre>
   ________________   __ 
  / __/_  __/  _/ /  / / 
 _\ \  / / _/ // /__/ /__
/___/ /_/ /___/____/____/
</pre>

**更换 AI，留下你的助手。**

安装在自己电脑上的开源个人助手。

[![Latest release](https://img.shields.io/github/v/release/Jongtae/Still?sort=semver&label=release)](https://github.com/Jongtae/Still/releases) [![CI](https://github.com/Jongtae/Still/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/Jongtae/Still/actions/workflows/validate.yml) [![macOS | Linux | WSL2 limited](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20WSL2%20limited-555)](../../docs/QUICKSTART.md) [![License: AGPL 3.0](https://img.shields.io/badge/license-AGPL--3.0--only-blue)](../../LICENSE)

[English](../../README.md) | [한국어](README.ko.md) | [简体中文](README.zh-CN.md) | [日本語](README.ja.md)

[试试看](#快速开始) · [目前能做什么](#目前能做什么) · [数据与权限](#始终属于你的东西) · [提供反馈](#文档) · [Engineering](https://jongtae.github.io/Still/engineering/zh-CN.html)

</div>

<!-- readme-parity:v1 -->

<!-- readme-section:hero -->

## 每换一个 AI，都要重新介绍自己吗？

**Still 将记忆、进行中的工作和权限保存在你的电脑上，与实际执行任务的 AI 分开。** 你可以连接 Codex、Claude Code、模型 API 或 Ollama。执行任务的 AI 可以更换，助手的上下文始终留在你手中。

<p align="center">
  <img src="../../docs/assets/readme/demo/demo-v5.zh-CN.gif" width="800" alt="经过剪辑的真实对话：记住咖啡偏好、在亚马逊继续搜索 F1 模型、推荐咖啡豆，以及登录后关于购物车的回复。">
</p>
<p align="center"><sub>由真实的 Telegram 和浏览器录屏剪辑而成。<a href="../../docs/assets/readme/demo/README.md">录制说明</a>。</sub></p>

<details>
<summary>查看实际切换 AI 的对话</summary>

切换到 Claude Code 后，用户询问昨天的购物对话；换成 Codex 后，再说“把午餐肉拿掉”。Still 延续的是同一段对话。

<p align="center">
  <img src="../../docs/assets/readme/ai-switch/ai-switch-conversation.png" alt="三张韩语 Telegram 截图：切换到 Claude Code 后，助手回忆之前的购物车对话并请求登录；随后回复有一罐 CJ 经典午餐肉 200g，同时说明部分步骤未能确认；换成 Codex 后，回复已移除午餐肉并剩余 22 件商品。">
</p>

登录链接已裁掉，姓名已模糊处理。[查看大图](../../docs/assets/readme/ai-switch/ai-switch-conversation.png) · [录制清单](../../docs/assets/readme/ai-switch/manifest.json)。

*这是经过剪辑的真实用户会话，界面为韩语。它展示对话延续，不是购物车变更的独立验证，也不能证明该版本在各种情况下都能重现同样的结果。*

</details>

<!-- readme-section:try-today -->

## 快速开始

你需要 **macOS、Linux 或使用 [WSL2](../../docs/QUICKSTART.md#windows-wsl2) 的 Windows**，以及一个 AI：Codex、Claude Code、API，或已经运行的 Ollama。Still 不包含 AI 订阅和 API 用量，需另行准备。

先查看[固定到特定提交的安装脚本](https://github.com/Jongtae/Still/blob/5cff3a391e991e8b9de9e0285cc3980b25bd2073/scripts/install.sh)，再在 macOS、Linux 的终端或 WSL2 的 Ubuntu 内运行：

```sh
curl -LsSf https://raw.githubusercontent.com/Jongtae/Still/5cff3a391e991e8b9de9e0285cc3980b25bd2073/scripts/install.sh | sh
```

在终端中选择 AI，随后直接对话，或在同一台电脑上打开 [http://127.0.0.1:8787/](http://127.0.0.1:8787/)。**邮箱、日历和聊天应用均为可选，不连接也能使用。** 如需接收远程请求或执行定时任务，请让 `agentos start` 持续运行，并避免电脑进入睡眠。

<details>
<summary>在 Apple 芯片的 Mac 上使用 Homebrew</summary>

```sh
brew tap jongtae/still https://github.com/Jongtae/Still
brew install jongtae/still/agentos
agentos start
```

Intel Mac 请使用上面的一行安装命令。为保持兼容性，命令仍叫 `agentos`，启动的就是 Still。

</details>

**发布状态：** 两种安装方式安装的都是从已打标签的 main 提交构建的 **v0.11.0**（2026-12-29）。演示和日常使用画面来自真实使用会话，并非该发行版本的端到端验证；架构图属于产品方向。该版本的具体涵盖范围与验证边界见 [release manifest](../../docs/release-manifest.json)。

AI 连接、首个任务、Telegram、后台服务、Windows 限制、更新与卸载：[QUICKSTART](../../docs/QUICKSTART.md)。

<!-- readme-section:capabilities -->

## 目前能做什么

| 你想做的事 | Still 提供的能力 |
| --- | --- |
| 不再重复解释，直接继续 | 使用保存的记忆和之前的上下文；内容可以查看和纠正。 |
| 换一个 AI | 用 `/ai` 切换，记忆和工作记录保持不变。 |
| 使用自己的资料 | 文件夹、Google Drive、Google Calendar、Gmail 搜索，以及需单独授权的邮箱整理。不支持 Gmail 发信。 |
| 在网站上获得帮助 | 在你登录的网站上使用浏览器工具。兼容性因网站、平台而异。 |
| 工作中改变主意 | 任务进行中可以另外提问，也可以修正原来的请求。 |
| 在习惯的地方对话 | 终端、浏览器、Telegram，以及 Slack、Mattermost 私信。 |

Still 仍在积极开发，结果会因模型、权限和网站而异。[产品状态](../../docs/product-status.en.md)区分已实现、已观察到和计划中的内容。

<!-- readme-section:ownership -->

## 始终属于你的东西

AI 负责实际工作。Still 保存那些不该因更换 AI 而丢失的东西：**记忆和上下文、未完成的工作、权限与批准，以及执行记录。**

**本地优先（local-first）不等于只在本地（local-only）。** 使用外部 AI 时，处理请求所需的对话和上下文会发送给该 AI 的提供方。只连接你打算使用的文件夹和账号。

### 权限与付款

- 已连接的文件夹默认只读，除非你授予写入权限。连接服务后，并非每次更改都会再次征求你的确认。
- **默认情况下，每笔付款都需要单独批准，自主付款模式默认关闭。** 开启后，对于你下达或接受的任务，**没有金额、时间周期或各连接的额度上限。** 该功能虽已包含在发布版本中，但这并不表示真实付款或证券下单已经过验证。
- 每项任务都会记录使用了哪些信息、发送到了哪里。
- 密码和令牌只能填写在专用输入框中，切勿发到聊天里。

开启自主付款前，请阅读[权限与付款说明（英文）](../../docs/guide/permissions.en.md)；密钥处理见[安全说明](../../.github/SECURITY.md)。

<!-- readme-section:presence -->

## 工作原理

Still 将助手需要长期保持的状态与执行请求的 AI 分开，因此更换 AI 或工具后，仍是同一段对话。设计、代码与实验见 [Engineering](https://jongtae.github.io/Still/engineering/zh-CN.html) 和 [Research & Evidence](https://jongtae.github.io/Still/engineering/zh-CN.html#research)。

<details>
<summary>了解架构与产品方向</summary>

<picture>
  <source media="(max-width: 600px)" srcset="../../docs/assets/readme/presence-overview.zh-CN.narrow.svg">
  <img src="../../docs/assets/readme/presence-overview.zh-CN.svg" alt="产品方向概念图：所有者的目标、记忆、偏好和权限影响专业视角与决策模型，同时在工作全过程中维持同一个助手关系。">
</picture>

此图描述预期设计，不是实际运行记录，也不表示图中的每种角色都已作为专业智能体发布。[架构](../../docs/personal-agentos-architecture.en.md) · [Presence](../../docs/presence-experience-contract.en.md) · [为什么做 Still](../../docs/VISION.md)。

</details>

<!-- readme-section:conversation -->

## 日常使用

*节选自真实的 Telegram 对话画面（韩语界面），并配有简短的场景说明。*

关于购物车的回复不是对账号状态的独立验证；加入购物车与付款是两种不同的操作。

<details>
<summary>查看更多真实对话片段</summary>

<picture>
  <source media="(max-width: 600px)" srcset="../../docs/assets/readme/readme-examples-v4.zh-CN.png">
  <img src="../../docs/assets/readme/readme-examples-v4.zh-CN.png" alt="附有场景说明的真实 Telegram 对话：记住咖啡偏好、在亚马逊继续搜索 F1 模型，以及回复购物车中有一件 Jardin Espresso Blend 500g 咖啡豆。">
</picture>

</details>

<!-- readme-section:more -->

## 文档

[QUICKSTART](../../docs/QUICKSTART.md) · [产品状态](../../docs/product-status.en.md) · [文档地图](../../docs/README.md) · [贡献指南](../../.github/CONTRIBUTING.md) · [贡献者入门](../../docs/contributor-onboarding.en.md) · [致谢与参考](../../docs/acknowledgements.en.md)

**试过了吗？** 欢迎通过[反馈表单](https://github.com/Jongtae/Still/issues/new?template=feedback.yml)或 [Discussions](https://github.com/Jongtae/Still/discussions) 告诉我们：在哪里卡住了、哪些事不得不解释两遍、明天还会再让它做什么。不要发布凭据、私人文档或登录链接。安全问题请按 [SECURITY.md](../../.github/SECURITY.md) 的说明报告。

<!-- readme-section:license -->

## 许可证

[AGPL-3.0-only](../../LICENSE)。Still 的名称和标识适用 [TRADEMARKS.md](../../docs/TRADEMARKS.md)。
