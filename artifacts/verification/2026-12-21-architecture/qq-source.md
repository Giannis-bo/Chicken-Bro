# 官方 QQBot 源码核对

2026-12-21 在调整共用接口前，逐文件比对云端 `/opt/chickenbro-qq-official-releases/refresh-20261218` 和当前仓库。两端的 34 份官方模块、SQL、服务文件、探针及依赖清单逐字节一致。[核对清单](qq-previous.sha256) 可从本记录首次提交的根目录使用 `sha256sum -c` 检查。旧发布目录未带的四份历史部署和探测脚本不进入这次运行包。说明文档单独维护。

## 授权和此前交付

- 两个已授权群为 `1127827451` 和 `699343722`。根据 2026-10-22 本地加白记录，第二个群已确认收到回复。群 OpenID 映射仅保存在云端受限配置中。保留原单群配置兼容性，双群需准确匹配两组绑定。撤群后持续禁用。
- 现场运行的 `policy.py`、`query_commands.py`、`query_repository.py` 和 `query_status.py` 及相关测试已单独纳入版本管理。与此次发布无关的历史运行日志、部署记录和本地工作资料保持原状。
- 调整共用接口前，云端私有 PostgreSQL 的 `chickenbro_qq_official_tests` 专库执行 `npm run test:qqbot`，238 项通过，无跳过。线上群没有参与此次测试。
