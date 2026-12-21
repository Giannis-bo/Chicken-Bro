# 官方炸鸡 QQBot

当前服务原测试群 `1127827451` 及用户于 2026-10-22 授权的 `699343722`，通过群内真实 @ 接收消息。`approvedGroupBindings` 将这两个群号分别绑定到实际收到的 `group_openid`，并与 `allowedGroupOpenIds` 严格匹配。群配置与凭据由云端 root 私有文件管理；QQ 网站 OAuth 属于独立身份入口。

当前命令：`/帮助`、`/状态`、`/角色查询`、`/角色团本查询`、`/角色大米查询`、`/战斗分析`、`/战斗详情-大腿`、`/战斗分析-菜鸡`。角色类结果采用 `markdown_recent3_v1`，战斗类采用 v8 中文证据叙述；明确的命令用法直接回复，其他引导最多调用一次无工具模型。包含排队在内超过 10 秒或线程满载时返回本地命令说明，迟到结果不会重复投递。准确命令语法以 `query_commands.py` 的 HELP 为准。快捷团本编号从实时目录解析。

`/状态` 按发起时间倒序显示本人在本群最近 3 条查询的动作、状态和简短结论，使用北京时间；不足 3 条按实际显示。等待中、查询中、失败和待选择场次分别呈现，用法引导及 `/帮助`、`/状态` 本身不占查询记录。结论读取已保存结果并压缩为一条消息。

保持上述两群白名单，后续新增群须获用户授权；不开放自由 Chat、私聊、主动发送、POE2 或 SimC。`GROUP_DEL_ROBOT` 持久禁用该群，重启或新成员不会恢复授权。[第二群配置与验证](../../artifacts/verification/2026-12-21-architecture/qq-source.md)。

## 存储与验证

`000_schema.sql` 至 `004_group_revocations.sql` 仅用于官方独立数据库，按文件名顺序执行。保留 `qq_channel` 表名兼容现有数据，源码不依赖已退役个人 QQ 模块；不得加入 Web 的产品迁移序列。

云端使用专用测试数据库运行：

```sh
QQ_OFFICIAL_TEST_DSN=postgresql:///chickenbro_qq_official_integration_tests_20261016 npm run test:qqbot
```

测试数据库与当前 Candidate 数据库分离。状态恢复、查询租约、跨群／跨用户隔离、发送不确定状态及撤群均有数据库回归。`probe.py` 用于只读首次事件绑定；不得同时启动第二个实际 sender。

## 部署与恢复

生产发布从 `main` 提取独立的官方制品。两个服务的工作目录和模型配置由各自的 `zzz-refresh-20261218.conf` 指定，基础服务文件要求相应的发布配置非空。准备发布时同时核对目录、覆盖文件内容和运行清单。缺失配置时停止启动，避免误用已下线的旧版本。

三条早期 `deploy_*.py` 命令与绑定旧目录的 `battle_probe.py` 已停用。专项验证见[验证矩阵](../../docs/verification-matrix.md#官方-qqbot-测试群)。发布、回退与撤群保护见[生产手册](../../docs/chickenbro-simc-production-runbook.md#官方-qqbot-测试群)。
