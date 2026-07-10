# TG Auto Downloader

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
