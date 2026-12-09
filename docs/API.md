# MusePal API v1.0

板子、云端、家长 App 之间的接口约定。真后端是 `cloud/server/app.py`；假数据服务器 `cloud/mock_server/app.py` 接口相同、数据是假的，App 可以先在电脑上对接它。

- 机器可读定义：[openapi.json](openapi.json)（从代码自动生成，和代码一致）。
- 服务器跑起来后，浏览器打开 `http://<服务器>/docs` 可以直接试每个接口。
- 服务器地址写在各自的配置里（板子是 `firmware/include/secrets.h` 的 `API_BASE`），文档里只写 `<服务器>`。

## 1. 认证与权限隔离

所有 `/v1/*` 请求都要在请求头里带一个令牌。令牌只放请求头，不能放进网址或日志。

| 角色 | 请求头 | 谁持有 | 能做什么 |
|---|---|---|---|
| 设备 | `X-Device-Token` | 烧在板子里（`secrets.h`） | 全部：上传哼唱、上报心跳、读歌、改设置 |
| 家长 App | `X-App-Token` | 家长端 App / 网页 | **只读 + 改设置**：查任务、歌单、下载音频、读写设备设置。**不能**上传哼唱，也不能冒充板子上报 |

- 没带令牌、令牌错误、或者把一种角色的令牌放进另一种角色的请求头，都返回 `401`。
- 服务器上两个令牌都存在 AWS SSM Parameter Store（`/musepal/device_token`、`/musepal/app_token`，加密的 SecureString），启动时读取，代码和仓库里都没有。
- `GET /healthz` 不需要令牌。

## 2. 整体流程

```
板子按住旋钮录音 ──POST /v1/hums──▶ 服务器返回 job_id (202)
                                   │
                    转写音符 → 审核歌词和重建旋律 → 生成歌曲 → 成品审核 → 发布
                                   │
板子 ◀── MQTT musepal/<设备>/song_ready ──┘   （秒到；同时保留 HTTP 轮询 GET /v1/jobs/{id} 兜底）
板子 ──GET /v1/songs/{id}/audio──▶ 下载 WAV 播放
App  ──GET /v1/songs?device_id=──▶ 歌单；?format=mp3 听高音质版
```

典型耗时：fal 热的时候 15~20 秒；fal 平台排队时可能 3~4 分钟。

## 3. 接口列表

所有响应都是 JSON（音频除外），时间是 ISO-8601 UTC。

| 方法 | 路径 | 权限 | 作用 |
|---|---|---|---|
| GET | `/healthz` | 无 | 健康检查 |
| POST | `/v1/hums` | 设备 | 上传哼唱，创建生成任务 |
| GET | `/v1/jobs/{job_id}` | 设备 / App | 查询任务状态 |
| GET | `/v1/songs?device_id=` | 设备 / App | 某台设备的歌单，最新的在前 |
| GET | `/v1/songs/{song_id}` | 设备 / App | 单首歌信息 |
| GET | `/v1/songs/{song_id}/audio?format=wav\|mp3` | 设备 / App | 音频：`wav`（16 kHz 单声道，板子用）或 `mp3`（原音质，App 用） |
| GET | `/v1/devices/{device_id}` | 设备 / App | 设备设置和状态 |
| PATCH | `/v1/devices/{device_id}` | 设备 / App | 改音量、模式或人声偏好（通过 MQTT 推送设置） |
| PUT | `/v1/devices/{device_id}/reported` | 设备 | 板子心跳：固件版本、电量、信号（约每分钟一次） |

### POST /v1/hums

`multipart/form-data`：

| 字段 | 类型 | 说明 |
|---|---|---|
| device_id | 文本 | 例如 `musepal-001` |
| audio | 文件 | WAV，16 kHz，单声道，16-bit，≤ 2 MB（约 60 秒；板子最多录 12 秒） |

可选请求头 `Idempotency-Key`（1–128 字符）。同一设备重试一次录音时复用原键，服务端返回同一个任务 ID。新的录音使用新键。原固件可照常省略该头。

返回 `202`：`{"job_id": "j_c2935e64bc", "status": "queued"}`

限制：每台设备每天最多 30 首，超过返回 `429`。

### GET /v1/jobs/{job_id}

