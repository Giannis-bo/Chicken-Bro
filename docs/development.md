# 开发指南

先读仓库 [AGENTS.md](../AGENTS.md)、[项目状态](project-state.json)、[路线图](roadmap.md)与[计划白名单](plans/README.md)。产品介绍见根目录 [README](../README.md)。

## 代码入口

| 目录 | 职责 |
| --- | --- |
| `apps/mini-taro/src` | Taro H5 / React Web |
| `packages/api-client/src` | typed API、Web Cookie 与 public 传输 |
| `packages/domain/src` | Chat、SimC、POE2 与登录合同 |
| `server/app` | 身份、双游戏聊天、模拟、构筑、Worker 与 HTTP 适配 |
| `server/migrations/product` | Web PostgreSQL 结构与迁移 |
| `server/app/channels/qq_official`、`server/qq-official` | 官方 QQBot、独立服务与专库 `000`–`004` |
| `scripts` | 构建、验证、Harness 和受控运维 |

## 验证环境与命令

在云端使用已有 Node.js 22、仓库 lockfile 与 Python 运行环境。本地只做文件编辑、Git、清单比对与传输。下载或安装依赖须取得明确授权。系统 Python 缺少 FastAPI 时应选用已有虚拟环境，不把导入失败记为实现测试通过。

按[验证矩阵](verification-matrix.md)选择受影响入口，不把下表当作每次必跑全量清单。

| 影响 | 命令 |
| --- | --- |
| 文档/控制面 | `git diff --check`、`npm run test:control` |
| 后端 | 相关 `python3 -m unittest` 模块，常规集合为 `npm run test:backend` |
| 官方 QQBot 与 POE2 | 按 `scripts/cloud_receipts.py` 选择专项，在各自的云端测试库生成[源码回执](verification-matrix.md#代码与云端专项结果) |
| 数据库 | `npm run test:migration`；管理员聚合另用 `npm run test:admin:postgres` |
| 运维脚本 | `npm run test:ops` |
| Web/共享合同 | `npm run test:taro`、`npm run typecheck`、`npm run lint`、`npm run build:h5` |

PostgreSQL 集成测试需要 `WOW_PG_TEST_DSN_V2` 指向独立测试库，使用 UTF8 并预先创建迁移要求的 `wow_app` 角色。不得指向生产或共享业务数据库。未配置时相关测试会跳过，必须单独记录，不能称为完整迁移验证。

SimC 与 PoB 引擎只在云端运行，不在本机安装或执行。当前 POE2 工作沿用云端执行约定，测试、构建与辅助运行也在云端；本地用于文件编辑、Git 与传输。部署与语义模拟验证按 [验证矩阵](verification-matrix.md)和[生产 Runbook](chickenbro-simc-production-runbook.md)执行。

## Web 预览与 QQ 配置

在云端隔离环境预览 H5。当前仅保留一个[验收站](test-account-login.md)，通过 SSH 隧道打开。旧测试站命令已停用，测试登录只允许 `chickenbro_poe2_candidate`。

QQ 应用使用 `WOW_QQ_APPID`、`WOW_QQ_APP_KEY`、`WOW_QQ_REDIRECT_URI` 三个服务端配置。正式 callback 固定为 `https://www.chickenbro.cloud/api/v2/auth/qq/callback`。AppKey 不得编译进 Web、写入源码或打印到日志。只有已登记的 HTTPS callback 才能参与真实 QQ 授权；localhost 测试使用受控 fake provider，不伪称真实登录。

构建前后检查实际 H5 产物，Web 预览、部署和真实 QQ 验收分别记录。

## 官方 QQBot

发布源码位于 `main`。官方服务和 Worker 与 Web 分开打包，分别核对配置、服务进程和群授权。`npm run test:qqbot` 只在云端专用测试库执行。测试不向群里发送消息。两群范围、引导时限与撤群处理见[架构](chickenbro-simc-architecture.md#官方-qqbot-测试群)。

## POE2 开发入口

在云端构建 H5 时，将 `WOW_POE2_TREE_ART_ROOT` 指向包含 `7d6f530c`、`3d6df1a6`、`fe64d19f` 和 `e149e23a` 四个子目录的图集根目录。按[生产运行手册](chickenbro-simc-production-runbook.md)核对产物中的 `poe2-tree-art`，分别打开抢先体验版、用 0.26 和 0.27 保存的 1.0 构筑以及新导入的 1.0 构筑检查天赋树。

`server/app/poe2` 负责导入、结果、工具、引擎与中文展示；`WebPoe2.tsx` 和 `Poe2PassiveTree.tsx` 负责工作台与只读树。正式服务由 `server/app/main.py` 和 `server/app/worker/main.py` 组合；`server/poe2_candidate_runtime.py` 仅为隔离 Candidate 启动包装器。

Chat 运行提示词与工具边界见[架构](chickenbro-simc-architecture.md#agent-规则工具与限制)。修改 `server/app/chickenbro/agent` 会影响产品行为，不能视为普通文档刷新。具体模块职责见[后端 owners](backend-owner-map.json)。
