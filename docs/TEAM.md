# MusePal 分工（2026-12-08 第三版）

> 给人看的版本。给 AI 编程助手（Codex / Claude）看的版本在仓库根目录 [`AGENTS.md`](../AGENTS.md)，内容一致但更细，直接让 AI 先读它。

## 一句话现状

板子已经能用：**按住旋钮哼歌 → 上传到 AWS 服务器 → 扒出音符 → AI（fal.ai 上的 ACE-Step）生成一首歌 → 推回板子用喇叭放**。

- 速度：fal 不忙时约 20 秒；忙的时候要在 fal 排队，40 秒到 3 分钟不等（我们控制不了，要彻底解决得等 AWS GPU 额度批下来自己跑模型）。
- 板子固件 0.3.0（12-08 实测通过）：歌到了会"叮咚"+白光闪两下；紫灯 = 在 fal 排队；短按旋钮 = 重播最后一首；串口会打印每首歌是放完了还是中途断了。
- 服务器会记录每首歌排队多久、AI 算了多久（报告里可以用，找 Zhixiang 要）。

现在要解决的是三个问题，加上期末交付：

| # | 问题 | 现在的表现 | 负责人 |
|---|---|---|---|
| 1 | **音质怪** | 电子音很重、鼓点奇怪、声音不自然 | Shilin |
| 2 | **默认没有人声** | 大多数时候只有伴奏，没人唱。要求：**默认一定有人唱**，只有家长明确说"不要人声"才出纯音乐 | Shilin |
| 3 | **没有儿童内容防护** | 歌词、风格、AI 唱出来的内容都没有安全检查 | Simiao |
| 4 | **家长端网页（必须做）** | 只有一个占位页（`app/web/index.html`） | Simiao |
| 5 | 期末报告 + PPT + 演讲稿 + 演示视频 | 还没开始 | Shilin（主笔），每人写自己那部分 |
| — | 3D 打印外壳 | **这次不要求**，先不做 | — |

Zhixiang（Austin）：板子固件、AWS 服务器、部署上线、发密钥、审核合并大家的代码。**所有上线到真服务器的操作只由 Zhixiang 做**。

---

## Shilin：问题 1 + 2（让歌好听、默认有人唱）+ 期末材料

这两件事都在"生成那一步"，所以给同一个人，避免两个人改同一段代码。

### 1. 先搞清楚为什么电子味重（已经查到的原因）

- 我们**不把孩子的原声发给 AI**（隐私），而是把扒出来的音符**重新合成一段干净旋律**再发过去。现在这段旋律是用正弦波合成的（`cloud/musepal/render.py` 的 `_tone`），听起来像电子琴。
- 参数 `cover_strength`（0~1）越高，AI 越照着输入音频去模仿，所以连电子琴的音色一起学了过去。
- 已做的对比实验（同一段哼唱，文件在 Zhixiang 电脑 `桌面/MusePal歌曲/人声测试/`，找他要）：
  - 强度 0.8 / 0.5 / 0.3 / 0.2（正弦波旋律）
  - 0.3 + 柔和连音旋律
  - **真钢琴音色**渲染旋律（fluidsynth + FluidR3_GM 音色库）@ 0.8 / 0.6
- 鼓点怪的可能原因：BPM 是从哼唱估出来的，可能不准；风格文字里写了 drums；去噪步数只有默认的 8 步。

### 2. 要做的事

| 优先级 | 任务 | 怎么算做完 |
|---|---|---|
| P0 | 把旋律渲染换成**真钢琴音色**（或其他真乐器），装不了音色库时自动退回现在的正弦波 | `render.py` 有新函数，测试通过 |
| P0 | **默认有人声**：歌词、风格文字、参数组合调到"每次都有人唱"。加一个设置 `vocals`（默认 `true`），家长设成 `false` 才出纯音乐 | 同一段哼唱连生 5 次，5 次都有清楚的中文人声；`vocals=false` 时没有人声 |
| P0 | 调参找最好听的一组：`cover_strength`、风格文字、要不要传 BPM、`num_inference_steps`、`guidance_scale` | 一张对比表 + 盲听打分（找 3 个以上的人，1~5 分：好听度 / 像不像哼的歌 / 人声清不清楚 / 电子味），选出默认组合 |
| P1 | 把最终参数写成默认值，提 PR | Zhixiang 部署后在板子上实测 |
| P1 | **期末报告 + PPT**（主笔，材料来源见下面"期末材料"表；Simiao 写安全和网页两节，Zhixiang 写硬件和云两节） | `docs/final/report.pdf`、`docs/final/slides.pdf` |
| P1 | **演讲稿**（按时间分段，谁讲哪段）+ **演示视频**（哼 → 灯 → 播放 → 家长网页上出现这首歌） | 稿子 `docs/final/speech.md`，视频放网盘 |

