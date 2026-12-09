# MusePal 开发者 AWS 权限与部署指南

> 给有部署权限的开发者（Zhixiang、Shilin）看。没有 AWS 权限的同学只需要 `docs/TEAM.md` 里的本地开发步骤。
> 这里**不写任何密钥、账号号码或服务器 IP**；这些由 Zhixiang 私下给你。

## 1. 整体设计

```
你的 Mac ──(你自己的 AWS 临时凭据：IAM 用户 + 手机验证码 MFA + 切换到 MusePalDeveloper 角色)──▶ AWS
   │
   ├─ deploy/deploy.sh status / logs / jobs        → SSM 文档 MusePal-Status / -Logs / -Jobs（只读）
   ├─ deploy/deploy.sh deploy staging <分支>        → MusePal-Deploy env=staging（任何已推送的分支）
   ├─ deploy/deploy.sh release <提交号|main>        → MusePal-Deploy env=prod（只接受 main 上、CI 全绿的提交）
   ├─ deploy/deploy.sh rollback prod|staging        → MusePal-Rollback（切回上一版）
   └─ deploy/deploy.sh tunnel                       → MusePal-StagingTunnel（把测试环境转到你电脑的 localhost:8080）

服务器 musepal-server（同一台 EC2）
   ├─ 正式环境 musepal          127.0.0.1:8000 ← Caddy :80 对外；数据在 S3 + /opt/musepal/data；MQTT 推给真板子
   └─ 测试环境 musepal-staging  127.0.0.1:8080 只在本机；数据在 /opt/musepal-staging/data；没有 MQTT；
                                 密钥在 SSM /musepal/staging/*；默认假生成器（GENERATOR=fake）
```

- **不用 SSH、不发服务器私钥、不给 root 命令行。** 开发者只能运行 6 个固定的 SSM 文档（`deploy/ssm/`），它们只会调用服务器上 root 拥有的脚本 `/usr/local/sbin/musepal-ops`（源码 `deploy/server/musepal-ops`）。
- **代码来自 GitHub。** 服务器按提交号从公开仓库拉代码，每个版本放一个独立文件夹 `/opt/<环境>/releases/<时间>-<提交号>`，`current` / `previous` 是软链接。部署前自动等正在生成的歌做完（最多 10 分钟），重启后做健康检查，失败自动回滚。
- **正式环境的门槛：** 提交必须已经在 `main` 上，并且 GitHub CI 全部通过，否则服务器拒绝。
- 所有操作都留记录：AWS 的 Run Command 历史 / CloudTrail 记下是谁、什么时候、跑了什么；服务器日志里有 `musepal-ops` 的部署记录。

## 2. 权限范围（MusePalDeveloper 角色）

策略原文：`deploy/iam/`（账号号码、实例号用占位符）。

| 能做 | 不能做 |
|---|---|
| 看 EC2 实例、监控图表 | 改实例、开关机、改防火墙（安全组） |
| 通过固定文档看服务状态、日志、最近任务 | 任意命令 / root shell（`AWS-RunShellScript`、交互式 Session） |
| 部署任意分支到测试环境；发布 main 到正式环境；回滚 | 读或改任何密钥（SSM 参数、KMS 解密） |
| 读 S3：`songs/` `meta/` `hums/`（孩子原始录音，已获同意，仅用于开发调试，**不许下载到个人网盘或发给别人**） `jobs/` `experiments/` `dev/` | 写 S3 除 `dev/` 以外的任何位置；删除歌曲 |
| 写 / 删 S3 `dev/`（实验文件） | IAM、组织、账单设置 |
| 看 IoT 配置；用 MQTT 测试客户端订阅 `musepal/#`；只能向 `musepal/test-001/…` 发消息 | 改 IoT 证书 / 策略；冒充真板子 `musepal-001` 连接 |
| 读 CloudWatch 日志（如果以后开） | — |

## 3. Shilin 第一次登录（网页）

> **Zhixiang 先做一次（只有他能做，密码不经过任何 AI / 聊天记录）：** IAM → Users → `shilin` → Security credentials → Console access → Enable → Custom password（自己生成一个随机密码）→ 勾选 "User must create a new password at next sign-in" → Apply。然后私下把登录网址、用户名、初始密码发给 Shilin（密码和网址分开发）。
> 已经建好的东西（2026-12-09）：用户 `shilin`（在组 `MusePalDevelopers` 里，没有访问密钥）、角色 `MusePalDeveloper`（必须 MFA，凭据 1 小时过期）、策略 `MusePalDeveloper`、6 个 SSM 文档、服务器上的测试环境。组里还挂了 AWS 自带的 `SignInLocalDevelopmentAccess`，这样 `aws login` 能直接用网页登录换临时凭据，**永远不需要访问密钥**。

Zhixiang 会私下给你三样东西：**登录网址**（形如 `https://<账号号码>.signin.aws.amazon.com/console`）、**用户名** `shilin`、**一次性初始密码**。

1. 打开登录网址，用户名 + 初始密码登录，按提示设置新密码。
2. **绑定 MFA（必须，不绑什么都做不了）：** 右上角用户名 → Security credentials → Multi-factor authentication (MFA) → Assign MFA device → 选 Authenticator app，用手机上的 Google Authenticator / 1Password / Authy 扫码，连续输入两个验证码。设备名填 `shilin-phone`。
3. **退出再登录一次**（这次会要验证码）。
4. **切换到开发者角色：** 右上角用户名 → Switch role →
   - Account：Zhixiang 给你的 12 位账号号码
   - Role：`MusePalDeveloper`
   - Display name：`MusePal Dev`
   切换成功后右上角显示 `MusePal Dev`。以后点右上角就能一键切换。
