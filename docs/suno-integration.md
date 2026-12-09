# MusePal Suno 集成与部署

## 已验证的访问能力

2026-12-08，MusePal 的独立 Python 客户端通过 Suno 动态注册了自己的公开客户端，使用 OAuth 授权码、PKCE S256 和 localhost 回调完成授权。重启 Python 进程后，官方 MCP 的 `account-usage`、`tools/list`、`audio-retrieve` 和 `audio-wait` 可用。主动刷新访问令牌后再次查询账户成功。运行时在令牌临近到期和收到第一个 401 时刷新。刷新失败需要重新授权。单次刷新已实测，长期可用性和 Suno 的运营条款要单独确认。

账户显示 Pro，每月 2,500 生成额度和 20 下载额度，模型为 `v6-mini`、`v6` 和 `v6-wild`。工具清单包含 Cover、上传、等待和下载。Cover 可传已审核音频 ID、歌词、风格、模型、15–360 秒目标时长和计划支持的 `controls.audio_influence`。此次没有消耗额度验证 Pro 控制项。两首已有成人 Cover 已确认完成，分别为 15.16 和 14.76 秒。官方 MP3 入口要求确认消耗额度，本轮选择暂停下载。

- [Suno MCP](https://suno.com/mcp)
- [官方下载额度](https://help.suno.com/en/articles/13926209)
- [Suno REST 合作平台](https://platform.suno.com/)
- [Suno 服务条款](https://suno.com/terms)

Suno 开发者 REST 通过单独的[合作申请](https://www.linkedin.com/feed/update/urn:li:activity:7478118637384396801/)开通。本实验已核实个人 OAuth 授权；该授权的官方 `audio-download` 工具要求用户身份和 `download` scope，工具文档注明 API key 不适用。独立 REST 合作权限和相应的导出接口需要获批后核实。

## 本地运行

在 `cloud/` 中运行，使用受限本机目录存放 OAuth 记录。首次执行会打开 Suno 官网页面。账户授权后可退出或重启 Python，保持登录期间不依赖 Codex 或 ChatGPT。

```sh
python suno_local.py authorize --generation
python suno_local.py usage
python suno_local.py refresh
python -m pytest -q tests
```

成人样本必须取得声音主体同意和上传权利。下面的命令会产生 Cover；若官方响应要求下载额度，最后一个选项会确认使用最多一个额度。生成前确认两个动作的预算。将音频和报告留在 Git 忽略的 `cloud/out/` 或私有目录。

```sh
python suno_local.py adult-cover /path/to/consenting-adult-original.m4a \
  --out out/adult-suno-test --adult-recording-authorized \
  --model v6-mini --duration 15 --approve-download-credit
```

## Phase 3 生成策略

| `GENERATOR` | 行为 |
| --- | --- |
| `suno` | 只使用官方 Suno MCP Cover。 |
| `fal_acestep` | 只使用原有 ACE-Step 1.5 Cover，仍为默认配置。 |
| `auto` | 先尝试 Suno。只有 Cover 提交前已确认的网络传输故障、超时或 HTTP 502/503/504 才能切到 fal。 |
| `fake` | 使用合成旋律免费验证 API、转码、存储和通知。旧的快速版只在此模式保留。 |

公开设备 API 适用儿童产品门槛。原录音仅在私有任务目录中供本地转写和扒谱使用，准备后或失败时删除，所有模式均跳过原录音的 S3 归档。真实生成器只接收经审核歌词和音符重建的 WAV。默认人声开启，家长 API 可用 `vocals=false` 请求纯伴奏。Suno 的 Cover schema 没有 `instrumental` 字段，因此使用 `[Instrumental]`、风格说明和 `negative_style`。实际演唱和纯伴奏效果仍需要试听和输出审核。成功识别的受审唱词搭配单遍参考旋律。原音高细节、演唱腔调和旋律保真仍需对照验收。标题使用任务创建时间和纽约时区。

真实模式需要已验收的本地 T3 模块，运行时通过 `MUSEPAL_CHILD_SAFETY_MODULE` 指定。模块须提供 `review_input(title, lyrics, melody_wav, vocals)` 和 `review_output(audio_path, vocals)`，只在明确通过时返回布尔值 `True`。输入须检查内容和可识别信息，输出须检测成品中的人声和内容安全，并核验对人声模式的要求。模块缺失、异常或拒绝均会阻止交付，拒绝的成品不会写入歌单或通知设备。当前分支只含门控和测试用替身，完整 T3 仍是依赖。成人授权原声仅由独立的本地 CLI 和一次性 LAN 运行器处理。其路径不进入 `auto`。

提交 Cover 前先保存本地状态；请求返回后保存候选片段 ID。片段完成后选择并锁定一首，先确认是否需要购买下载额度，再按领取授权执行一次确认。收到不明结果时不会重发 Cover 或另买一次下载；可查询同一片段、刷新下载链接或使用已验证的本地 MP3。已知片段若遇可恢复的网络／文件错误，下次服务启动自动尝试恢复一次。此前下载确认结果丢失且仍要求额度时报告 `suno_download_confirmation_unknown`。同一 Job 的最终 ID 固定，先写 MP3 和设备 WAV，最后提交 metadata。恢复时先检查是否已有完整发布记录，已交付歌曲不重发 MQTT。实时 MQTT 仍是 QoS 1，板端强一致去重不在本次验收范围内。

授权、额度或配置错误直接报告。版权、内容安全、隐私拒绝、取消、提交状态不明、已接受后的失败均禁止切换生成器。当前取消由调用方传入本地事件，阻断后续轮询／下载／回退。已有 Suno MCP 工具清单没有 Cover 服务端撤销工具。公开 HTTP 取消接口尚未增加。ACE-Step 提交不明时也终止，尚未实现重新连接已提交的 fal 任务。旧板 HTTP 不带幂等键时仍可使用现有接口，新客户端可携带 `Idempotency-Key` 让重发同一录音复用任务。部署使用一个 FastAPI 服务进程，任务锁防止同一数据目录重复处理同一个 Job。

## 成本和运行条件

- Phase 1 成功样本一次 Cover 返回两个版本，生成额度从 2500 到 2490，下载一个官方 MP3 后下载额度从 20 到 19。依据单次观测，2490 个生成额度约可发起 249 次同成本 Cover。若每首交付都需 1 个下载额度，当前可交付上限约 **19 首**，由下载额度决定。失败、套餐、模型和下载政策变化都会影响估算。Phase 3 没有发起真实生成、下载或查余额。
- OAuth 缓存使用 0600 文件，旋转的 refresh token 原子保存，文件锁保证并发 401 只刷新一次。进程重启读取同一私有缓存。刷新失效报告重新授权，由操作人用原独立客户端完成人工浏览器授权。长期无人值守、实际 API 配额、儿童处理及分发权需由 Suno 正式确认。
- 以交接记载的 2 vCPU、2 GiB ARM64 服务器作资源分析。Suno MCP 是 HTTPS 客户端，无本地生成模型或 GPU 依赖。输入 ASR 要单装兼容目标 Python/Linux ARM64 的 faster-whisper、CTranslate2 和预下载多语言模型。代码使用 CPU int8、两个线程及串行 ASR。建议先基准测试 base，记录 p95、进程内存峰值和生成同时运行时的负载，再考虑 small 或成品 ASR。上游 small int8 的约 1.48 GB 测量来自另一平台，不能套用到这台服务器。服务器与长期服务均未在 Phase 3 验证。[AWS t4g 规格](https://docs.aws.amazon.com/ec2/latest/instancetypes/gp.html) · [faster-whisper 基准](https://github.com/SYSTRAN/faster-whisper)
- `KEEP_WARM_S` 默认关闭。只有显式给 fal 模式设置正值且审核模块可用时，才保留既有付费预热行为。Suno、auto 和 fake 不触发预热。

## 本地端到端测试范围

Phase 3 用 Mac 上已安装的 base / small 模型，离线重跑授权成人录音、合成哼唱和加噪成人录音。成人原录音和合成哼唱在两个模型上都落入 `lyrics_uncertain`，加噪样本均为 `no_lyrics_detected`，六次都使用预审词库。后者只表示未检测到可用词，无法凭此确定输入是纯哼唱。可靠识别还要求每一行精确命中已审核清单，自动化测试覆盖保留原词、疑似歌词和未检测到词。没有添加自动改写自由文本。现有样本量不足以证明中文演唱的分辨率、原词保留率或旋律保真。

通过真实 FastAPI 路由上传测试输入，检查 202、任务完成、设备 WAV、MP3、歌单和 `song_ready` 的载荷。Suno 数据和 MQTT 发布使用模拟，本地文件存储代替 S3。用 Simiao 的 T4 静态页面在 Chrome 测到新歌自动出现并播放完毕。当前基线没有 T4 的 recent jobs 接口，浏览器测试单独挂了一个本地路由；正式验证需部署 T4 的正式接口和页面。

## 实体板单次成人测试

从 `cloud/` 运行 `python -m server.adult_suno --host <本机局域网 IPv4> --port 8768 --data-dir <新私有目录> --local-config <私有 JSON 配置> --authorized-adult-recording`。私有 JSON 包含测试专用的 `device_id`、`device_token` 和 `app_token`，配置和数据目录禁止其他账户访问。运行器强制使用本地存储，跳过 AWS，沿用设备任务轮询和家长端播放接口。

录音入口启动时锁定。操作人核实成人同意和一次 Cover 预算后，在独立数据目录创建 `arm-once` 文件。首个有效且来自指定设备的 WAV 消耗此资格。运行器在报告中登记成品 ID，并在发起官方下载前等待操作人批准。获批后，将成品 ID 写入同目录的 `approve-download` 文件。若官方接口要求消耗一个下载额度，运行器只提交一次确认。原始 WAV、转录和提交歌词、生成参数、MP3、设备 WAV、阶段耗时均保存在该次的私有本地目录或其本地存储中。

原固件 `API_BASE` 为编译时参数。配置应用时使用独立本地地址和令牌，留存并验证与板子当前内容一致的回滚应用镜像。只写地址 `0x10000` 的应用，保留原 bootloader、分区表和其他分区。测试端口必须能通过局域网连通，校园网客户端隔离时使用支持同网互访的私有热点。

## 正式部署方案

1. 由 Zhixiang 与 Suno 确认 MusePal 服务端、自动调用、可恢复的账户授权、家庭设备和网页播放的文件导出及分发权，确认套餐额度、并发、数据用途、训练排除、保留和删除。个人 Pro 仍用于经授权的成人原型。由儿童产品负责人评估适用法律及家长同意与删除流程。儿童语音及可识别转录不离开 MusePal 的受控环境。[FTC COPPA 指南](https://www.ftc.gov/business-guidance/resources/complying-coppa-frequently-asked-questions)
2. 完成本地歌词质量和成品人声安全检查。以有授权的成人演唱、纯哼唱、难以识别的输入逐项核实；安全检查不过的成品在写入歌单或发通知前拦截。对受控原始录音、衍生数据、歌词和成品分别落实保留与删除。
3. 创建独立测试环境与 S3 桶、IoT 设备证书和主题、App/设备令牌。Suno 授权保存在权限受限的服务凭据存储中，测试令牌不与个人原型共用。保留独立的回滚配置。确认家长端 T4 构建已发布到该环境，使用独立 staging 设备或拥有可逆连接配置的测试板。
4. 用同一成人样本分别跑 fal 与 Suno。确认 202、上传审核、任务结束、完整 MP3、设备 WAV、S3 对象与 MQTT `song_ready`，听到板子播完，再打开家长页播放同一首歌。记录延迟、失败率和成本，并模拟 OAuth 撤销、额度不足、队列超时、版权拒绝和进程重启。
5. 只有审批与验收通过后，Zhixiang 才通过部署流程为受控用户切换 `GENERATOR=suno`。异常时停止接收新 Suno 任务并排空队列，然后切回 `GENERATOR=fal_acestep`，保留历史产物与原有 API。版权拒绝的请求仍保持失败状态。