听感评分表放 `docs/final/listening_tests.md`。**录音文件不要提交到 GitHub**（涉及个人声音），放共享网盘。

---

## Simiao：问题 3（儿童内容防护）+ 家长端网页

### 1. 防护要做到的几层

| 层 | 现在 | 要做到 |
|---|---|---|
| ① 输入 | 用户没法输入自由文字（还好） | 写进规则并加测试：主题、风格只能从白名单里选，App 永远不能传任意文字给 AI |
| ② 歌词 | 来自手写的儿童词库，暂时安全 | 新建 `safety.py`：违禁词表（中英文、谐音/拼音变体）检查每一句歌词和标题；以后换成 AI 写歌词时，不通过就退回安全词库 |
| ③ 发给 AI 的风格文字 | 固定写死 | 只能来自预设；固定加上"儿童、温柔"之类的限定 |
| ④ **AI 唱出来的内容** | **完全没检查** | 歌生成后用语音识别（比如 fal 上的 Whisper）把唱的词听出来，再过违禁词检查。不通过 → 换随机种子重生一次 → 还不过就不推给板子，返回错误 `unsafe_output` |
| ⑤ 记录 | 无 | 每首歌的检查结果写进歌曲信息，报告里可以统计 |
| ⑥ 隐私 | 孩子原声不发给第三方（已做到） | 加一个测试保证以后也不会发出去 |

**怎么算做完**：`cloud/tests/test_safety.py` 至少 20 个用例（正常歌词通过、各种违规写法被拦）都通过；用一段故意包含违禁词的歌词跑一次，能被拦下；写一页 `docs/SAFETY.md` 说明设计（报告里直接能用）。

### 2. 家长端网页（必须做，P0）

手机浏览器打开就能用，不用装 App。**网页文件放 `app/web/`，服务器会自动把它挂在 `/app/` 下**（和接口同一个地址，所以浏览器不会有跨域问题，这一步 Zhixiang 已经做好了）。本地打开：先起服务器，再访问 `http://localhost:8000/app/`。

| 优先级 | 页面 / 功能 | 用到的接口 |
|---|---|---|
| P0 | 登录：家长输入 App 令牌，存在浏览器 `localStorage`，**不写进代码** | 每个请求带 `X-App-Token` |
| P0 | 歌单：标题、时间、时长，点了能播放 | `GET /v1/songs`；播放用 `GET /v1/songs/{id}/audio?format=mp3`（`<audio>` 标签带不了请求头，要先用 `fetch` 带令牌拿到音频，再转成 blob 播放） |
| P0 | 设备状态：在线、电量、信号、固件版本 | `GET /v1/devices/{id}` 的 `reported` |
| P0 | 设置：音量滑块、模式、**人声开关**（Shilin 加好 `vocals` 字段后接上） | `PATCH /v1/devices/{id}` |
| P1 | 正在生成的进度条 | 需要新加一个接口 `GET /v1/devices/{id}/jobs`（列出最近的任务），你自己加，两个服务器都要加 |
| P1 | 歌曲详情：歌词、调、速度、安全检查结果 | 需要在歌曲接口里加可选字段（歌词等已经存在服务器的歌曲信息里） |

**怎么算做完**：手机浏览器能打开；没令牌时提示输入，令牌错时提示"令牌不对"；能放歌、能改音量和人声开关；先用假数据服务器全部跑通，再由 Zhixiang 部署到真服务器测。

### 3. 期末材料

