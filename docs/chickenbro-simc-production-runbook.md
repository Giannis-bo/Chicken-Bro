# Chickenbro 生产 Runbook

适用于 Web/QQ、Chat 和云端 SimC。按当前任务授权及[验证矩阵](verification-matrix.md)操作；Badcase 持续授权范围见[工作流](plans/2026-09-08-badcase-workflow.md)。发布不自动授权新数据删除、依赖安装或基础设施变更。

## 运行身份与配置

操作前核对 `wow-lighthouse` 对应实例、代码/Web 指针、systemd API/Worker 有效工作目录与配置来源、数据库、实际文件和制品哈希。正式库为 `chickenbro_prod`，网站为 `https://www.chickenbro.cloud/`，readiness 为 `/api/v2/health/readiness`；这些是核对入口，不是本次健康证明。

- QQ 服务端配置为 `WOW_QQ_APPID`、`WOW_QQ_APP_KEY`、`WOW_QQ_REDIRECT_URI`，部署记录使用 root/0600 `/etc/chickenbro-qq.env`；正式 callback 为 `https://www.chickenbro.cloud/api/v2/auth/qq/callback`。不打印秘密值、DSN 或 token。
- 核对当前实际启用的 Codex、Chat 持久化、compiler、引擎与管理员配置；不从旧发布目录名推断当前版本。`WOW_ADMIN_USER_ID` 必须是经核验的内部 QQ owner，不能用昵称、QQ 数字或固定测试账号代替。
- Web 只保留一套[双游戏验收环境](test-account-login.md)，从服务器回环或 SSH 隧道访问。正式 QQ 登录回调保持原地址。旧站及其 API 已[下线封存](../artifacts/verification/2026-12-18-test-retirement/README.md)。

## 发布流程

1. 绑定本次源码、实际生产基底、完整差异、配置和逐文件制品清单，排除其他任务 WIP；运行受影响测试，准备旧代码/Web、精确 drop-in 清单及可核验恢复材料。
2. 在隔离 Candidate 验证受影响合同与真实业务，记录未覆盖项。涉及数据库迁移时先验证前后版本兼容与恢复方案，不能仅依赖应用回退。
3. 使用本批受审查且哈希固定的执行器。在发布锁内重查基底，有界等待 Chat execution、SimC 与队列安全排空；不能为了窗口强杀任务。
4. 按清单切换受控文件或指针，API/Worker 同时加载匹配源码与配置，Web 与接口合同一致。readiness 后继续核对真实业务、公网 Web 文件和系统有效配置。
5. 在事先固定的错误、延迟、队列阈值及观察时长内完成验收。保存本次运行身份、真实回执和独立语义结论；不以重启、HTTP 200 或脚本成功代替业务通过。

## 失败与恢复

先核对本批发布锁与当前身份，再按本批 manifest 恢复旧文件或指针、移除仅本批新增的 drop-in。恢复后重新核对 API/Worker/Web、配置和真实业务。若目标已被其他发布改变或恢复失败，停止继续切换并报告。

保护在途任务和新增写入。应用回退不等于数据库回退；不得用旧 dump 覆盖生产新数据，也不能随意撤销已应用迁移。Worker 中断依租约明确失败，不承诺恢复模型会话。记录失败、恢复结果与未验证范围，失败批次不盲重发。

## 数据与文件处置

每次删除使用本次明确授权的精确清单，不重放历史清理脚本或借用历史无备份授权。

