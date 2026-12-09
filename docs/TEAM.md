# MusePal 分工（2026-12-08 第四版：哼或唱都行 + Shilin 独立开发部署）

> 给人看的版本。给 AI 编程助手（Codex / Claude）看的版本在仓库根目录 [`AGENTS.md`](../AGENTS.md)，内容一致但更细，直接让 AI 先读它。部署和 AWS 权限见 [`docs/DEPLOY.md`](DEPLOY.md)。

## 现状

板子已经能用：**按住旋钮哼歌 → 上传到 AWS 服务器 → 扒出音符 → AI（fal.ai 上的 ACE-Step）生成一首歌 → 推回板子用喇叭放**。

- 速度：fal 不忙时约 20 秒；忙的时候要在 fal 排队，40 秒到 3 分钟不等。
- 板子固件 0.3.0：歌到了会"叮咚"+白光闪两下；紫灯 = 在 fal 排队；短按旋钮 = 重播；串口会打印每首歌放完了还是中途断了。
- 已知问题：板子只能连 2.4GHz Wi-Fi，学校网信号弱时上传慢、播放会中途断。演示时建议用手机热点。

## 新的产品需求（2026-12-08）

1. 孩子可以**纯哼**，也可以**唱带歌词的旋律**。
2. 系统同时**提取旋律**和**识别歌词**。
3. 录音里有**可靠识别**的歌词：优先保留原歌词，可以适当扩写（重复、副歌、补"啦啦"）。
4. 纯哼唱或歌词识别不可靠：用系统的安全歌词库。
5. 默认生成**有清楚人声**的歌，家长可以选纯音乐。
6. 歌名默认按**创作时间**命名（如"12月8日 晚上9:41 的歌"），不再都叫"小星星之歌"。
7. 家长端能**查看、播放、管理**（改名、删除）孩子的歌。
8. Shilin 可以在授权范围内**独立开发、测试、部署**后端。

### 规则变化（重要）

- **以前**：用户的任何文字都不能进 AI。**现在**：孩子自己唱出来、被识别的歌词可以进 AI，但必须先过：①格式整理 ②内容安全检查 ③隐私过滤（名字、电话、地址、学校、网址等去掉）④长度限制（每行 ≤20 字、≤8 行、共 ≤160 字）⑤识别可信度门槛。任何一步不过 → 改用系统歌词。
- 风格文字（prompt）仍然只能来自服务器预设；家长输入的文字（比如改歌名）**永远不进 AI**。
- **原始录音**：只在我们自己的服务器上处理（扒谱 + 自建的 faster-whisper 识别歌词）。要把原始录音发给任何外部服务（fal、OpenAI 等），是单独的隐私决定，默认关闭，必须 Zhixiang 书面同意。
- 保留：密钥不进仓库、接口向后兼容、每个改动要有自动测试、儿童内容安全检查必须有。

---

## 分工总表

| # | 任务 | 负责人 |
|---|---|---|
| T1 | 音质（去电子味、鼓点）+ 默认人声 / 家长可选纯音乐 | **Shilin** |
| T2 | **歌词识别**：自建 faster-whisper，可靠就保留并扩写，不可靠用系统歌词 | **Shilin** |
| T3 | 儿童内容安全（`safety.py`、隐私过滤、生成后再听一遍检查） | Simiao |
| T4 | 家长端：网页界面（Simiao）+ 后端接口：任务列表、改名、删除、歌曲详情（**Shilin**） | Simiao + Shilin |
| T5 | 按创作时间给歌命名 | **Shilin** |
| T6 | 后端测试、测试环境部署、审核后的正式发布 | **Shilin** |
| T7 | 期末报告 / PPT / 演讲稿 / 演示视频 | Shilin 主笔，各写各的节 |
| — | 3D 打印外壳 | 这次不做 |

Zhixiang（Austin）：板子固件、AWS 账号和权限、密钥、审核 PR、硬件和云两节报告。

---

## Shilin：生成 + 歌词识别 + 后端 + 部署