报告里"安全"和"家长端"两节归你写（`docs/SAFETY.md` 可以直接用），交给 Shilin 汇总。

| 内容 | 材料从哪来 |
|---|---|
| 背景、目标用户、功能 | `README.md` |
| 系统架构图 | `docs/architecture.html` |
| 硬件（ESP32-S3、麦克风、喇叭、灯、旋钮） | `firmware/include/pins.h`、Zhixiang |
| 云端流程与接口 | `docs/API.md` |
| 算法（扒谱、生成） | `docs/WORKLOG.md`、`eval/results.json` |
| 安全与隐私 | `docs/SAFETY.md` + README 的"安全与权限隔离" |
| 评测：耗时、准确率、听感评分 | 耗时找 Zhixiang、`docs/final/listening_tests.md` |
| 成本 | 找 Zhixiang（AWS + fal 账单） |

---

## 开工前检查清单（确保没有卡点）

**你们不需要 AWS 账号，也不需要板子。** 所有开发都能在自己电脑上完成，Zhixiang 负责上线。

| 需要什么 | 怎么拿 | 卡住了怎么办 |
|---|---|---|
| 代码 | `git clone https://github.com/lzxgetoffearly-a11y/musepal` | 仓库是公开的，能直接克隆 |
| 推代码的权限 | 告诉 Zhixiang 你的 GitHub 用户名，他把你加成协作者；或者先 Fork 再提 PR | 两种都行，别直接推 `main` |
| Python 环境 | Python 3.12，`cd cloud && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` | 跑 `.venv/bin/python -m pytest -q tests` 应该显示全部通过 |
| 不花钱地跑一遍流程 | `.venv/bin/python make_song.py tests/fake_hum.wav --generator fake` | 这一步不需要任何密钥 |
| 真的生成歌（要花一点钱） | **自己注册 fal.ai 拿一个 API key**，写进 `cloud/.env`（复制 `.env.example`）。或者找 Zhixiang 私下要共用的 key | `.env` 已被 gitignore，**绝不能提交** |
| 在自己电脑上跑完整服务器 | `cd cloud && .venv/bin/uvicorn server.app:app --port 8000`；本地不设令牌时不用认证，歌存在 `cloud/data/`，不连 AWS | 打开 `http://localhost:8000/docs` 能直接试所有接口 |
| 测试用的哼唱 | 仓库里有 `cloud/tests/fake_hum.wav`（合成的）；自己用手机录，再转成 WAV：`ffmpeg -i in.m4a -ac 1 -ar 16000 out.wav`，放 `cloud/hums/`（不会被提交） | 想用板子录的真实哼唱，找 Zhixiang 私下要 |
| 真钢琴音色（Shilin） | Mac：`brew install fluid-synth`，音色库自己下载一个 General MIDI 的 `.sf2`（比如 FluidR3_GM），路径用环境变量 `MUSEPAL_SF2` 指定。服务器上 Zhixiang 已经装好：`/usr/share/sounds/sf2/FluidR3_GM.sf2` | 代码必须在找不到音色库时自动退回正弦波 |
| 真服务器地址和 App 令牌 | 只有网页上真服务器测试时才需要，找 Zhixiang 私下要（不写进仓库）。开发阶段用本地服务器，不需要令牌 | 设备令牌和 AWS 密钥不会发给你们，也用不到 |
| 在板子上听效果 | PR 合并后 Zhixiang 部署，在板子上录给你们听 | — |

### 规则

1. 每个任务开一个分支，提 Pull Request，Zhixiang 审核后合并。CI（GitHub Actions）会自动跑测试和编译固件，有红叉先修。
2. **不提交**：任何密钥（`.env`、`secrets.h`、证书）、录音、服务器 IP。
3. `cloud/musepal/pipeline.py` 两人都会改：Shilin 改生成参数，Simiao 只在里面加两处安全检查调用。`cloud/mock_server/app.py` 也是两人都会改（Shilin 加 `vocals`，Simiao 加任务列表接口）。PR 尽量小，先合 Shilin 的。
4. 有问题在群里 @Zhixiang；接口以 `docs/API.md` 和 `http://localhost:8000/docs` 为准。