- 核对目标 owner/provider、外键、JSON 任务引用、队列与图片；确认无活动 Chat、execution、SimC 或 lease，且不会继续产生目标业务。
- 删除前建立私有恢复材料，独立恢复到隔离环境并核对。最终事务重查清单与活动状态，按实际依赖顺序处置，保留审计、usage 和应保留记录的前后核验。
- 恢复数据时先在隔离库核对备份、清单与当前键冲突，再按明确方案恢复目标记录，不覆盖其他用户新写入。
- 到期私有副本遵循[保留与对账流程](badcase-workflow-operations.md#保留与独立处置对账)；生产数据、源码、发布 manifest 与恢复材料不因同目录存放而连带删除。

## 发布记录

操作前通过[项目状态](project-state.json)定位所需批次，再读取对应 manifest、执行器与恢复材料，核对实际生产指针。

| 日期 | 已交付内容 | 批次证据 |
| --- | --- | --- |
| 2026-12-25 | 正式服 SimC 307197486、PoB 0.28.0 和四版图集 | [发布与恢复](../artifacts/verification/2026-12-25-engines/README.md) |
| 2026-12-24 | 正式服 SimC 71586、PoB 0.27.0 和三版图集 | [发布与恢复](../artifacts/verification/2026-12-24-engines/README.md) |
| 2026-12-21 | 旧测试入口停用、配置合并、可恢复归档和三组服务更新 | [维护与核验](../artifacts/verification/2026-12-21-maintenance/README.md) |
| 2026-12-21 | 官方 QQBot 引导回复时限、SimC 中文名称和阶段报告读回 | [验证与回退](../artifacts/verification/2026-12-21-guidance-localization/README.md) |
| 2026-12-21 | 双游戏队列、SimC 终态、POE2 异步导入、历史分页及官方 QQBot 监测 | [复审、验收与恢复](../artifacts/verification/2026-12-21-architecture/README.md) |
| 2026-12-18 | Web 复审修复、构筑导出一致性和隔离站回退演练 | [复审记录](../artifacts/verification/2026-12-18-game-review/README.md) |
| 2026-12-18 | 魔兽世界多版本问答、SimC 71535、POE2 双引擎、Codex 0.179.0、GPT-6.3 Astra xhigh 与 www 证书 | [版本与恢复记录](../artifacts/verification/2026-12-18-game-refresh/README.md) |
| 2026-10-16 | SimC `12.1.5.70391`、绑定目录与多线程动作采样修复 | [升级与修复](../artifacts/verification/2026-10-16-simc-update/repair/README.md) |
| 2026-10-09 | SimC 引擎与匹配目录更新，游戏构建 `12.1.0.69933` | [引擎与目录](../artifacts/verification/2026-10-09-simc-update/README.md) |
| 2026-09-17 | 已采样玩家跨来源身份与额度复用 | [玩家身份修复](../artifacts/verification/2026-09-17-research-player-identity/README.md) |
| 2026-09-15 | SimC 引擎与匹配目录更新，游戏构建 `12.1.0.69814` | [引擎与目录](../artifacts/verification/2026-09-15-simc-update/README.md) |
| 2026-09-14 | Chat 连续模拟不限任务次数 | [连续模拟](../artifacts/verification/2026-09-14-simc-quota/README.md) |
| 2026-09-13 | 鸡哥直接结论表达 | [回答表达](../artifacts/verification/2026-09-13-direct-conclusions/README.md) |
| 2026-09-12 | 核心规则与按需研究流程 | [研究流程](../artifacts/verification/2026-09-12-agent-skills/README.md) |
| 2026-09-11 | Web 会话返回后恢复回复状态 | [会话状态](../artifacts/verification/2026-09-11-chat-return-state/README.md) |

恢复须使用目标批次的固定 manifest，并确认当前运行身份满足执行器前置条件。引擎及绑定目录共同变更时，恢复也需共同核对；具体恢复验证范围见相应记录。

## 当前 Web 与计算引擎（2026-12-25）

正式站和验收站运行 `engines-20261225-9ad719296885a0c4`，前端目录分别带 `-production` 与 `-candidate`。应用和两个 Web 包均按[文件清单](../artifacts/verification/2026-12-25-engines/delivery.json)核对。生产 PoB 配置来自 `/etc/chickenbro-poe2-20261225.env`，验收站由启动模块固定同批引擎和独立库。SimC 的 `current` 与 `candidate-20261225` 均指向 `3071974863886fe9e79f88f6c6b2dad9f69034e3`。构建 H5 时设置 `WOW_POE2_TREE_ART_ROOT` 为四版图集的父目录。当前图集位于云端 `/opt/chickenbro-candidates/engines-20261225/work/poe2-tree-art`。官方 QQBot 沿用 12 月 21 日章节的独立部署。

以下命令只读验证正式站，验收站将 `production` 改为 `candidate`。命令校验归档摘要，再按归档内的清单复核执行器，并检查当前运行身份、旧制品和就绪情况。

```bash
set -eu
root=/var/lib/chickenbro-engines-20261225
tools=$root/tools-aebec5dc2dd142ce
pin=9ad719296885a0c438382be50af3460df60973c751b9b63cda1afa545d8fe12a
echo "aebec5dc2dd142cec9bfaa623ecbd81542ba70b75529980a8a3c830279d42c67  $tools.tar" | sudo sha256sum -c -
sudo bash -ec 'cd "$1" && tar xOf "$1.tar" SHA256SUMS | sha256sum --quiet -c -' _ "$tools"
sudo /opt/chickenbro-runtime/bin/python -I -B "$tools/release.py" verify "$pin" production
```

需要回退且本批仍在运行时，将最后一行的 `verify` 改为 `rollback`。执行器持有应用、SimC 双锁，等待 Chat、模拟与构筑队列排空后停止入口和消费者。它只恢复所选站点的应用、配置和 H5，正式站同时恢复 SimC 指针与标记。上版应用为 `engines-20261224-ab90b0a00c5eb16f`，H5 对应同名目录和站点后缀。回退会同时切回 SimC `6555dfdac` 和 PoB 0.27.0。上版无法重算用 0.28.0 新建的构筑，保留新增数据和引擎。回退后用专用测试账号检查原构筑、历史报告和队列。两库备份与隔离还原核对记录保存在本机 `/var/lib/chickenbro-engines-20261225/9ad719296885a0c4/recovery`，禁止用备份覆盖在线库。

## 历史 Web 与计算引擎（2026-12-24）

本节仅适用于回退至 12 月 24 日的站点。当时正式站和验收站运行 `engines-20261224-ab90b0a00c5eb16f`，前端目录分别带 `-production` 与 `-candidate`。应用和两个 Web 包均按[文件清单](../artifacts/verification/2026-12-24-engines/delivery.json)核对。生产 PoB 配置来自 `/etc/chickenbro-poe2-20261224.env`，验收站由启动模块固定同批引擎和独立库。SimC 的 `current` 与 `candidate-20261224` 均指向 `6555dfdacb616da4e57ae7e8e7b064d7cb4e3362`。构建 H5 时设置 `WOW_POE2_TREE_ART_ROOT` 为三版图集的父目录。当前图集位于云端 `/opt/chickenbro-candidates/engines-20261224/work/poe2-tree-art`。官方 QQBot 沿用下一节的独立部署。

以下命令只读验证正式站，验收站将 `production` 改为 `candidate`。命令校验归档摘要，再按归档内的清单复核执行器，并检查当前运行身份、旧制品和就绪情况。

```bash
set -eu
root=/var/lib/chickenbro-engines-20261224
tools=$root/tools-d7a814ffee9c5a52
pin=ab90b0a00c5eb16f16e364fd17bd0844ecbf11933229791f0dc3700984477593
echo "d7a814ffee9c5a52b200c83f23d4198e451c6bb09bf9e6162800fd1f6630564b  $tools.tar" | sudo sha256sum -c -
sudo bash -ec 'cd "$1" && tar xOf "$1.tar" SHA256SUMS | sha256sum --quiet -c -' _ "$tools"
sudo /opt/chickenbro-runtime/bin/python -I -B "$tools/release.py" verify "$pin" production
```

需要回退且本批仍在运行时，将最后一行的 `verify` 改为 `rollback`。执行器持有应用、SimC 双锁，等待 Chat、模拟与构筑队列排空后停止入口和消费者。它只恢复所选站点的应用、配置和 H5，正式站同时恢复 SimC 指针与标记。上版为 `arch-20261221-456a9464bce445b6-m`，Web 制品来自 `arch-20261221-b98c825f666801c5-a`。回退后检查旧服务运行身份、原构筑和模拟报告。0.26.0 后端不能重算由 0.27.0 新建的构筑，保留所有新增数据及三套引擎。两库备份与隔离还原核对记录保存在本机 `/var/lib/chickenbro-engines-20261224/ab90b0a00c5eb16f/recovery`，禁止用备份覆盖在线库。

## 上一版 Web 和当前官方渠道（2026-12-21）

本节的 Web 指令仅适用于回退至 12 月 21 日后。该批正式站和验收站共用 `/opt/chickenbro-releases/arch-20261221-456a9464bce445b6-m`。官方 QQBot 单独更新到 `/opt/chickenbro-qq-official-releases/arch-20261221-8b1d216a932f0390-u`，见[官方配置发布回执](../artifacts/verification/2026-12-21-maintenance/official/release.json)。两套 H5 保留 `arch-20261221-b98c825f666801c5-a` 的独立构建。对照[发布回执](../artifacts/verification/2026-12-21-maintenance/release.json)、[逐文件清单](../artifacts/verification/2026-12-21-maintenance/delivery.json)和[维护记录](../artifacts/verification/2026-12-21-maintenance/README.md)核对运行身份。

- 正式站 API 和 Worker 的基础单元与仓库 `server/chickenbro-api.service`、`server/chickenbro-worker.service` 一致。核对有效的持久化、QQ、代理、管理、引擎和模型配置时，还要检查 systemd 加载顺序。只检查字段是否存在和受保护的指纹，禁止将环境内容附在记录里。
- 验收站使用 `chickenbro-poe2-candidate-api` 和 `chickenbro-poe2-candidate-worker`。主机要求发布覆盖文件存在，由它绑定源码路径和 PYTHONPATH。仓库里的 `server/chickenbro-poe2-candidate-*.service` 是模板，`@RELEASE@` 须由已验证的版本名替换。现有主机保留受控的覆盖文件。旧站的服务屏蔽、数据库连接禁用与 410 路由继续保留。
- 运行时依赖仍使用 `/opt/chickenbro-candidates/poe2-20260918/runtime`。云端已有的构建依赖、双引擎样例和源码输入见维护记录。核对进程、定时器、符号链接、构建脚本和回退链后才可判断旧目录的用途。

以下命令只核验恢复条件。先确认没有其他发布和观测任务占用发布锁。Web 目标可选 `production` 或 `candidate`，官方 QQBot 使用下一段独立命令。把 `check-recovery` 换成 `verify` 可核验当前进程和制品。

```bash
set -eu
runner=/var/lib/chickenbro-architecture-20261221/exec-4899754012475cd6/chb-arch-prepare-3e52a96d94.py
echo "0bade398ce59656c42b689aa958c8822f750f7ba6b467831d4668d848caec80b  $runner" | sudo sha256sum -c -
target=production
label=arch-20261221-456a9464bce445b6-m
pin=48e4f17b569de6823d290166865b228aad1192c732abd939c5f39f5a6252babe
sudo /opt/chickenbro-runtime/bin/python -I -B "$runner" check-recovery "$label" "$pin" "$target"
```

官方 QQBot 的两份基础服务文件只从发布覆盖文件读取工作目录。缺少配置时不启动。核对[官方文件清单](../artifacts/verification/2026-12-21-maintenance/official/delivery.json)后执行以下命令。不要复用 Web 的执行器。

```bash
set -eu
runner=/var/lib/chickenbro-architecture-20261221/exec-c0b2153209dfe255/chb-arch-prepare-5eac762bbd.py
echo "c7e23ddb57960eed36dad024a4fcd26a7e3ed32073c8f2f06f2f4ec9dbe1f299  $runner" | sudo sha256sum -c -
label=arch-20261221-8b1d216a932f0390-u
pin=7c94dde06f5acce1cbefa4622afc2dce261236cf394a3866ebf3ce4419c93617
sudo /opt/chickenbro-runtime/bin/python -I -B "$runner" check-recovery "$label" "$pin" qqbot
```

经授权并核验目标、空队列和恢复条件后，可用对应执行器对该目标执行 `rollback`，再运行 `previous`。官方服务会恢复更新前的两个基础单元及覆盖文件，工作目录由覆盖文件指向 `arch-20261221-456a9464bce445b6-m`。Web 代码恢复到 `arch-20261221-8ae8eb63a653bfd4-q`，保留整理后的服务配置、两套 H5 和所有业务新写入。复核会话隔离、任务历史、报告指标和渠道状态。单群撤销须先确认另一群仍获授权，仅走 `check-recovery-remaining`、`rollback-remaining` 和 `previous-remaining`，保留已撤销状态。旧配置和旧目录的恢复另见[维护记录](../artifacts/verification/2026-12-21-maintenance/README.md)，不得直接覆盖运行目录。

## 历史引导与中文报告发布（2026-12-21）

以下身份与命令对应配置整理之前的版本，仅供追溯。

正式站与验收站共用后端 `/opt/chickenbro-releases/arch-20261221-8ae8eb63a653bfd4-q`。官方 QQBot 使用 `/opt/chickenbro-qq-official-releases/arch-20261221-8ae8eb63a653bfd4-q`，仍限原两个授权群。两套 H5 保持上一批的独立路径，未新增迁移。对照[运行记录](../artifacts/verification/2026-12-21-guidance-localization/release.json)与[制品清单](../artifacts/verification/2026-12-21-guidance-localization/delivery.json)核实服务和源码。

默认核验正式站恢复条件。目标可选 `production`、`candidate` 或 `qqbot`。将 `check-recovery` 改为 `verify` 可核验激活后的进程、配置和运行版本。

```bash
set -eu
runner=/var/lib/chickenbro-architecture-20261221/exec-95ccb410add33153/chb-arch-prepare-eaa7e16768.py
echo "7295dec4d7cb5566081f56353945562341ba9e8493a6c22c9517a8784fb3082f  $runner" | sudo sha256sum -c -
target=production
label=arch-20261221-8ae8eb63a653bfd4-q
pin=8de7274d5dd8903db35ffa52a3066fcdda1113fddb79034da3ec3efb15fbc574
sudo /opt/chickenbro-runtime/bin/python -I -B "$runner" check-recovery "$label" "$pin" "$target"
```

经授权回退时，确认本目标和恢复检查通过后，将动作换成 `rollback`。恢复到 `arch-20261221-b98c825f666801c5-a` 对应后端或官方程序，保留 H5 和业务新写入。再执行 `previous`，核对用户隔离、历史指标、队列和网关。回退会恢复原引导策略及中文目录。只在隔离环境恢复数据库备份，禁止覆盖线上数据。

若切换期间发生单群撤销，须先确认原另一授权群有效，按顺序使用 `check-recovery-remaining`、`rollback-remaining`、`previous-remaining` 核验和恢复官方服务，持久保留撤群状态。禁止使用单群恢复命令部署新版本。

## 历史架构发布（2026-12-21）

以下记录仅适用于当时的服务身份。

正式站和双游戏验收站共用后端 `/opt/chickenbro-releases/arch-20261221-b98c825f666801c5-a`，两套 H5 分别使用正式站和验收站的路径前缀。官方 QQBot 运行于 `/opt/chickenbro-qq-official-releases/arch-20261221-b98c825f666801c5-a`，仍限两个已授权群。对照[上线记录](../artifacts/verification/2026-12-21-architecture/release.json)和[逐文件清单](../artifacts/verification/2026-12-21-architecture/delivery.json)核对实际指针、配置、进程和摘要。

以下只读命令默认核验正式站的恢复条件。目标可选 `production`、`candidate` 或 `qqbot`。在执行器和清单均匹配时，将动作改为 `verify` 可核对激活记录和服务身份。该动作会检测中途的进程更换。

```bash
set -eu
runner=/var/lib/chickenbro-architecture-20261221/exec-886de7df1f5a4125/chb-arch-prepare-29fd3a6495.py
echo "d57f3d808e8133da11db7a2e4c9c51672ae3197d3d22ddb620b0cf152735386d  $runner" | sudo sha256sum -c -
target=production
label=arch-20261221-b98c825f666801c5-a
pin=9a90ec453e688a4d16f368a3d7ad8fa66ee6a7b325c91ade5f4e7eb31f5ade15
sudo /opt/chickenbro-runtime/bin/python -I -B "$runner" check-recovery "$label" "$pin" "$target"
```

经授权回退时，先决定本次目标，在同一条命令中将 `check-recovery` 换为 `rollback`。切换中断、服务已停和有待处理任务时都应先核验指针与原配置。脚本在双锁内先停入口，再停消费者，核实退出和租约后接续已知格式的工作。遇到未知格式、指针漂移或持续活跃的租约时，保留现场排查。其他站点可独立恢复。已回退同包再次发布时按[操作说明](../artifacts/verification/2026-12-21-architecture/README.md)在目标名后追加对应的 `retryN`。

Web 保留增量迁移 0022 和上线后的业务写入。回退目标为旧 H5 与 `arch-20261221-b98c825f666801c5-a-compat`。兼容包保留本版 POE2 模块以接续异步导入和重放键，该模块自身故障须另行修复。官方渠道回退到 `/opt/chickenbro-qq-official-releases/refresh-20261218`，保留官方数据库和撤群记录。禁止将 Web 迁移应用到官方库，禁止补发未确认的消息。

若官方渠道切换期间发生撤群，常规切换会中止。保留撤群记录与禁用状态。仅在确认原授权的另一群仍有效时，按[单群恢复说明](../artifacts/verification/2026-12-21-architecture/README.md#切换时发生撤群)执行专用检查与恢复。

常规恢复后执行 `previous` 核对相应服务、H5 和指针，再读取已知账号的历史记录、正数模拟指标及实际构筑，核对排队请求和重放键。独立恢复库仅供检查，禁止将旧备份覆盖到现网。历史发布命令仅适用于对应版本。

## 历史双游戏运行环境（2026-12-18）

旧验收服务下线后，当时的模型进程为正式站、双游戏验收站、官方机器人各两个。下面的只读核验覆盖这三组、制品和两站回退目标。原 `v6` 的普通 `verify` 仍依赖已退役的两组服务，按当时版本归档。原 `check-recovery` 和针对单站的回退路径已独立核对。

```bash
set -eu
checker=/var/lib/chickenbro-retire-web-20261218/verify_active.py
echo "7758df291fff37b27bf2be489f63b330dbe3ed93a98836869cc0ba91ab41abe5  $checker" | sudo sha256sum -c -
sudo /usr/bin/python3 -E -s -B "$checker"
```

当时 Web 与 POE2 隔离站共用后端 `review-20261218-baa9feeb576e7cf2` 和分开的 H5。直接恢复目标为 `review-20261218-92b6dfe7ebc712d4`，此前 `refresh-20261218-d9bf0ad1e1fe6fd8` 也保留。两个复审批次使用相同 H5，v6 只调整天赋树读取与引擎排队预算。参见[本轮清单](../artifacts/verification/2026-12-18-game-review/release.json)与[执行器](../artifacts/verification/2026-12-18-game-review/run_review.sh)。

双锁范围内先核验目标版本、服务及环境文件、队列、数据库和运行身份，停止入口后再次排空工作。回退可处理已停服务。systemd 等待自动重启时仍要显式停止并核实主进程与控制进程均已退出。环境文件发生变化时先核对变更来源和目标库，禁止按未知绑定启动。回退仅恢复所选站点的 API、Worker 和 H5，保留新写入。其他站点、模拟引擎、模型、证书和 QQBot 保持原状。

以下命令仅适用于当时的 `v6`，默认只核验正式站。按目标环境改用 `candidate` 或 `production`。确认需要恢复时，在同一份已核验脚本上将 `check-recovery` 改为 `rollback`。恢复后核对 `v5` 运行目录、目标站 H5、就绪状态、历史构筑和已知正数模拟结果。

```bash
set -eu
runner=/var/lib/chickenbro-refresh-20261218/review-tree-0902/operator-v6/run_review.sh
echo "88dfa03aafe8b1ef1ef1ba3b91fe026428eb0af319c434123f6642920d95640a  $runner" | sudo sha256sum -c -
sudo /bin/bash "$runner" check-recovery production
```

首轮升级批次为 `refresh-20261218-d9bf0ad1e1fe6fd8`。应用基底、工作区增量、两套 H5 和实际进程分别核对。云端私有清单位于 `/var/lib/chickenbro-refresh-20261218/v2`。首次切换已回退并验收，成功批次为 `web-release-r2`。先检查应用就绪、启动包装器已进入目标模块和数据库实际名称，再核对配置。恢复前持有应用和 SimC 双锁，核对清单与待处理任务。仅恢复本批指针和覆盖配置，保留新增构筑和任务数据。

PoB 正式版使用 `3d6df1a6` 和独立编译的 LuaJIT，旧版使用原 `7d6f530c`。后续 H5 构建设置 `WOW_POE2_TREE_ART_ROOT` 指向两个版本的图集父目录，逐文件校验两个目录。服务的 `zzz-refresh-20261218.conf` 最后加载模型文件，生产 API 和 Worker 另加载 `/etc/chickenbro-poe2-20261218.env`。更新模型时检查所有服务的实际二进制、配置和回执。官方机器人有独立的 `chickenbro-official` 配置和固定 CLI 路径。

仅 `www.chickenbro.cloud` 使用本轮签发的证书。Certbot 通过 webroot 校验域名，续期后先验证 Nginx 配置再重新加载。网站应用回退保持有效证书与续期路径不变。

## POE2 首次发布（2026-09-21）

发布源 `77cee1603`，详细身份和验收见[发布记录](../artifacts/releases/2026-09-21-poe2/README.md)。API/Worker 共用现有正式服务，PoB 使用 `/opt/chickenbro-poe2-runtime/7d6f530c`，仅通过两个服务的 `99-poe2-20260921.conf` 增加 `POE2_*` 配置；Lua 动态库环境仅传入 PoB 子进程。

私有恢复包在 `/var/lib/chickenbro/releases/poe2-20260921`，含旧指针、精确文件清单、配置摘要及数据库备份；正式库备份已在独立库恢复并应用新增迁移。回退需先持有发布锁并确认无在途任务，再停服务、恢复清单中的旧 backend/Web 指针、移除本次两个准确命名的 drop-in、reload/start 并验证。保留新增 schema 与发布后业务数据，不用旧备份覆盖生产。未执行正式回退演练。

## 官方 QQBot 测试群

官方服务只处理[两个授权群的限定查询与引导](chickenbro-simc-architecture.md#官方-qqbot-测试群)。部署的 QQBot 运行包和 Web 包分开核验。操作前对照[本批恢复材料](../artifacts/verification/2026-12-21-maintenance/README.md)和[专项验证](verification-matrix.md#官方-qqbot-测试群)。

1. 绑定官方制品清单、发布配置和群授权摘要，核对专库、迁移和受限的恢复包。在独立库验证恢复。官方 SQL 不在 Web 数据库执行。
2. 在发布锁内确认网关与队列空闲。更新官方包时仅重启 `chickenbro-qq-official` 与 `chickenbro-qq-official-worker`。记录 Web 进程、目录和静态文件，核对本步骤没有改变它们。
3. 核对两个授权群的绑定、`queryOnly`、工具禁用、网关连接与最近心跳。遇到撤群时保留禁用状态，按上文单群恢复流程处理。禁止自动扩大范围或发送验证消息。
