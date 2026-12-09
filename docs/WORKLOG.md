# MusePal 工作日志

我（Claude）做的每一步都记在这里，按时间排列，最新的在最下面。时间是纽约时间。
密码、key、口令一律不写进本文档。

---

## 2026-12-07

### 15:25 用你的真人哼唱测试整条流程（本机）
- 你的录音：`cloud/hums/xiaoxingxing.m4a`（9.7 秒，《小星星》）
- 跟随强度 0.6 / 0.8 / 1.0 各生成一首，放在 `cloud/out/`，另外复制到桌面「小星星测试」文件夹
- fal 冷启动等了 221 秒；热的时候生成只要 6.5 秒
- 成本：到这一步为止 6 首歌，大约 10 美分

### 15:40 项目搬家
- 整个项目从 `Documents/Jobs/musepal` 移到 **`Documents/2609/AIOT/musepal`**
- 重新装了 Python 环境（`cloud/.venv`）
- 模拟服务器在新位置重新启动

### 15:45 改进「哼唱 → 音符」识别（第③步）
- 新增评测工具：`cloud/musepal/evaluate.py`、`eval/run_eval.py`、`eval/cases.json`
  - 拿《小星星》的标准音符给识别结果打分，指标包括音符 F1、旋律走向 F1、音符个数误差
- 新识别算法（`transcribe.py` 里的 v2）
  - 先按音量切音节，再按音高切音符；滑音算一个音
  - 每个音取后半段音高，避开开头的滑音
  - 去掉太短、太轻、离前后音太远的杂音（呼吸声、八度误判）
  - 乐句停顿阈值会跟着唱的人自动调整
- 结果

| | 音符个数（正确 14） | 音符 F1 | 走向 F1 |
|---|---|---|---|
| 合成哼唱 旧→新 | 14→14 | 93%→100% | 92%→100% |
| 你的哼唱 旧→新 | 19→13 | 55%→52% | 77%→80% |
| 你的哼唱 人工切分（上限） | 14 | 57% | 85% |

- 结论：杂音去掉了；剩下的误差主要是录音里跑调（越唱越低，大约 3 个半音）
- 试过「每句单独校音」，分数反而变差，已经关掉
- 用新识别又生成了一首：`桌面/小星星测试/4_新识别_跟随0.8.mp3`

### 15:50 定计划：上 AWS + 板子跑通
目标：按住旋钮哼歌 → 松开上传到 AWS → 大约 10 秒后板子自己播放生成的歌

### 15:52 真服务器（替换模拟服务器）
- `cloud/server/app.py`：接口和模拟服务器完全一样（`docs/API.md`），思淼那边不用改
- `cloud/musepal/pipeline.py`：哼唱 → 音符 → 歌词 → fal 生成 → 16kHz WAV（板子能直接播的格式）
- 安全措施
  - 设备口令：请求头 `X-Device-Token`
  - 每台设备每天最多 30 首，防止 fal 花超
  - 上传大小上限 2MB
- 本机测试通过：生成 27 秒的 WAV，全程 190 秒（fal 冷启动）

### 15:55 板子固件 v0.1（`firmware/`）
- 按住旋钮录音：按键灯随音量亮红色，最长 12 秒
- 松开自动上传，黄灯转圈表示在等
- 歌好了从喇叭播放，绿灯；播放中按一下旋钮停止
- 转旋钮调音量
- Wi-Fi 等配置放在 `firmware/include/secrets.h`（不会进 GitHub）；模板是 `secrets.example.h`
- 编译通过

### 15:58 装 AWS 命令行工具 + 登录
- `brew install awscli`
- 用 `aws login`（浏览器登录），借你浏览器里的 AWS 账号，不需要长期访问密钥
- 账号 <ACCOUNT_ID>，区域 us-east-1
- 你建的 IAM 用户 `musepal-cli` 和它的访问密钥用不上，建议删掉

### 16:00 在 AWS 上建资源