5. 记下你的 MFA 设备号：Security credentials 页面 MFA 那一行的 Identifier（形如 `arn:aws:iam::<账号>:mfa/shilin-phone`），命令行要用。

## 4. 在 Mac 上配置命令行

```bash
brew install awscli                       # 需要 AWS CLI 2.32 以上（有 aws login）
brew install --cask session-manager-plugin # 测试环境隧道要用
aws --version
```

先登录一次，让 AWS CLI 自己生成 `shilin` 这个配置（问区域就回车用 us-east-1）：

```bash
aws login --profile shilin        # 浏览器弹出登录页（用你的 IAM 用户 + MFA 登录），点 Allow；终端窗口别关
```

然后编辑 `~/.aws/config`，在末尾加一段（尖括号换成真实值，这个文件只在你电脑上，不要提交）：

```ini
[profile musepal]
region = us-east-1
source_profile = shilin
role_arn = arn:aws:iam::<账号号码>:role/MusePalDeveloper
mfa_serial = arn:aws:iam::<账号号码>:mfa/shilin-phone
role_session_name = shilin
duration_seconds = 3600
```

以后登录过期了（报 "session has expired"），再运行一次 `aws login --profile shilin`。

> 如果终端里 `aws login` 卡住或报 "connection refused"：说明浏览器回来时终端那边已经退出了，重新运行一次，等浏览器出现再操作。实在不行用 `aws login --profile shilin --remote`（复制网址到浏览器，再把页面给的代码粘回终端）。

验证权限（第一次会问 MFA 验证码，输手机上的 6 位数）：

```bash
aws sts get-caller-identity --profile musepal           # 应显示 assumed-role/MusePalDeveloper/shilin
export AWS_PROFILE=musepal
aws s3 ls s3://musepal-songs-<账号号码>/songs/ | head   # 能列出歌曲 = 读权限 OK
echo test > /tmp/t.txt && aws s3 cp /tmp/t.txt s3://musepal-songs-<账号号码>/dev/shilin/t.txt   # 能写 dev/
aws s3 cp /tmp/t.txt s3://musepal-songs-<账号号码>/songs/t.txt   # 应该失败 AccessDenied（正常）
aws ssm get-parameter --name /musepal/fal_key           # 应该失败 AccessDenied（正常，密钥看不到）
deploy/deploy.sh status                                 # 在仓库根目录运行，能看到 prod / staging 状态
```

## 5. 日常用法（在仓库根目录）

```bash
export AWS_PROFILE=musepal
deploy/deploy.sh status                    # 两个环境的状态、当前版本、内存、硬盘
deploy/deploy.sh logs staging 200          # 测试环境最后 200 行日志
deploy/deploy.sh logs prod 100             # 正式环境日志（只读）
deploy/deploy.sh jobs prod 10              # 最近 10 个生成任务

git push origin my-branch
deploy/deploy.sh deploy staging my-branch  # 部署到测试环境（第一次装新依赖会慢几分钟）
deploy/deploy.sh tunnel                    # 另开一个终端窗口；然后浏览器打开 http://localhost:8080/docs
                                           #   家长网页：http://localhost:8080/app/   （Ctrl-C 关闭隧道）
```

测试环境说明：
- 只在服务器本机 8080 端口，外网访问不到；必须用 `tunnel`。
- 用自己的数据目录，**不会**动正式歌曲；**没有 MQTT**，不会推到任何板子；默认用假生成器（不花钱）。
- 需要真 AI 生成时：请 Zhixiang 把开发用 fal key 存到 SSM `/musepal/staging/fal_key`，并把 `/etc/musepal/staging.env` 里的 `GENERATOR` 改成 `fal_acestep`。
- 测试时上传录音用 `POST /v1/hums`（Swagger 页面里能直接选文件），设备号用 `test-001`。

### 发布到正式环境

1. 分支提 PR → CI 全绿 → 合并到 `main`（Zhixiang 审核）。
2. 等 main 上的 CI 也跑完变绿（GitHub 页面上提交旁边是绿勾）。
3. `deploy/deploy.sh release main`（或写具体提交号），提示时输入 `release` 确认。
4. 看结果是 `DEPLOYED prod <提交号>`；再 `deploy/deploy.sh logs prod 50` 看一眼没有报错。
5. 告诉 Zhixiang 在板子上试一首。

### 回滚

```bash
deploy/deploy.sh rollback prod      # 切回上一个版本并重启（同样会等正在生成的歌做完）
```

## 6. 只有 Zhixiang 能做的事

- 改 IAM 权限、安全组、实例类型；增删开发者（加到 IAM 组 `MusePalDevelopers` 即可）。
- 改密钥：SSM `/musepal/*`（正式）和 `/musepal/staging/*`（测试）。
- 改服务器配置 `/etc/musepal/*.env`、Caddy、`musepal-ops` 脚本本身：改 `deploy/server/` 后用 Run Command 以管理员身份重跑 `deploy/server/bootstrap.sh`。
- 刷固件、改 IoT 证书和策略。

## 7. 安全规则

- 密钥、账号号码、服务器 IP、`~/.aws/` 里的任何东西都**不进仓库、不发群聊、不贴日志**。
- 孩子的原始录音（`hums/`）只在开发需要时读，不复制到个人网盘、不发给别人，用完删掉本地副本。
- 手机丢了 / 怀疑泄露：马上告诉 Zhixiang，他会停用你的 MFA 和登录。
