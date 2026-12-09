# MusePal Demo 交接

组员的电脑运行 FastAPI 和家长页。ESP32 通过同一局域网访问这台电脑的 8768 端口。

## 1. 克隆和启动

支持 macOS 和原生 Linux，使用 Python 3.12 或 3.13。macOS 可用 `brew install python@3.12`。Ubuntu 24.04 可用 `sudo apt install git python3.12 python3.12-venv libsndfile1`。MP3 和 WAV 彩排无需 FFmpeg，M4A 需要另装 `ffmpeg`（macOS 用 `brew install ffmpeg`，Ubuntu 用 `sudo apt install ffmpeg`）。首次运行需要联网下载 Python 依赖和 PlatformIO 工具。

```bash
git clone --branch demo/musepal-suno --single-branch https://github.com/lzxgetoffearly-a11y/musepal.git
cd musepal
./demo.sh --song "/你的本地目录/已有歌曲.mp3"
```

已经克隆过的组员在仓库目录运行 `git pull --ff-only`。没有现成文件时直接运行 `./demo.sh`，首次会载入内置示例旋律。后续启动默认使用最近导入的曲目。已有歌曲请用已下载、获准用于 Demo 的本地文件。仅有云端曲目时，官方下载可能使用额度。 [项目 Demo 分支](https://github.com/lzxgetoffearly-a11y/musepal/tree/demo/musepal-suno) · [Suno 下载额度](https://help.suno.com/en/articles/13876865)

启动脚本创建独立的 `cloud/.venv` 和本机设备、家长令牌。打开终端输出的 **Parent dashboard** 地址，设备 ID 用 `musepal-001`。在另一个终端运行 `./demo.sh parent-token`，把结果粘贴到家长页的「家长令牌」栏。家长令牌和设备令牌都保存在被 Git 忽略的 `cloud/data/demo/local-config.json`。免费曲目音频和元数据位于 `cloud/data/demo/rehearsal/store/`，重启后可继续播放。

## 2. 把 ESP32 切到组员电脑

1. 让 Mac 和 ESP32 接入同一网络，ESP32 使用 2.4 GHz。后端保持运行。确认终端显示的 **ESP32 API_BASE** 中是组员 Mac 的 Wi‑Fi IPv4。若检测到 VPN 地址或 `127.0.0.1`，在 macOS「系统设置 → Wi‑Fi → 详细信息 → TCP/IP」查看 IPv4，然后以 `./demo.sh --host "组员电脑IPv4"` 重启。用同网手机访问 `http://组员电脑IPv4:8768/healthz`，应返回 `"ok":true`。
2. 用 USB 数据线接 ESP32。在新终端中执行下面的命令，把引号内替换成启动终端显示的 IP。若选择了自定义端口，两条命令使用相同的 `--port`。

   ```bash
   ./demo.sh flash --host "组员电脑IPv4"
   ```

3. 输入 Wi‑Fi 名称和密码。密码输入隐藏，开放网络直接回车。脚本验证后端和设备令牌，再调用 PlatformIO 编译。按提示关掉占用串口的监视器，按住板上的 **BOOT**，点一下 **RESET**，松开 **BOOT**，回到终端按 Enter。
4. 脚本先在 `cloud/data/demo/device-backups/` 留下旧应用备份，再只写应用分区。烧录完成后按一下 **RESET**，家长页应显示设备在线。若出现多个串口，用 `--upload-port /dev/cu.usbmodem…` 指定板子的端口。只想验证编译时可加 `--build-only`。

备份镜像包含烧录时的本机配置，留在该电脑上。若需要恢复刚才的旧应用，进入 BOOT 模式，用 `cloud/.venv/bin/python -m esptool --chip esp32s3 --port "$PORT" --before no-reset --after no-reset write-flash 0x10000 "$BACKUP"`，其中 `PORT` 是串口路径，`BACKUP` 是脚本输出的旧应用文件。完成后按 RESET。

## 3. 免费彩排

1. 打开家长页，在歌单点播放，先确认浏览器能放本地已有歌曲。
2. 按几个 NeoTrellis 琴键，看按键灯并听音高。长按旋钮约 4 秒、哼唱后松手。看红色录音灯、黄或紫色等待灯及绿色播放灯。
3. 彩排会验证录音上传格式并立即丢弃录音，约 5 秒后把同一首本地歌曲送给 ESP32。听扬声器实际出声，转旋钮确认音量变化，播完短按旋钮重播。家长页同时应显示任务完成。全程无需 Suno 授权或额度。

## 4. 正式录制时的成人授权

只有账号持有人在组员电脑上执行下列授权，亲自在 Suno 网页登录和同意。使用已取得同意及上传权利的成人原创录音。彩排和真人录制走各自的本机歌曲目录。 [Suno MCP](https://suno.com/mcp) · [Suno 服务条款](https://suno.com/terms)

```bash
./demo.sh authorize
./demo.sh usage
```

授权回调使用本机 8767，和后端 8768 分开。授权文件首次在 `cloud/data/demo/oauth/suno.json` 生成，目录权限 700，文件权限 600。重新授权可再次运行 `./demo.sh authorize`。使用 Suno 的会话及账号由持有人本人管理。

1. 按 Ctrl+C 停掉彩排，用同一个 IP 启动 `./demo.sh adult --host "组员电脑IPv4"`。设备和家长沿用已配置的本机令牌，IP 和端口没变即可沿用固件。
2. 账号持有人明确同意一次真实 Cover 后，在第二个终端运行 `touch cloud/data/demo/adult/arm-once`。若同时同意这一次的官方下载（1 个下载额度），改用 `echo download > cloud/data/demo/adult/arm-once`，生成完成后会自动下载并送到板子，无需第 3 步。成人长按旋钮唱一小句原创歌词，再松手。后端只接收指定设备的首个有效录音，资格用完即锁定。纯哼唱可能因 Suno 未识别歌词而在 Cover 前停止。
3. 家长页显示「等待下载授权」时，在 `cloud/data/demo/adult/work/` 内该任务的 `report.json` 查看 `download_approval_required` 事件和 `clip_id`。账号持有人明确同意一次官方下载后，运行 `printf '%s\n' "复制这里的 clip_id" > cloud/data/demo/adult/approve-download`。成品保存在 `cloud/data/demo/adult/store/`。用板子和家长页播放同一首歌。
4. 演示后关闭服务，由账号持有人退出浏览器的 Suno 会话，并在组员电脑执行 `rm -f cloud/data/demo/oauth/suno.json cloud/data/demo/oauth/suno.lock` 清理本次本机凭据。清理本机文件后，后端需重新授权才能使用 Suno；网页账户内的连接授权由持有人在 Suno 管理。录音和报告仅保存在本机私有运行目录，按团队许可处理。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| Mac 自己能打开网页，手机或 ESP32 连不上 | 检查面向局域网的 IPv4、8768 和 macOS 防火墙提示。同一个校园 SSID 可能隔离客户端。优先让 Mac 和 ESP32 同连可互访的私有热点，Mac 和设备要支持该热点的 2.4 GHz 网络。换 IP 后按新 IP 启动并重新刷应用。 |
| 家长页提示令牌错误，或板子出现 401 | 网页用当前 checkout 的 `./demo.sh parent-token`，固件用同一 checkout 的 `flash` 命令写入设备令牌。 |
| `Address already in use` | 先停掉已经运行的 Demo。若改端口，启动和烧录都指定同一端口。 |
| 找不到串口或烧录连不上 | 换 USB 数据线，关闭串口监视器，按 BOOT 和 RESET 后重试。原生 Linux 需有访问串口的权限。 |
| 有播放日志但扬声器没响 | 先用琴键确认出声并转高旋钮音量，再检查扬声器和功放接线。录制时以现场听到的声音为准。 |
| 成人录制失败或付费请求结果不明确 | 先看本地任务状态及账号用量。保持当前运行目录和认领记录，由账号持有人确认结果。 |

组员 Mac、ESP32 到该 Mac 的网络连通性及实物出声须在现场验证。