| 资源 | 名称 / 值 | 作用 |
|---|---|---|
| S3 存储桶 | `musepal-songs-<ACCOUNT_ID>`（私有，禁止公开访问） | 存哼唱、歌、歌曲信息 |
| IAM 角色 | `musepal-server` | 服务器只能读写这个桶、读 `/musepal/*` 参数 |
| 安全组 | `musepal-server`（<SG_ID>） | 开放 80/443；22 端口只对这台 Mac 当时的 IP 开放 |
| SSH 密钥 | `musepal`，私钥在本机 `~/.ssh/musepal.pem` | 登录服务器 |
| EC2 服务器 | `musepal-server`（<INSTANCE_ID>），t4g.small，Ubuntu 24.04 ARM，20GB 硬盘 | 跑 API |
| 固定 IP | **<ELASTIC_IP>** | 板子连的地址 |
| 加密参数 | `/musepal/device_token`（我随机生成） | 设备口令 |
| 加密参数 | `/musepal/fal_key`（你自己存的） | fal key |

- 部署文件放在 `deploy/`
  - `user-data.sh`：首次开机装软件
  - `musepal.service`：开机自启
  - `Caddyfile`：反向代理，以后加 HTTPS
  - `deploy.sh`：一键上传代码并重启
- 费用估计：服务器 + IP 大约 15 美元/月，每首歌约 1 美分

### 16:10 部署到 AWS
- `deploy/deploy.sh` 跑通：`http://<ELASTIC_IP>/healthz` 返回正常，存储用的是 S3
- 不带口令的请求会被拒绝（返回 401）✓
- 板子的服务器地址改成 `http://<ELASTIC_IP>`；域名和 HTTPS 先不弄
- 服务器重启后读到了 fal key
- **AWS 上端到端测试通过**：用你的《小星星》生成出一首歌，总共 122 秒（fal 冷启动 110 秒）

### 16:15 烧板子 + 排查
- 烧完板子没有自动重启，需要手动按 Reset（ESP32-S3 原生 USB 的常见现象）
- 固件加了几样东西
  - 开机后和之后每 60 秒向服务器报一次状态（心跳）
  - 在串口监视器里按任意键会打印状态
  - Wi-Fi 连不上时，列出它能看到的所有网络
- 按 Reset 后：按键灯、旋钮、喇叭、麦克风都正常
- **问题：搜不到热点「lzx」**
  - 板子能看到 Columbia University、eduroam 等十几个网络，就是没有 lzx
  - 密码位数是对的，问题出在热点没有被板子看到
  - 下一步：手机停在「个人热点」页面，把「允许其他人加入」关掉再打开；还不行就换 2.4GHz 的热点或路由器
- 板子日志：Claude 应用终端面板里的「board wifi」标签页（`pio device monitor`）

### 16:20 工作日志
- 按你的要求新建本文档；以后每一步都实时追加

### 16:22 Wi-Fi 复查
- 你截图确认：Wi-Fi 名称 lzx 和密码已经保存好 ✓
- 板子日志依旧：扫到十几个 Columbia 的网络，没有 lzx，热点还是没被看到
- 等你把手机停在「个人热点」页面，并把「允许其他人加入」关掉再打开

### 16:25 改连学校开放 Wi-Fi
- 你说手机热点信号太差 → 改用学校开放网络「Columbia University」
- 固件改动
  - 先连 `WIFI_SSID`，连不上就自动连 `WIFI_FALLBACK_SSID`（开放网络，不用密码）
  - 连上之后立刻访问服务器 `/healthz`，确认真的能上网（防止学校要网页登录）
- 结果 ✓：连上了 Columbia University（IP 10.206.99.80，信号 -74 dBm）
  - 服务器检查 HTTP 200
  - 心跳 200
  - 板子显示 Ready
- 下一步：你按住旋钮哼歌 → 板子播放（第一次端到端）

### 16:30 网络方案定下来
- 首选：手机热点 lzx（保留；今天信号差，且 iPhone 热点没有真正对外广播）
- 备用：Columbia University 开放网络（现在用的就是它）。固件自动切换，不用改
- 没接喇叭：歌照样生成，用 `cloud/tools/fetch_latest.sh` 把最新一首下载到 桌面/MusePal歌曲 并播放
- 开放网络不加密 → 之后上 HTTPS（需要 Cloudflare）

### 16:30 提速：fal 保温 + 识别预热（`cloud/musepal/warm.py`）
- 服务器启动时先跑一次识别，把 librosa 的首次编译做掉（第一次 11 秒 → 预热后 0.6 秒）
- 只要有板子在最近 30 分钟内出现过，服务器每 4 分钟给 fal 发一个 2 秒的请求，让 fal 保持热状态
  - 每次大约 $0.0006，一天不到 $0.2
- 验证：保温请求 4.2 秒完成（说明 fal 是热的）

