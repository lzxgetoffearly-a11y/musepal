# 家长端网页（Simiao，必须做）

对接 [docs/API.md](../docs/API.md)。先在电脑上起假数据服务器：

```bash
cd cloud && .venv/bin/uvicorn mock_server.app:app --reload --host 0.0.0.0 --port 8000
```

真后端用 `X-App-Token` 请求头（向 Zhixiang 私下要，不要写进代码或提交）。App 令牌只能读歌和改设置。

网页文件放 `app/web/`，两个服务器都会把它挂在 `/app/`（和接口同源，不需要 CORS）：起服务器后打开 `http://localhost:8000/app/`。详细要求见 `docs/TEAM.md` 和根目录 `AGENTS.md` 的 T4。

## Windows 本地预览

在仓库根目录打开 PowerShell。以下命令需要本机安装 Python 3.12：

```powershell
cd cloud
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest httpx
.\.venv\Scripts\python.exe -m uvicorn mock_server.app:app --port 8000
```

浏览器打开 http://localhost:8000/app/，保留默认设备 ID，令牌留空，点击“连接设备”。模拟服务器启动时带有两首可播放的示例旋律。停止服务可按 Ctrl+C。
