# MusePal 🎵

**孩子对着板子哼一段旋律，或者唱几句带词的歌，几十秒后板子唱回一首完整的歌。**
孩子唱的词如果能可靠识别、并通过安全和隐私检查，会保留下来；否则用系统的儿童安全歌词。
ESP32-S3 AIoT 音乐伙伴（课程期末项目）。

```
按住旋钮哼唱 ─▶ ESP32-S3 录音 (I2S 双麦) ─HTTP─▶ AWS EC2 (FastAPI)
                                                  │ pYIN 转写音符 → 歌词 → fal ACE-Step 生成整首歌 → S3
板子喇叭播放 ◀─ 下载 WAV ◀─ AWS IoT Core MQTT 推送 "歌好了" ◀┘
```

## 当前进度（2026-12-07）

| 模块 | 状态 |
|---|---|
| 硬件：Feather ESP32-S3、2×SPH0645 麦克风、MAX98357A 功放+喇叭、NeoTrellis 4×4 键盘、旋钮 | ✅ 接好，自检全过 |
| 固件 v0.2：录音（双麦各自高通、选响的那路、自动增益）、上传、MQTT 收推送、播放、心跳、旋钮调音量 | ✅ 板子实测 |
| 云端：FastAPI 部署在 EC2 + Caddy，S3 存储，任务持久化（重启不丢） | ✅ 线上运行 |
| 生成：fal ACE-Step 1.5 cover，中文人声，fal 保温（冷启动 60 s → 热 10 s） | ✅ |
| 推送：AWS IoT Core MQTT（每台设备独立证书 + 最小权限策略） | ✅ 秒级到达 |
| 哼唱转写：pYIN v2 + 预处理（80 Hz 高通、归一化），带评测脚本 | ✅ 有基准，持续改进 |
| 全流程：按住旋钮哼 → 约 17 秒后板子播放 | ✅ 2026-12-07 实测 |
| HTTPS 域名、家长 App、外壳 | ⏳ 进行中，见 [docs/TEAM.md](docs/TEAM.md) |

完整的逐步记录见 [docs/WORKLOG.md](docs/WORKLOG.md)。

## 目录

| 路径 | 内容 | 负责 |
|---|---|---|
| `firmware/` | 板子固件（PlatformIO, Arduino-ESP32） | Zhixiang |
| `selftest/` | 硬件自检固件（麦克风、喇叭、键盘、旋钮） | Zhixiang |
| `cloud/musepal/` | 哼唱 → 歌的处理流水线（转写、歌词识别、渲染、生成） | Shilin（生成、歌词识别）、Simiao（`safety.py`） |
| `cloud/server/` | 真后端 API（FastAPI） | Shilin |
| `cloud/mock_server/` | 假数据服务器，接口与真后端一致，App 开发用 | Zhixiang |
| `cloud/tests/` | 自动测试（含权限隔离测试） | Shilin |
| `eval/` | 转写准确率评测 | Zhixiang |
| `deploy/` | EC2 部署脚本、systemd、Caddy（流程见 `docs/DEPLOY.md`） | Zhixiang（权限）、Shilin（部署） |
| `app/` | 家长端网页 | Simiao |
| `hardware/` | 外壳、BOM、交互规格、音效素材 | Shilin |
| `docs/` | 接口文档、设计、工作日志 | 全员 |

## 快速开始

### 1. 云端（本机）

```bash
cd cloud
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q tests                                   # 自动测试
.venv/bin/uvicorn mock_server.app:app --reload --port 8000           # 假数据服务器（App 开发用）
.venv/bin/python make_song.py tests/fake_hum.wav --generator fake    # 本地跑一遍流水线（不花钱）
```

真生成需要 fal key：复制 `cloud/.env.example` 为 `cloud/.env` 并填入 `FAL_KEY`。

### 2. 固件

```bash
cd firmware
cp include/secrets.example.h include/secrets.h   # 填 Wi-Fi、服务器地址、设备令牌
./set_wifi.sh                                    # 或用脚本输入 Wi-Fi（密码不回显）
pio run -t upload && pio device monitor          # 烧录后要按一下板子的 Reset
```

MQTT 推送需要设备证书：放到 `firmware/certs/`，然后 `IOT_ENDPOINT=... python make_certs_h.py`。没有证书时固件自动退回 HTTP 轮询。

### 3. 部署到 AWS