### 16:29 ⚠️ 第一次板子录音被我打断
- 你在板子上哼了 9.3 秒，录音质量正常（峰值 0.24），成功上传（job j_c85cbfedf5）
- 我 38 秒后重新部署了服务器，重启把正在跑的任务丢了；板子一直拿到 404，空等了 6 分钟
- 补救：从服务器取回录音（`cloud/hums/board_hum1.wav`），重新提交
  - **整条流程 6.0 秒**：识别 0.64 秒，生成 4.99 秒
- 歌：`桌面/MusePal歌曲/s_7d55f2a4b7.mp3`

### 16:35 IoT Core MQTT 推送
- 建了 IoT 设备 `musepal-001`、设备证书（存在 `firmware/certs/`，不进 git）、策略 `musepal-device`
  - 设备只能订阅、接收自己的 `musepal/musepal-001/*`，只能往 `.../status` 发消息
- 服务器角色加了 `iot:Publish` 权限；歌做好推 `song_ready`，失败推 `job_failed`，改设置推 `settings`
- 端点：`<IOT_PREFIX>-ats.iot.us-east-1.amazonaws.com:8883`（在学校网络下测过，8883 端口是通的）
- 固件 v0.2
  - 用 PubSubClient 连 MQTT；等歌时主要靠推送，HTTP 轮询退到每 10 秒一次做兜底
  - 学校的 DNS 解析不了新域名时，自动改用 8.8.8.8
- 验证：服务器日志显示 `mqtt -> musepal/musepal-001/song_ready` 发送成功

### 16:38 防止任务丢失
- 服务器：每个任务的状态写到 `work/<job>/job.json`，重启后自动接着跑没做完的任务
- 固件：连续 3 次 404 就判定任务丢了，马上报错，不再空等
- 服务器已重新部署；固件 v0.2 已烧录，等你按 Reset

---

## 待办
- [ ] 板子连上 Wi-Fi，在板子上哼歌 → 播放（端到端）
- [ ] 域名 api.<domain> + HTTPS（需要你登录 Cloudflare）
- [ ] AWS 账单提醒（10 美元）
- [x] IoT Core MQTT 推送（服务器端已验证；板子端等 Reset 后验证）
- [x] fal 预热（避开 2–4 分钟的冷启动）
- [ ] 记录耗时和每首歌的成本（写进期末报告）
- [ ] 可选：没有开放 Wi-Fi 时，板子通过 USB 借 Mac 的网络
- [ ] 删掉用不上的 IAM 访问密钥 / 用户 `musepal-cli`

### 16:45 板子哼唱 "hum_not_heard" 排查与修复
- 板子第二次哼唱 j_d0f7d6d13c：MQTT 推送 job_failed 秒到板子（推送链路验证 ✓），但服务器只听出 1 个音。
- 分析录音：97% 能量在 80 Hz 以下（直流漂移 + 开头咔哒声），哼唱本身很小声被淹没；80 Hz 高通 + 归一化后 pYIN 能听出音高。
- 服务器：transcribe.py 新增 `_clean()`（去掉前 0.2 s、80 Hz 四阶高通、按 99.9 分位归一化）。基准测试 v2 分数不变，板子两段哼唱从 1 个音 → 16/14 个音。已部署（确认无进行中的任务后才部署）。
- 用板子哼唱重新生成：j_3baa6dbb20 → s_17d65043a7（16 s，总耗时 69.9 s，fal 重启后冷启动），MQTT song_ready 已推到板子，mp3 存到 桌面/MusePal歌曲/。
- 固件 recordHum 重写：左右麦克风各自高通，选能量大的那个，增益 ×4，录完归一化（最多 ×16），串口打印每路 RMS；开头 200 ms 丢弃。正在烧录，等 Reset。

### 16:50 板子全流程跑通 ✓
- 新固件按 Reset 后：先试 lzx 20 s 失败 → 连 Columbia University（RSSI -80，MQTT 连接 21 s，信号弱）。
- Austin 哼唱 12 s（到上限）：`mic rms L=1063 R=444 -> using L, peak 9101, gain 3.2`，左麦明显更响，选左麦正确。
- j_092a5d7728：服务器 11.2 s（转写 0.87 s + fal 生成 9.95 s，保温生效）→ MQTT song_ready 推到板子 12.0 s，按下到出歌全程 17.4 s。
- 歌 s_c2ea9f1cd0（34.8 s）下载到 桌面/MusePal歌曲/。
- 小问题：fetch_latest.sh 要用 zsh 跑（脚本用了 zsh 语法）；待办：服务器启动即先保温一次。

