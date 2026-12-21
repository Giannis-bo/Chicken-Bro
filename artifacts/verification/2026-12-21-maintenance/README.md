# 2026-12-21 仓库和部署环境维护

正式站与 SSH 隧道验收站运行 `arch-20261221-456a9464bce445b6-m`。官方 QQBot 在共同更新后，独立切换到 `arch-20261221-8b1d216a932f0390-u`。两套 H5 各自保留 `arch-20261221-b98c825f666801c5-a` 的构建。数据库没有新增迁移，两个授权群范围保持不变。

## 官方服务配置补充更新

- [打包脚本](official/package_units.py)从 `0ae9ebe8ae023a1169a8a906e408d7a01a831f8f` 生成[官方包](official/delivery.json)。63 个文件中仅更改两份基础服务模板。发布覆盖文件缺失或为空时禁止启动。已停用 3 个旧版发布命令和绑定旧路径的战斗探针，保留授权绑定工具。
- [云端专项](official/checks.json)共 271 项通过，零跳过。[发布及恢复脚本](official/deploy_units.py)的[隔离测试](official/test_units.py)覆盖两个基础单元和两个覆盖文件的全部 16 种组合。连同原有发布测试共 36 项通过。官方库 39 张表与基础单元在隔离环境恢复比对通过。
- [官方运行回执](official/release.json)记录了正式激活与 61 秒观测。7 种明确命令均未调用模型。3 次动态引导各回复一次，其中 2 次使用模型，1 次在 10.024 秒返回本地说明。未向真实群投递。4 个 Web 进程与 H5 文件未变。

## 共同更新的版本和验证

- 以 `92d0910c73281b481ee00426a245f545851d9efd` 为基线。代码检查见[云端测试及切换前检查](checks.json)。打包源码为 `ef3c4e196fcc312b5cdd84d2d3d6cc48afa934b6`，切换前远端 main 为 `642873a743c00d6fc17cb6db4c577be337d381c0`。后续证据和文档提交可与运行制品分开核对。
- [打包脚本](package_patch.py)对应[逐文件清单](delivery.json)。Web 后端移除了旧的测试站启动器，更新验收站启动和登录配置校验。官方包仅共享配置校验的变更。前端输入和两套 Web 清单未变，未重新构建。公网 21 个文件及 3 个入口逐一比对通过。
- [发布脚本](deploy_patch.py)对应[运行回执](release.json)。按验收站、正式站、官方 QQBot 的顺序逐组核验，每组采样 11 次，持续至少 60 秒。六个进程均无异常重启。三库分别在隔离环境校验恢复，核对表数为 28、28、39。正式站没有执行回滚。
- 云端后端 948 项通过，1 项仅适用于 Windows 的目录联接检查跳过。POE2 194 项、官方 QQBot 269 项通过。测试使用隔离库。项目测试夹具原先一次遗留 35 个目录，修正后相同 24 项测试的遗留数为 0。
- 两个 Web 环境各验证 3 个真实模拟、9 个浏览器视图、Chat 工具结果与持久化状态、匿名访问、跨用户隔离和 CSRF。正式站读回 183 份历史报告，覆盖 5 个构建，其中阶段报告 10 份。验收站另核对 21 份。正数指标、来源和中文覆盖均核验通过。测试会话已撤销。
- 官方 QQBot 网关就绪。运行程序内检查了 7 种命令和 3 次动态引导。两次由模型回答，一次在 10.016 秒返回本地说明，模型迟到后未重复回复。未发真实群消息，未做真人 QQ 登录或用户手工验收。

## 清理结果

[清理回执](maintenance.json)记录了本地恢复点、云端各批次的清单和归档摘要，以及清理后的服务检查。云端路径数按每批清单的顶层目标统计，条目数包含目录和链接。

- 云端共封存 27 批、1,952 个路径、1,309,060 个条目。其中包括 1,610 个测试夹具目录、77 个旧 Web 制品和 33 个旧应用目录。所有批次均通过独立解包比对。复查时未发现原路径重建或运行中的引用。
- 文件合计 28.77 GB，压缩归档 4.43 GB。主机可用空间从 8.25 GB 增至 33.27 GB，实测增加 25.02 GB。按十进制 GB 统计，差值也包含同期其他磁盘活动。
- 本地归档 7 个已合并工作树，移出 40 项生成物、9 个缓存目录、19 份无引用日志和 7 个空目录。9 份归档共 1.20 GB。保留另外两个有改动的工作树、主工作目录原有改动、14 份未跟踪文件、18 份 stash 和 25 份有引用或仍在使用的日志。
- 清理后再次核对正式站、验收站和官方 QQBot 的 6 个进程、当前制品与回退条件。进程和发布记录一致，无异常重启。公网 21 个文件和 3 个入口的内容与保留的构建一致。4 个旧站服务仍处于屏蔽状态，图片清理定时器正常运行。

## 清理范围

