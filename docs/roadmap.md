# Chickenbro 路线图

更新于 2026-12-25。炸鸡队长 Web 使用 QQ 登录，提供魔兽世界问答、正式服模拟与 POE2 问答及构筑。官方炸鸡 QQBot 仅在两个授权群提供限定功能。旧版个人 QQ 已退役。

## 已完成

| 能力 | 当前交付 |
| --- | --- |
| 账号与历史 | QQ 网站登录，聊天、图片与模拟记录按账号隔离，跨浏览器读取自己的历史 |
| 任务可靠性与历史 | 模拟失败时队列和任务一起结束，工作通道可分别监测。POE2 导入可排队和刷新后继续查看，打开历史构筑不触发重算。[独立复审与上线验证](../artifacts/verification/2026-12-21-architecture/README.md) |
| 对话体验 | 流式回复、研究进展、截图提问、会话切换与回复状态恢复、回答反馈、七种插画主题 |
| 魔兽世界问答 | 正式服、怀旧服、专家模式、赛季服、历史版本和测试服。按玩家指定版本回答，追问沿用上下文，玩家可随时更正。含版本名的角色链接不会自动切换版本 |
| 研究与日志 | 实时搜索、WCL 战斗视图和窗口统计、跨轮研究范围管理、历史证据复用与按需研究流程；[修复同一玩家跨来源重复计额](../artifacts/verification/2026-09-17-research-player-identity/README.md) |
| 云端模拟 | Raider.IO 角色导入，输出与坦克专精，装备与天赋场景、自定义施法、食物／属性实验及任务对照；[指定阶段初始资源、增益、冷却和短窗口统计](../artifacts/verification/2026-09-20-phase-state-release/README.md) |
| 角色来源与绑定 | Raider.IO 链接或手动名称／服务器／地区（默认国服）；账号最多绑定 3 个角色并恢复当前选择，提交前更新资料；[正式发布与验证](../artifacts/verification/2026-10-16-simc-characters/README.md) |
| 中文报告 | 按构建、技能与召唤物来源显示中文名称，阶段报告按实际展示的技能计算占比。[覆盖与线上读回](../artifacts/verification/2026-12-21-guidance-localization/README.md) |
| 连续实验 | Chat 单轮与跨轮 SimC 任务不限次数，保留任务历史、幂等与账号隔离 |
| 引擎与模型 | GPT-6.3 Astra，推理强度 `xhigh`。正式服 SimulationCraft 采用 `307197486`，对应 `12.1.7.71586`，匹配天赋、装备和中文目录。[升级与验证](../artifacts/verification/2026-12-25-engines/README.md) |
| POE2 构筑与对话 | 独立游戏会话。新导入的正式版构筑使用 [PoB 0.28.0](../artifacts/verification/2026-12-25-engines/README.md)，支持 1.0.1 天赋树、第三武器组和任务奖励节点。已有构筑继续使用保存时的引擎。导入 PoB 分享码查看角色、属性、技能与天赋树，在同一构筑内对比方案，分别导出原始构筑和候选方案，查看对应天赋树。[独立复审与验证](../artifacts/verification/2026-12-18-game-review/README.md) |
| POE2 研究策略 | 复用已有基线与相同方案；Chat 每轮 12 次新计算、每研究 60 个方案／120 次执行，30 方案软提醒；读取、对比和复用不扣额度，Web 手动计算维持原策略 |
| 官方炸鸡 QQBot | 在授权群 `1127827451`、`699343722` 内提供 WoW 角色／团本／大米最近三场查询、WCL 战斗摘要／打得好／菜鸡查询及无工具命令引导。明确用法直接答复，动态引导超时或线程满载时给出本地说明。[验证记录](../artifacts/verification/2026-12-21-guidance-localization/README.md) · [集成与验证](../artifacts/verification/2026-10-16-qqbot-integration/README.md)、[第二群加白与回复验收](../artifacts/verification/2026-12-21-architecture/qq-source.md) |
| 旧版个人 QQ 退役 | NapCat／OneBot 旧版源码及云端专属服务、容器、数据库已清理，独立恢复核验通过；Web QQ 登录与官方 QQBot 保留。[退役记录](../artifacts/verification/2026-10-16-retire-legacy-qq/README.md) |
| 运营与质量 | [魔兽／POE2 独立只读运营统计及对话用户去重](../artifacts/verification/2026-09-21-admin-games/user-cohorts/README.md)、反馈归集、Badcase 通用修复与条件发布流程。[9 月联合发布私有副本已对账](badcase-workflow-operations.md#保留与独立处置对账) |

当前部署和恢复步骤见[运行手册](chickenbro-simc-production-runbook.md)，历次发布见[项目状态](project-state.json)，功能合同见[架构](chickenbro-simc-architecture.md)。

## 正在推进

- [Badcase 持续改进](plans/2026-09-08-badcase-workflow.md)：根据实际反馈定位通用问题，完成限定验证后按授权发布。

## 后续

- **POE2 后续能力**：图上编辑天赋、精确制作概率与更完整资料映射待后续范围确认。

- **模拟资料完整性**：补齐制造／特殊装备版本、附魔品质效果、完整首领阶段及部分饰品机制的可验证资料，按[跟进条件](plans/2026-09-11-remaining-issues-status.md)推进。
- **复杂研究效率**：根据已有配对评测，优先核对流程读取往返与缓存成本；具体优化范围待确认。[评测记录](../artifacts/verification/2026-09-12-agent-benchmark/README.md)

[计划索引](plans/README.md) · [验证矩阵](verification-matrix.md) · [生产 Runbook](chickenbro-simc-production-runbook.md)
