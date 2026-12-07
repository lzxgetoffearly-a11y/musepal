# MusePal 后端设计 v1：用 Suno 生成歌曲 + AWS 全套

目标：在 GPU 额度批下来之前，先用 Suno 生成歌曲，其他部分全部按最终方案在 AWS 上搭好。以后要换成自己部署的 MusicGen（g4dn），只需要换掉"生成器"这一个模块。

## 1. 整体结构

```
板子 ──HTTP 上传哼唱──▶ api.<domain> (Caddy) ──▶ EC2 t4g.small
                                                    ├─ FastAPI（API 服务）
                                                    ├─ Worker（流水线）
                                                    └─ SQLite（任务、歌曲、设备）
Worker 流水线：
  ③ 哼唱 → 音符（CPU，pYIN）
  ③b 音符 → 干净的旋律音频（合成器渲染，不含孩子的原声）
  ④ 生成器.generate()  ──▶ SunoProvider（现在） / MusicGenProvider（以后，g4dn）
  ⑤ 安全检查（歌名和歌词：Llama Guard 3；音频：音量、时长、静音）
     不合格 → 回到 ④，最多 3 次 → 仍不合格则使用备用歌（fail-closed）
  转码为 WAV 16 kHz 单声道 → 存入 S3
  → IoT Core 发布 musepal/{device_id}/song_ready
板子收到通知 → 从 S3 的临时链接下载 → 播放
App → GET /v1/songs、/v1/jobs（与假服务器接口完全一致）
```

## 2. 用到的 AWS 服务

| 服务 | 用途 | 规格和费用（估计） |
|---|---|---|
| EC2 | API + Worker，不需要 GPU | t4g.small，约每月 12 美元 |
| Elastic IP | 固定 IP，供域名解析 | 约每月 3.6 美元 |
| S3 | 存 hums/、songs/、fallback/ 三个目录 | 每月几美分 |
| IoT Core | MQTT 通知 + Device Shadow | 基本免费 |
| Secrets Manager（或 .env） | 存放 Suno key、IoT 证书 | 每个密钥约每月 0.4 美元 |
| Budgets | 预算提醒 | 免费 |

## 3. 关键设计：可插拔的生成器

```python
class SongGenerator(Protocol):
    def generate(self, melody_wav: bytes, style: str, lyrics: str | None) -> GeneratedSong: ...

class SunoProvider(SongGenerator): ...      # 现在：调用 Suno 服务
class MusicGenProvider(SongGenerator): ...  # 以后：调用 g4dn 上的 MusicGen
class FakeProvider(SongGenerator): ...      # 测试用：返回固定旋律
```

用配置项 `GENERATOR=suno|musicgen|fake` 切换。其他代码一行都不用改。

## 4. Suno 部分的注意事项

- **Suno 没有公开的官方 API。** 目前通过第三方封装服务调用，接口不稳定，并且受服务条款约束。所以：
  - 所有 Suno 相关代码只放在 `SunoProvider` 一个文件里。
  - 设置超时（例如 180 秒）和重试；失败时返回备用歌，并记录日志。
  - 同时去 Suno 官网申请官方开发者 API。批了之后只需改 `SunoProvider`。
- **隐私：** 不把孩子的原始录音发给 Suno。先在我们自己的服务器上把哼唱转成音符（③），再用合成器渲染成一段干净的旋律音频（③b），只把这段音频交给 Suno。
- **生成较慢，大约需要 1–3 分钟。** 板子不需要等待，靠 MQTT 通知就行。App 端用轮询查看 /v1/jobs 的进度。
- **格式：** Suno 返回 MP3，用 ffmpeg 转成 WAV（16 kHz，单声道，16-bit）后再给板子播放。

## 5. 简历条目对应

| 简历条目 | v1 是否实现 |
|---|---|
| FreeRTOS 固件 | 是 |
| FastAPI + Docker + Caddy + EC2 | 是 |
| S3、IoT Core、Device Shadow | 是 |
| 哼唱识别评测（FFT/YIN/pYIN/CREPE） | 是（即 ③） |
| 安全 Agent（LangGraph + Llama Guard 3，最多重试 3 次，fail-closed） | 是（即 ⑤） |
| 分段延迟统计、故障注入、4 小时浸泡测试 | 是 |
| g4dn GPU 按需渲染 | 推迟到 v2：额度批下来后增加 MusicGenProvider |

## 6. 实施顺序

1. **Mac 本地：** 把假服务器改成真流水线的骨架（Worker、生成器接口、FakeProvider），接口保持不变。
2. **Mac 本地：** 写 ③ 哼唱 → 音符，以及 ③b 渲染旋律音频。
3. **Mac 本地：** 写 SunoProvider（需要 Austin 注册第三方服务并提供 key）。
4. **AWS：** 开 EC2，配置 Elastic IP 和 Caddy，接入 S3 和 IoT Core，在 Cloudflare 配置 api.<domain>。
5. 写 ⑤ 安全检查。
6. 固件联网：上传录音 + 订阅 MQTT。