### 16:52 服务器启动即保温
- server/app.py：保温线程启动时先 ping 一次 fal（约 $0.0006），部署/重启后的第一首不再碰 60 s 冷启动。
- 确认无进行中任务后部署；日志 `fal startup warm-up took 5.7s` ✓。

### 16:55 录音灯效更明显
- Austin 反馈按住旋钮看不到红点：原来 REC 色 0x300000 + 亮度 40，小声时只亮 1~2 格暗红。
- 改为：按下立刻整块变暗红，亮红格数随音量增加（REC 0xA00000）。已烧录，等 Reset。

### 16:58 Wi-Fi 顺序调换（Austin 要求）
- connectWifi：先连 Columbia University（开放网络），失败再连 lzx 热点。开机不用再等热点 20 s 超时。
- 与录音灯效改动一起烧录，等 Reset。

### 17:00 第三首板子歌 + fal 排队
- 新固件（先连学校网）开机几秒就绪 ✓。Austin 哼唱 → j_a5ba2a7a14 → s_8241b4198c（已下载到 桌面/MusePal歌曲/）。
- 耗时 237 s，其中 fal 生成 236 s；同时段保温 ping 也用了 227 s → fal 平台排队/扩容，非我们代码问题（正常 10~20 s）。
- 待办：记录每次耗时做统计；考虑任务超过 N 秒时给板子推送"排队中"状态。

### 17:05 人声 + 去电子味（Austin 要求）
- 查 fal ACE-Step cover 接口：有 `vocal_language` 参数，默认 unknown → 我们之前没传，所以几乎不唱。generators.py 新增 vocal_language="zh"。
- 新风格提示词：温暖原声儿歌、甜美中文女声、原声吉他、钢琴、轻真鼓、自然。
- 在服务器上用 board_hum4（j_a5ba2a7a14 的哼唱）生成两版：cover_strength 0.8 / 0.5（fal 仍排队，约 200~230 s）。文件在 桌面/MusePal歌曲/人声测试/。等 Austin 选，再改默认并部署。