- 停用两个旧公开测试站的配置、启动和发布入口，保留明确拒绝执行的兼容入口。公网旧路径返回 410。验收站公网路径返回 404，测试登录仅允许 `chickenbro_poe2_candidate`。访问方式见[当前说明](../../../docs/test-account-login.md)。
- 通过恢复比对的 43 个配置文件中，移除了 34 个已被替代的文件，更新 9 个。另封存 7 个无引用的环境及连接配置。正式 API、Worker 基础单元与仓库一致，清除旧微信字段、失效的模型和编译器覆盖。验收站启动需要当前发布配置。保留图片清理定时器、双引擎锁和发布回退所需的有效配置。
- 清除 7 条旧的临时模拟任务失败记录和 2 条已卸载服务的失败状态。保留原始状态记录。回收前先核对进程、服务配置、定时器、链接、数据库引用和文件清单。独立还原的内容、权限和扩展属性与封存目标一致后，才将对应目录移出原路径。
- 本地仅整理已合并且无改动的工作树、已合并分支及可恢复的生成物。11 个分支保留在 `refs/archive/maintenance-20261221/`，7 个工作树另存归档。原有工作中的改动、未跟踪证据、stash、研究演示与已登记的恢复材料保留。更新分类规则以保护现用合同、测试和历史证据。
- 仍在使用的云端路径包括 `/opt/chickenbro-candidates/poe2-20260918/runtime`、`/opt/chickenbro-poe2-runtime`，以及 `/opt/chickenbro-candidates/refresh-20261218` 下的构建依赖、工具和样例。保留 `source` 内的依赖与锁文件、`work/fixtures`、`work/fixtures-legacy` 和天赋树资源。请勿按日期整目录清理。

[9 月联合发布的保留清单](retention.json)按原登记范围只读复核。本地 10 份、云端 19 份已到期文件均已不存在，未发现额外文件。原登记、恢复材料和调度保留，未据此推定具体删除时间。

## 恢复和核对

先按[生产 Runbook](../../../docs/chickenbro-simc-production-runbook.md)核对目标版本、执行器和恢复条件。Web 回退目标为 `arch-20261221-8ae8eb63a653bfd4-q`。官方 QQBot 单独回退到 `arch-20261221-456a9464bce445b6-m`，恢复该版本的基础服务文件和覆盖文件。执行前确认覆盖文件能指向前一版工作目录。不要将已退役的 10 月版本恢复为默认程序。Web 回退沿用整理后的配置和现有 H5。

云端恢复材料位于主机的 `/var/lib/chickenbro-maintenance-20261221`，仅 root 可读。材料保留在同一主机。恢复到新的隔离目录进行比较，确认现有配置、业务写入和目标引用后再按授权逐项处理。

| 材料 | 核对方法 |
| --- | --- |
| `config2/originals.tar` | 对照 `config2/plan.json` 的备份摘要与修改前各文件摘要、模式。复核 `config2/result.json`、当前有效配置与发布绑定。配置独立还原比对已完成，未在生产覆盖演练。 |
| 官方基础配置 | `/var/lib/chickenbro-architecture-20261221/arch-20261221-8b1d216a932f0390-u/systemd.tar` 和 `restored` 由官方专用执行器与私有清单校验。应用回退无需覆盖数据库。 |
| `retired/payload.tar` | 对照 `retired/verified.json` 和 `retired/result.json`，原路径已停用。 |
| 各批次的 `payload.tar.zst` | 先用仓库所列摘要核对上级目录的 `closure.json`，按批次名核对归档与 `plan.json` 的 SHA-256，再核对 `inventory.jsonl.gz`、`verified.json` 和 `moved.json`。 |
| 本地分支和工作树 | 在主仓库核对归档引用。项目外的私有维护目录保留校验文件、原工作树登记和恢复说明。 |

下方命令已用 `legacyprobe` 和 `fixtures` 两批归档在隔离目录演练。解包后，另外与清单逐项核对了内容、时间戳、属主、权限、链接和扩展属性。

以下仅用于校验和解包到新目录。以 root 身份在已选定并核对的单个归档批次目录内执行。先确认磁盘空间和目标文件系统支持 ACL、扩展属性。不要把解包目录配置为公开站点或直接启动其中的服务。

```bash
set -eu
umask 077
python3 -I -B - <<'PY'
from pathlib import Path
import hashlib, json
def check(file, wanted):
    with Path(file).open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != wanted:
        raise SystemExit("digest mismatch")
check("../closure.json", "6745bf085004649a9055cd3dc334d094384ad03ecd0c8873a9eedd18ba403a0d")
groups = json.loads(Path("../closure.json").read_bytes())["groups"]
batch = groups[Path.cwd().name]
result = json.loads(Path("result.json").read_bytes())
if result["plan"] != batch["planSha256"] or result["archive"] != batch["payloadSha256"]:
    raise SystemExit("unexpected archive or plan")
check("plan.json", result["plan"])
plan = json.loads(Path("plan.json").read_bytes())
check("members", plan["members"])
check("inventory.jsonl.gz", plan["inventory"])
check("payload.tar.zst", result["archive"])
PY
restore=$(mktemp -d /var/tmp/chb-maint-restore.XXXXXXXX)
tar --zstd --acls --xattrs --xattrs-include='*' --numeric-owner --sparse --same-owner --delay-directory-restore -xpf payload.tar.zst -C "$restore"
tar --zstd --numeric-owner --compare -f payload.tar.zst -C "$restore"
printf '%s\n' "$restore"
```
