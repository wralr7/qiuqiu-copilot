---
name: qiuqiu-dev
description: 球球大作战 AI 陪玩助手的项目专用研发流程。用于接手任务卡、开展机制研究、训练场/实战标定、实现或验收本项目。强制研究先行、证据分级、版本化配置、实时热路径无 LLM、安全停手和本地提交。
---

# QiuQiu Copilot 研发流程

## 开始前

1. 读取 `STATE.md`、`AGENTS.md` 和当前 `docs/tasks/` 任务卡。
2. 只加载任务相关的 `knowledge/*.yaml`、研究卡和源码；需要复用时查 `docs/research/reuse-register.md`。
3. 确认当前阶段。若任务卡是研究阶段，不启动设备输入、不训练、不运行注入。

## 工作方法

- 先列可验证的交付物和失败条件，再改文件；一次只完成当前任务卡。
- 研究结论写来源、日期、访问证据等级；社区说法不升级成事实；找不到就写缺口和实验方法。
- 技巧卡先于实现：`id / aliases / evidence_level / verified_for_version / preconditions / phases / timings / success / failures / sources / open_questions`。
- 公式、偏移和坐标带版本；历史 19.3.3 资料只作为线索，在 19.6.0 重新验证后才启用。
- 不复制第三方补丁、授权绕过、二进制和 remote vars；只复用有清楚来源的原创实现与经验。
- 实时控制路径不调用 LLM；任何动作要有边界、前置条件、取消和 `stop_all`。
- 证据以测试、日志、截图关键帧和 commit diff 为准。不要把“编译成功”写成“真机验收通过”。

## 交付前

1. 运行任务卡指定的测试/校验；失败就继续修，不先写完成。
2. 更新 `STATE.md`：阶段、改动、测试、阻塞、下一步、commit SHA。
3. 检查 `git status` 与 diff，确认没有密钥、个人 UID/昵称、APK、模型、原始录屏或 `ops/local/`。
4. 本地 `git add` / `git commit`（用户已授权）；除非监工明确要求，不推送 GitHub。
5. 读取 `ops/local/monitor.json`，用 `session_send_message` 向 `lead_session_id` 发不超过 8 行的完成/阻塞报告；不发循环确认，不每改一个文件就报告。

## 并行工作树

- 若任务卡指定了 worktree/分支，只在该目录和分支工作，绝不改动主工作区 `D:\QiuQiuCopilot`。
- 只编辑任务卡分配给你的路径；共享文件由监工整合，除非任务卡明确授权。
- 状态写到当前工作树的 `ops/local/worker-report.md`，不要改主分支的 `STATE.md`。完成后本地提交并向监工汇报。
- 设备访问是独占资源：只有任务卡明确分配设备工作的会话可以使用 ADB/操作手机。

## 报告格式

```text
阶段:
结果:
验证:
未解决/风险:
下一步:
commit:
```
