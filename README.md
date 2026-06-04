# codex-thread-recovery

<p align="center">
  <a href="https://github.com/daoif/codex-thread-recovery/releases">
    <img src="https://img.shields.io/badge/版本-v0.1.0-blue.svg" alt="版本">
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/协议-MIT-orange.svg" alt="开源协议">
  </a>
</p>

<p align="center">
  💬 <a href="https://qm.qq.com/q/AHUKoyLVKg">QQ 交流群：993975349</a>
</p>

`codex-thread-recovery` 是给 Codex / Codex Desktop 使用的 skill，用于让 AI 在续接旧会话时读取本机 Codex 历史会话，并生成适合继续工作的交接摘要。

它适合这些场景：

- 给 AI 一个旧 Codex thread id，让它读取旧会话并继续任务。
- 让 AI 查找“上一个会话”或按标题、关键词找旧会话。
- 旧会话很长时，让 AI 优先读取关键末尾窗口，而不是直接加载完整 transcript。
- 中断、崩溃、换线程后，需要恢复旧任务目标、最后状态、改动文件和测试结果。

## 一句话让 AI 帮你安装

把下面这句话发给 Codex：

```text
请从 https://github.com/daoif/codex-thread-recovery 的最新 Release 下载压缩包，将其中的 codex-thread-recovery 文件夹安装到我的 Codex skills 目录，安装完成后提醒我重启 Codex / Codex Desktop。
```

## 安装

下载 Release 压缩包后，将其中的 `codex-thread-recovery/` 目录放入 Codex skills 目录：

- Windows: `%USERPROFILE%\.codex\skills\codex-thread-recovery`
- macOS/Linux: `~/.codex/skills/codex-thread-recovery`

安装后重启 Codex / Codex Desktop，使 skill 被重新发现。

## 使用

安装后，在 Codex 中直接提出类似请求：

```text
读取这个旧会话继续：<thread-id>
```

```text
帮我找上一个 Codex 会话，继续当时没做完的任务。
```

```text
按标题关键词找一下之前那个部署排查会话。
```

如果你的 Codex 数据目录不是默认位置，可以在请求里补充：

```text
我的 Codex 数据目录是：<codex-home-path>
```

AI 会根据 `SKILL.md` 的流程自动调用 `scripts/codex_thread_recovery.py`。
