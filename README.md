# TG Auto Downloader

一个功能完整的 Telegram 媒体自动下载工具，提供自托管 Web 应用界面。支持自动化下载、批量处理和灵活的任务管理。

## 功能特性

- 🚀 Web 应用界面，开箱即用
- 📱 支持 Telegram 媒体下载（图片、视频、文件等）
- 🔄 自动化下载任务
- 🐳 Docker 容器化部署
- 🔐 本地化管理，数据完全可控
- ⚙️ 灵活的配置选项

## 部署镜像

先准备目录：

```bash
mkdir -p session downloads
```

如果你拿到的是镜像包，先导入：

```bash
docker load -i tg-auto-downloader.tar.gz
```

启动：

```bash
docker compose up -d
```

看日志：

```bash
docker compose logs -f tg-downloader
```

访问：

- `http://127.0.0.1:7979`
- `http://你的IP:7979`

## 首次初始化

如果 `session/` 里还没有登录信息，容器会持续提示初始化。执行：

```bash
docker exec -it tg-downloader python generate_session.py
```

按提示输入：

1. `API_ID`
2. `API_HASH`
3. 手机号
4. 验证码
5. 二步验证密码（如果有）

生成后的文件会保存在宿主机 `session/` 目录：

- `session.session`
- `telegram_config.json`

以后直接复用，不需要重新登录。

## 手动放配置

如果你想自己先放配置文件，创建 `session/telegram_config.json`：

```json
{
  "api_id": "12345678",
  "api_hash": "0123456789abcdef0123456789abcdef"
}
```

只有 `session.session`、没有 `telegram_config.json` 也不行，Telethon 仍然需要 `api_id` 和 `api_hash`。

## 重置网页登录密码

```bash
docker exec -it tg-downloader python reset_admin_password.py
```

只清空密码：

```bash
docker exec -it tg-downloader python reset_admin_password.py --clear-only
```

## 挂载目录

- `./session:/app/session`
- `./downloads:/app/downloads`

---

## Session 冲突排查（auth_key_duplicated）

日志里出现下面这类报错：

> The authorization key (session file) was used under two different IP addresses simultaneously...

含义：同一个 session（auth key）被**两个不同 IP 同时使用**。Telegram 对此很敏感，
严重时会直接作废该 key，导致必须重新 `generate_session.py`。常见诱因：

- 走代理/VPN（如 Clash 软路由"自动择优"）时**出口 IP 发生切换**，旧连接还没被
  服务器端清理，新连接就从另一个 IP 上来了；
- 同一份 session 被**多个进程/容器/机器**同时使用；
- 容器被直接杀死（没有优雅退出），服务器端残留"旧 IP 绑定"记录。

本项目已内置多层防护（参照 telegram-mcp 的做法）：

1. **单实例锁**：同一台机器上用 `flock` 保证同一 session 只有一个进程在连，
   重复启动会报 `instance_busy` 而不是把两边一起打爆。
2. **冲突短退避重试**：连接阶段遇到 `AuthKeyDuplicatedError` 会断开旧连接、
   按 2/4/8 秒退避重试（默认 4 次），容忍出口 IP 切换瞬间的瞬时冲突。
3. **断开-重连不重叠**：重建客户端时先确认旧连接彻底关闭，再建立新连接，
   避免两条连接同时持有同一个 auth key。
4. **优雅退出**：`docker stop` 时先发 SIGTERM，让进程断开 Telegram 连接再退出
   （`stop_grace_period: 30s`），减少服务器端残留记录。
5. **健康巡检**：后台定期探活（默认 120 秒），空闲期尽早重建死连接，
   避免用户提交下载时才撞上死连接触发恢复风暴。

### 备份 session（推荐）

同一账号可以多次登录生成**多份 session**，每份是独立的 auth key，互为备份时
不会互相冲突。当前这份被烧掉时，程序会**自动轮询切换到下一份**，无需手动重登：

```bash
# 生成一份名为 session_b 的备份 session（不覆盖主 session）
docker exec -it tg-downloader python generate_session.py session_b
```

然后在 `docker-compose.yml` 的 environment 里配置（逗号分隔，主 session 放最前）：

```yaml
SESSION_FILE_POOL: "/app/session/session.session,/app/session/session_b.session"
```

轮转到的下标会持久化在 `session/.session_pool_index`；重新执行
`generate_session.py` 生成新 session 后下标会自动归零，优先使用最新授权。

### 相关环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SESSION_FILE_POOL` | 空（仅主 session） | 备用 session 列表，逗号/空格/分号分隔 |
| `TG_CONNECT_MAX_ATTEMPTS` | `4` | 连接阶段（含冲突重试）的最大尝试次数 |
| `TG_HEALTH_CHECK_INTERVAL` | `120` | 健康巡检间隔（秒），`0` 关闭 |

---

## 开源协议与免责声明

本项目采用开源协议发布，任何人可以：
- ✅ 自由使用本项目
- ✅ 修改和定制本项目代码
- ✅ 在遵守开源协议的前提下分发

**重要免责声明**：
- 🚫 使用者应确保合法合规地使用本工具，了解并遵守所在国家和地区的相关法律法规
- 🚫 本项目作者不对因使用本工具而产生的任何后果负责，包括但不限于法律问题、数据丢失、隐私泄露等
- 🚫 使用者自行承担使用本项目的全部风险和责任
- 🚫 不得使用本工具进行违法违规活动

**使用即代表同意上述声明**。

---

## 技术栈

- Python + Telethon API
- HTML/CSS/JavaScript 前端
- Docker 容器化

## 贡献

欢迎提交 Issue 和 Pull Request！

## 许可证

请参考 LICENSE 文件（如有）。
