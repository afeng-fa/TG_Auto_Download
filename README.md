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