| 优先级 | 任务 | 怎么算做完 |
|---|---|---|
| P0 | **T1 音质**：旋律改用真钢琴音色渲染（服务器已装 fluidsynth + FluidR3_GM，`quick.py` 里有现成做法），调 `cover_strength`、风格文字、BPM、步数 | 盲听打分表 `docs/final/listening_tests.md`（≥3 人），选出默认参数 |
| P0 | **T1 默认人声**：设置 `vocals`（默认 `true`），`false` 时出纯音乐 | 同一段录音连生 5 次都有清楚中文人声；`vocals=false` 时没有 |
| P0 | **T2 歌词识别**：新建 `asr.py`，用服务器上的 faster-whisper（先试 `base`，再测 `small`）；可信度门槛 → 隐私过滤 → 安全检查 → 长度限制 → 保留 + 扩写；否则系统歌词；歌曲信息里记 `lyrics_source` | 5 段"唱歌词"的录音保留了原词；5 段纯哼用系统歌词；测试覆盖电话/名字被过滤、不安全文字退回系统歌词 |
| P0 | **T5 歌名**：按创作时间命名（纽约时间，早上/上午/中午/下午/晚上/深夜） | 测试覆盖各时段 |
| P1 | **T4 后端**：`GET /v1/devices/{id}/jobs`、`PATCH /v1/songs/{id}` 改名、`DELETE /v1/songs/{id}`（软删除，S3 文件保留 30 天）、歌曲详情字段 | 两个服务器都加、有测试、更新 `docs/API.md` |
| P1 | **T6 部署**：在测试环境验证，再按流程发正式版 | 见 `docs/DEPLOY.md` |
| P1 | **T7** 报告 / PPT / 演讲稿主笔 | `docs/final/` |

和 Simiao 的接口：T2 要用 Simiao 的 `safety.check_text` 和 `privacy_filter`。先约定好函数签名，Shilin 可以先用一个"放行干净文字"的临时版本开工。

## Simiao：内容安全 + 家长端网页

| 优先级 | 任务 | 怎么算做完 |
|---|---|---|
| P0 | **T3** `safety.py`：`check_text`（违禁词，含谐音/拼音/插空格/全角变体）+ `privacy_filter`（名字、电话、地址、学校、网址、邮箱） | `tests/test_safety.py` ≥25 个用例 |
| P0 | **T3 生成后检查**：用同一个自建语音识别把生成的歌听一遍，不安全就换种子重生一次，还不行就不推给板子（`unsafe_output`） | 模拟测试通过；写 `docs/SAFETY.md` |
| P0 | **T4 网页**：令牌登录、歌单（按时间命名的歌名、标出"孩子唱的词/系统歌词"）、播放、改名、删除、设备状态、音量/人声开关 | 手机浏览器能用；先对本地服务器跑通 |
| P1 | 报告里"安全"和"家长端"两节 | 交给 Shilin 汇总 |

---

## 开工前检查清单

| 需要什么 | 怎么拿 |
|---|---|
| 代码 | `git clone https://github.com/lzxgetoffearly-a11y/musepal`；推代码要 Zhixiang 把你加成协作者，或 Fork 后提 PR |
| Python 环境 | Python 3.12：`cd cloud && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest`，再跑 `.venv/bin/python -m pytest -q tests` |
| 不花钱跑一遍 | `.venv/bin/python make_song.py tests/fake_hum.wav --generator fake` |
| 真生成（要花一点钱） | 开发用的 fal key：找 Zhixiang 私下拿（不进仓库，写进 `cloud/.env`） |
| 本地完整服务器 | `cd cloud && .venv/bin/uvicorn server.app:app --port 8000`，网页在 `http://localhost:8000/app/` |
| 测试录音 | `cloud/tests/fake_hum.wav`；自己录"哼"和"唱词"两种，`ffmpeg -i in.m4a -ac 1 -ar 16000 cloud/hums/x.wav`（不会被提交） |
| faster-whisper（Shilin） | `pip install faster-whisper`，本机先用 `base` 模型 |
| AWS 权限（Shilin） | Zhixiang 开好 `MusePalDeveloper` 后，按 `docs/DEPLOY.md` 登录 |
| 真服务器地址、App 令牌 | 找 Zhixiang 私下要 |

## 规则

1. 每个任务开分支提 PR；正式环境只发布 `main` 上审核过的版本。
2. **不提交**：密钥（`.env`、`secrets.h`、证书）、录音、服务器 IP、AWS 账号号码。聊天和日志里也不贴密钥。
3. `pipeline.py` 和 `mock_server/app.py` 两人都会改：PR 尽量小，先合 Shilin 的生成相关改动。
4. 固件只有 Zhixiang 改。