### 17:10 整理上 GitHub（Austin 要求）
- gh 已登录 lzxgetoffearly-a11y；仓库 musepal 已存在（公开、空），协作者 Simiaoooo、Acadia2049。
- 权限隔离：服务器新增两种令牌角色——设备令牌（全部接口）、App 令牌（只读+改设置，不能上传/冒充板子）；cloud/tests/test_auth.py 4 项通过；线上验证：设备 200，无令牌/错令牌/互换 401。
- 部署配置去敏：服务器地址、S3 桶、IoT 端点移到 deploy/*.env（gitignore），服务器上装成 /etc/musepal/musepal.env（root 600）；工作日志里的真实 ID 换成占位符，真实值放 docs/infra.local.md（不上传）。
- 部署时 Caddy 因空的 MUSEPAL_DOMAIN 起不来，约 1 分钟后修复（改为注释掉）。
- 新增：README、docs/TEAM.md（分工）、docs/API.md v1.0、openapi.json 重新生成、CI（编译固件+跑测试）、CODEOWNERS、app/ 与 hardware/ 目录。
- 没做：App 令牌写入 SSM 被自动权限拦截，需 Austin 自己运行一条命令。

## 18:40 降电子感：再做 3 个对比版
- 原因分析：送给 ACE-Step 的“干净旋律”是我们用正弦波合成的音（render.py `_tone`，像电子琴），cover_strength 越高，生成结果越贴原音频的音色，所以电子味重。
- 新版本（同一段哼唱 board_hum4，seed=7，风格加了 "smooth, no synth, no electronic"）：
  - 人声_强度0.3.mp3、人声_强度0.2.mp3
  - 人声_强度0.3_柔和旋律.mp3：旋律改成连音、慢起音、带一点颤音（像人哼），强度 0.3
- 放在 ~/Desktop/MusePal歌曲/人声测试/，等 Austin 选。还没改默认值、没部署。

## 18:45 真钢琴旋律对比
- 服务器装了 fluidsynth + fluid-soundfont-gm（Ubuntu 官方源，FluidR3_GM 钢琴音色）。旋律先写 MIDI，再用真钢琴采样渲染，替代正弦波合成。
- 新出 3 版（board_hum4，seed=7，原声风格+no synth）：真钢琴_强度0.8、真钢琴_强度0.6、原旋律_强度0.35；另附 参考_真钢琴旋律输入.wav（送给 AI 的输入）。
- 只是测试脚本（/tmp/vox/vox3.py），代码默认值还没改、没部署。

## 18:55 重写分工文档
- Austin 提出三个问题：①音质电子味重、鼓点怪 ②默认没人声（要求默认有人声，明确说不要才纯音乐）③没有儿童内容防护；外加期末报告/PPT/演讲稿；3D 外壳本次不要求。
- 重写 docs/TEAM.md（给人看）：Shilin = ①②+演讲稿/视频；Simiao = ③+报告/PPT；网页降为可选。加了"开工前检查清单"：不需要 AWS 和板子，本地能跑完整服务器（无令牌时不认证、不连 AWS），fal key 自己注册或私下要。
- 新建根目录 AGENTS.md（给 Codex/Claude 看）：目录、命令、硬规则、fal 参数、T1~T4 的具体改法和验收测试。
- 核对过：pytest 4 通过；make_song --generator fake 能跑；固件 settings 只读 volume/mode，加 vocals 字段不影响；job_failed 固件已处理。

## 19:00 家长端网页改为必须做
- 分工调整：Simiao = 安全防护 + 家长端网页（都是 P0）；Shilin = 音质/人声 + 期末报告/PPT/演讲稿/视频（主笔，每人写自己那节）。
- 提前扫掉一个卡点：服务器没开 CORS，浏览器直接调接口会被拦。改成两个服务器都把 `app/web/` 挂在 `/app/`（同源），deploy.sh 也打包 app/web；加了占位页和 tests/test_web.py（6 个测试全过）。
- 文档里写明：`<audio>` 带不了令牌请求头，要 fetch→blob 播放；进度条需要新加 `GET /v1/devices/{id}/jobs`。
- 本地提交，未推送、未部署。

## 19:15 30 秒出歌 + 不错过歌（Austin 确认计划后实施）
- 诊断：今晚慢是 fal 公共队列（j_2c2d9f5368 排队 ~200 s，我们的预热请求也排在前面）；板子其实放了歌，只是 Austin 等太久错过了。
- 服务器：
  - 预热请求改为 fal 低优先级（`priority="low"`），有歌在做时不发，真任务一来取消排队中的预热。
  - 生成改成 submit + 轮询，记录 `4_fal_queue_s`（排队）/`4_fal_run_s`（计算），并通过 MQTT `job_status` 推 `fal_queue`/`generating`。
  - 30 秒保底：新模块 `musepal/quick.py`，旋律 + 按调性选的和弦（每小节 I/IV/V/vi）+ 贝斯，fluidsynth 真钢琴渲染（服务器上 1~2 秒），推 `song_ready kind=quick`；AI 完整版好了再推 `kind=full`。AI 失败时保留快速版。
  - API 新字段：Job.stage / preview_song_id，Song.kind / job_id。pytest 9 个全过。
  - 已部署（部署前确认无任务）。测试设备 test-001 实测：31.7 s 推快速版，41.4 s 推完整版（fal 排队 0.7 s，计算 38.7 s）。
- 固件 0.3.0（已编译，待 Austin 允许后烧录）：叮咚+白光两闪（固定音量）、紫灯=排队、青灯=快速版、短按<0.4 s 重播最后一首、"play end: finished / CUT OFF / stopped" 日志；快速版之后在待机里继续等完整版（MQTT 或每 10 s 轮询）。
- 音量说明：0~100 是固件刻度，增益=(v/100)²；60≈-9 dB，30≈-21 dB（相对最大），真实分贝要用分贝计测。

## 19:20 关掉快速版
- Austin：不要 30 秒快速版，只用 AI 出歌。`QUICK_AFTER_S` 默认改为 0（关闭），代码保留，以后想开在 /etc/musepal/musepal.env 设个秒数即可。已部署（部署前确认无任务）。
- 保留的改动：预热低优先级/不抢位/可取消、排队状态推板子（紫灯）、排队/计算耗时记录；固件 0.3.0 的叮咚、紫灯、短按重播、播放日志（待烧录）。

## 19:35 固件 0.3.0 烧录 + 实测
- 烧录板子 0.3.0，Austin 按 Reset 后实测：能正常出歌、叮咚提醒，串口 "play end: finished (24.6 s)"。Austin："应该还可以"。
- 更新 TEAM.md（第三版，写入现状：速度、固件新功能）和 AGENTS.md（新模块、新字段、延迟说明），全部推 GitHub。

## 2026-12-09 — 新需求规则 + 开发者权限前的基础设施检查

- 按新需求（哼或唱歌词、识别歌词、按时间命名、家长管理、Shilin 独立开发部署）重写 AGENTS.md / docs/TEAM.md / README：
  "用户文字不进 AI" 改为"识别出的歌词经格式整理、内容安全、隐私过滤、长度限制、可信度门槛后可进 AI"；原始录音默认只在自有服务器处理（faster-whisper）。
- 本机 AWS 命令行登录过期，改用浏览器里已登录的控制台做只读检查；服务器通过 SSM Run Command 跑只读脚本（SSM 在线）。
- 结果：t4g.small（ARM 2 核、1.8G 内存 + 2G swap、无 GPU），硬盘剩 12G；线上代码与 GitHub 最新一致；fluidsynth + FluidR3_GM 已装；faster-whisper 未装（建议 base int8）。
  S3：12 首歌（24 文件 14MB）、12 份歌曲信息、11 段原始录音；任务 13 个在本机硬盘。
- 问题：App Token 未创建；无 HTTPS / 正式网址；SSH 只放行旧 IP；无 CloudWatch 日志；未开 Identity Center；家长网页仍是占位页。
- 权限方案（MusePalDeveloper：IAM 用户 + MFA + 角色临时凭据，SSM 固定文档部署/回滚/看日志，S3 dev/ 可写）已发给 Zhixiang，等确认后再配置。

## 2026-12-09 01:00–01:20 UTC — 按 Zhixiang 的决定配置 Shilin 权限 + 测试环境
- Zhixiang 决定：A 方案（独立 IAM 用户 + MFA + 临时凭据，不给管理员）；测试环境 8080 只走 SSM 端口转发、不对公网开；不开分支保护；Shilin 可读 hums/ 原始录音。
- 服务器（全部通过 SSM Run Command，以 root 跑 `deploy/server/` 里的脚本）：
  - 装 `/usr/local/sbin/musepal-ops`；建用户 `musepal-staging`、`/opt/musepal-staging`、`/etc/musepal/staging.env`（本地存储、无 MQTT、SSM 前缀 /musepal/staging、假生成器）。
  - 修了 musepal-ops 两个 bug：① 没有任务文件时 grep 失败让 `set -o pipefail` 退出；② Python 环境先建在临时目录再改名，里面脚本的路径就错了 → 改成直接建在最终目录 + `.complete` 标记。
  - bootstrap 不再复用 /opt/musepal/cloud/.venv（那个目录是 750，测试环境用户读不到）；共享环境放 /opt/musepal-venvs/<requirements 哈希>。
  - 测试环境部署 main 成功：`staging active, LocalStore, songs 0`。
  - 正式环境切换到"版本文件夹 + current 软链接"：先确认无任务，换 systemd 文件，`musepal-ops deploy prod main`（CI 全绿检查通过）→ `DEPLOYED`，健康检查 12 首歌，外网 /healthz 正常；旧的 /opt/musepal/cloud 留作备用，旧 service 文件备份在 /root/musepal-setup/。
- AWS 控制台：
  - SSM 文档 6 个：MusePal-Status / -Logs / -Jobs / -Deploy / -Rollback（命令）和 MusePal-StagingTunnel（端口转发会话，固定 8080）。用 MusePal-Logs 实测可用。
  - 托管策略 `MusePalDeveloper`；角色 `MusePalDeveloper`（信任本账号 + 必须 MFA，1 小时）；组 `MusePalDevelopers`（内联策略：MFA 后才能切角色、自助改密码/绑 MFA；另挂 AWS 的 SignInLocalDevelopmentAccess 支持 `aws login`）；用户 `shilin`（无密码、无访问密钥）。
  - 组策略的"没 MFA 什么都不能做"白名单加了 `sts:GetCallerIdentity` 和 `signin:*`（`aws login` 换凭据要用），仓库 deploy/iam/ 已同步。
- 待 Zhixiang 自己做：给 shilin 开控制台登录并设初始密码（不经过 AI）；创建 /musepal/app_token；（可选）给测试环境单独的 fal key。
- 仓库改动还在本地，等 Zhixiang 同意后再提交推送。
