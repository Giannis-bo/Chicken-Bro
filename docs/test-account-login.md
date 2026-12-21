# 双游戏验收站访问

炸鸡队长 Web 只保留一套验收环境。它同时覆盖魔兽世界、SimC 和 POE2。公网直接访问 `/poe2-candidate/` 返回 404。服务器只接受来自 IPv4 回环地址的验收请求，远程使用已有的 `wow-lighthouse` SSH 权限。

## 在 Mac 上打开验收站

先在终端建立转发，保留这个窗口。端口只绑定本机。

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18443:127.0.0.1:443 wow-lighthouse
```

另开终端，用独立 Chrome 配置打开验收站。浏览器仍使用原 HTTPS 域名和 443 端口，域名映射只对这个窗口所在的独立浏览器进程生效，证书、Origin 和安全 Cookie 校验保持开启。

```bash
open -na "Google Chrome" --args \
  --user-data-dir="$HOME/Library/Application Support/Chickenbro-Validation" \
  --no-proxy-server \
  --host-resolver-rules="MAP www.chickenbro.cloud 127.0.0.1:18443" \
  "https://www.chickenbro.cloud/poe2-candidate/"
```

在页面选择测试账号 A 或 B，输入已有凭证。结束后退出测试账号，关闭验收浏览器，在转发窗口按 Ctrl+C。若本机 18443 已占用，换一个空闲端口并同步修改两条命令中的 18443。

## 只读检查

保持 SSH 转发，在另一个终端执行下列命令。

```bash
curl --noproxy '*' --fail --silent --show-error \
  --connect-to www.chickenbro.cloud:443:127.0.0.1:18443 \
  https://www.chickenbro.cloud/poe2-candidate/api/v2/health/readiness
```

验收站关闭 QQ 登录，`qq_connect` 为 `unconfigured`。数据库、Worker、Codex、SimC 与 POE2 应为 `ready`。未登录读取构筑列表应返回 401。正式站保留 QQ 登录。

## 运行边界

- `server/poe2_candidate_runtime.py` 直接选择 `chickenbro_poe2_candidate`，API 端口为 8796，Worker 工具端口为 18794，并使用独立的 Cookie、心跳与任务目录。凭证摘要来自 `/etc/chickenbro-test-login.env`，两项验收服务启动仍依赖它。
- 测试账号使用独立的 HttpOnly Secure 会话，最长 24 小时。测试数据不迁入正式库。应在隔离环境验证账号归属、CSRF、版本隔离和工具返回的业务内容。
- 按[构建脚本](../artifacts/verification/2026-12-18-game-refresh/build_web.sh)生成两份 H5。验收版使用 `WOW_APP_ENV=candidate`，仅该版开启测试登录，网页前缀为 `/poe2-candidate/`，API 和认证前缀均为 `/poe2-candidate/api/v2`。
- 历史 `/test/` 和 `/web-candidate/` 已[下线封存](../artifacts/verification/2026-12-18-test-retirement/README.md)。旧命令 `scripts/configure-test-login.py`、`server/deploy_test_login.py`、`server/test_login_runtime.py` 和 `server/deploy_poe2_candidate.py` 现在直接退出。请通过生产手册更新受限站点。

恢复或核对实际运行版本见[生产手册](chickenbro-simc-production-runbook.md)。