```bash
cp deploy/deploy.env.example deploy/deploy.env     # 服务器地址、SSH 密钥
cp deploy/musepal.env.example deploy/musepal.env   # S3 桶、IoT 端点等（不含密钥）
deploy/deploy.sh
```

### 板子灯效

| 灯 | 含义 |
|---|---|
| 白色转圈 | 开机连 Wi-Fi（先连学校网，再试手机热点） |
| 暗蓝常亮 | 就绪，可以哼 |
| 红色（越大声亮越多格） | 按住旋钮录音中 |
| 黄色转圈 | 服务器正在做歌 |
| 紫色转圈 | 在 AI 服务商（fal）排队，没轮到，不是死机 |
| 白光闪两下 + 叮咚 | 歌到了，马上开始放（叮咚音量固定，不受旋钮影响） |
| 青色转圈 | 在放快速版（默认关闭，现在只用 AI 出歌；服务器开启 `QUICK_AFTER_S` 才会出现） |
| 绿色转圈 | 在放 AI 完整版（转旋钮调音量，按一下停止） |
| 红色闪一下 + 低音嘟嘟 | 出错 |

短按旋钮（不到 0.4 秒）= 重播最后一首；按住 = 录音。

## 接口

见 [docs/API.md](docs/API.md)（人读）和 [docs/openapi.json](docs/openapi.json)（机器读）。

## 安全与权限隔离

**密钥不进仓库**
- `cloud/.env`、`firmware/include/secrets.h`、`firmware/certs/`、`firmware/include/certs.h`、`deploy/*.env` 全部在 `.gitignore`，仓库里只有 `*.example` 模板。
- 服务器上的密钥（fal key、设备令牌、App 令牌）存在 AWS SSM Parameter Store（加密），由 EC2 的 IAM 角色在启动时读取；部署配置装在 `/etc/musepal/musepal.env`，只有 root 可读。
- 孩子的哼唱录音、生成的歌不进仓库（`cloud/hums/`、`cloud/out/`、`cloud/data/` 已忽略）。

**孩子的录音和歌词**
- 原始录音只在我们自己的服务器上处理（扒谱 + 自建 faster-whisper 识别歌词），默认不发给任何外部服务；要发是单独的隐私决定，需要项目负责人书面同意。
- 发给 AI（fal）的只有：重新合成的干净旋律 + 通过检查的歌词文字。
- 识别出的歌词要先过：内容安全检查、隐私过滤（名字/电话/地址/学校/网址）、长度限制、可信度门槛；不过就用系统歌词。风格文字只来自服务器预设，家长输入的文字不进 AI。
- 生成后再用语音识别检查唱出来的内容，不安全的歌不保存、不推给板子。

**接口权限**
- 设备令牌（`X-Device-Token`）：全部接口。
- 家长 App 令牌（`X-App-Token`）：只能读歌、读写设置，**不能**上传哼唱或冒充板子上报。
- 测试：`cloud/tests/test_auth.py`。

**云端最小权限**
- EC2 IAM 角色：只能读写自己的 S3 桶、读取 `/musepal/*` 参数、向 `musepal/*` 主题发 MQTT。
- S3 桶私有，禁止公开访问；音频由服务器校验令牌后转发。
- 每台板子一个 IoT 证书；IoT 策略只允许它订阅自己的主题，只能发布自己的 `status`。
- 安全组：只开 80/443；SSH 只对开发者 IP 开放。
- 每台设备每天最多 30 首，防止刷 fal 费用。

**开发者权限**
- 开发者用 AWS 角色 `MusePalDeveloper`（临时凭据、强制 MFA，最长 12 小时），拥有 MusePal 项目内的全部权限（服务器 root、歌曲存储、`/musepal/*` 参数、IoT、部署和回滚），但不是账号管理员：IAM、账单、开新机器、删存储桶只有 Zhixiang 能做。详见 `docs/DEPLOY.md`。

**仓库权限**
- `.github/CODEOWNERS`：每个目录有负责人，改别人的模块需要负责人审核。
- CI（`.github/workflows/ci.yml`）只读权限，用占位密钥编译固件、跑测试，接触不到真实密钥。

## 团队

| 成员 | 负责 |
|---|---|
| Zhixiang | 固件、AWS 账号与权限、密钥、代码审核 |
| Shilin | 音乐生成优化、歌词识别、后端接口与测试、部署发布、期末材料主笔 |
| Simiao | 儿童内容安全、家长端网页 |

具体任务见 [docs/TEAM.md](docs/TEAM.md)。