```json
{"job_id": "j_c2935e64bc", "device_id": "musepal-001", "status": "processing",
 "progress": 0.3, "song_id": null, "error": null, "created_at": "2026-12-07T21:48:19Z",
 "stage": "fal_queue", "preview_song_id": null}
```

- `status`：`queued` → `processing` → `done` / `failed`。
- `progress` 是 0~1，可以直接画进度条。
- `done` 时 `song_id` 有值；`failed` 时 `error` 有值，例如 `hum_not_heard`（哼得太小声或太短）。
- `stage`：当前步骤。保留 `fal_queue` 和 `generating` 给现有板子。HTTP 轮询还可能出现 `suno_download` 和 `safety_review`。
- `QUICK_AFTER_S` 的快速版只在离线 `fake` 模式启用，`preview_song_id` 和 MQTT 字段保留。真实生成只有审核通过的一首最终歌曲。
- 重启时，只有确认可安全恢复的任务继续。Suno 已知的片段可以继续轮询或下载。提交状态不明时任务失败，避免重复生成。详见 [Suno 集成与部署](suno-integration.md)。

### GET /v1/songs?device_id=musepal-001

```json
{"items": [
  {"song_id": "s_c2ea9f1cd0", "device_id": "musepal-001", "title": "小星星之歌",
   "duration_s": 34.76, "url": "/v1/songs/s_c2ea9f1cd0/audio",
   "created_at": "2026-12-07T21:48:31Z"}
]}
```

`url` 是相对路径，要拼在服务器地址后面；请求音频时同样要带令牌请求头。

### GET / PATCH /v1/devices/{device_id}

```json
{"device_id": "musepal-001",
 "desired":  {"volume": 60, "mode": "play", "vocals": true},
 "reported": {"fw": "0.2.0", "battery": 100, "rssi": -69, "online": true}}
```

- `desired` 由 App 修改：`volume` 0–100；`mode` 为 `play` / `hum` / `sleep`。`vocals` 默认 `true`，设为 `false` 后对之后创建的任务请求纯伴奏。
- `reported` 由板子上报，App 只读。
- PATCH 只传要改的字段，例如 `{"volume": 30}`。改完会立刻通过 MQTT 推给板子。

## 4. MQTT 推送（AWS IoT Core，服务器 → 板子）

板子用自己的 X.509 证书连 8883 端口。IoT 策略只允许它订阅 `musepal/<自己的设备名>/*`，只能发布到自己的 `status` 主题。

| 主题 | 内容 | 时机 |
|---|---|---|
| `musepal/<设备>/song_ready` | `{"job_id","song_id","title","duration_s","kind"}` | 歌生成好；`kind` 是 `quick`（快速版）或 `full`（AI 完整版） |
| `musepal/<设备>/job_status` | `{"job_id","stage"}` | `stage` 变成 `fal_queue` / `generating` 时（板子据此换紫灯/黄灯） |
| `musepal/<设备>/job_failed` | `{"job_id","error"}` | 生成失败 |
| `musepal/<设备>/settings` | `{"volume","mode","vocals"}` | PATCH 改了设置 |

App 不用接 MQTT，轮询 `GET /v1/jobs/{id}` 或歌单即可。

## 5. 错误

| 状态码 | 含义 |
|---|---|
| 400 | 请求有问题，例如音频是空的 |
| 401 | 没带令牌、令牌不对，或令牌没有这个接口的权限 |
| 404 | 找不到 job / song / device |
| 413 | 上传太大 |
| 422 | 字段缺失或类型不对 |
| 429 | 超过每日上限 |

错误响应格式：`{"detail": "..."}`。

## 家长端网页

打开同源的 `/app/`，选择设备（默认 `musepal-001`）。网页按设备刷新歌单和任务，每五秒查询一次。连接受保护的服务器时，每个 API 请求都带 `X-App-Token`。

- `GET /v1/devices/{device_id}/jobs?limit=10` 返回 `{"items":[...]}`，按创建时间从新到旧排序。limit 范围为 1–100。每项与单个 Job 接口一致，包括 status、progress 和可选的 stage。
- 歌单和歌曲详情可返回可空的 `lyrics`、`key`、`bpm`、`safety`。历史歌曲没有这些记录时显示为空。
- 网页优先请求 MP3，当文件不存在时回退到 WAV。设备设置只 PATCH 本次修改的字段；后端提供 `desired.vocals` 时才显示人声开关。
