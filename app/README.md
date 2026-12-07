# 家长端 App / 网页（Simiao）

对接 [docs/API.md](../docs/API.md)。先在电脑上起假数据服务器：

```bash
cd cloud && .venv/bin/uvicorn mock_server.app:app --reload --host 0.0.0.0 --port 8000
```

真后端用 `X-App-Token` 请求头（向 Zhixiang 私下要，不要写进代码或提交）。App 令牌只能读歌和改设置。
