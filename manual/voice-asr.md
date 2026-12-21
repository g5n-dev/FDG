# 本机离线语音转写

只有录音时，可在导入通话前生成带时间戳的草稿，逐段确认客户与坐席身份，修正文本和时间后再导入。生成草稿本身不创建通话、样本或标注记录。

在语音客服的标注页选择一段有授权录音的通话，单次最多 30 秒。系统只返回中文转写建议。请回放原声核对人名、金额、业务术语和否定词，再决定是否采纳。人工标注版本和导入原文不会因发起识别而改变。

## 安装与配置

主服务和默认测试都不依赖语音模型。在项目根目录使用独立的 Python 3.12 环境安装可选依赖。以下命令只安装运行库，不下载模型。

```sh
uv venv --python 3.12 .venv-asr
uv pip install --python .venv-asr/bin/python \
    'faster-whisper==1.2.1' 'ctranslate2==4.7.1' 'av==17.0.1'
```

已有可用的 `.venv-asr` 时请跳过创建步骤。隔离网络环境可先准备与目标平台匹配的依赖包，再给第二条命令加上 `--no-index --find-links /path/to/wheels`。实测在 PyAV 19.1.0 下，以上版本的 faster-whisper 无法按原有参数解码 WAV，因此固定使用 PyAV 17.0.1。

服务进程从项目的 `.venv-asr/bin/python` 启动识别子进程。模型按 base、tiny 的顺序从服务账户的 `~/.cache/huggingface/hub/models--Systran--faster-whisper-*/snapshots/` 查找。快照必须有 `config.json`、`model.bin`、`tokenizer.json` 和 `vocabulary.txt` 或 `vocabulary.json`，以及模型附带的其他配置。迁移缓存时注意原有符号链接指向的文件也要可读。服务不会主动下载模型。

可在启动服务前指定已有的本地解释器和模型目录。目录直接指向包含模型文件的那一层。启用 large-v3 前建议用下方方法实测本机时延。配置变更后重启服务。

```sh
export FDG_ASR_PYTHON="/path/to/asr-env/bin/python"
export FDG_ASR_MODEL_DIR="/path/to/local-model"
```

运行 `make verify-voice-asr` 时，构建与浏览器验收都使用 `frontend/out-verify`，保留本机工作台的 `frontend/out`。请与 `make verify`、`make demos` 错开执行，避免同时写入同一验收目录。离线运行前还需备齐项目依赖、[Chromium 缓存与系统库](06-engineering.md#浏览器准备)。

## API 和数据范围

两种转写都需要 FDE 会话、`X-Tenant` 和 `X-CSRF-Token`。系统在识别前后检查当前权限。两种请求共用同一个模型和并发限制。

### 导入前生成整通草稿

`POST /api/voice/projects/{project_id}/contracts/{version}/transcribe-draft` 接受 `{"audio_authorized":true,"audio_wav":"纯 Base64 编码","duration_ms":9364}`。只可提交已获授权的 16 位 PCM WAV，单声道或双声道，采样率 8–48 kHz，最长 5 分钟，最大 8 MiB。填写的时长与实际录音相差不得超过 50 毫秒。推理前后都核对租户和合同版本，期间不占用数据库连接。WAV 仅在内存和本机管道中传递，服务端不保存本次上传或返回的草稿。

返回值包含 `model` 和 `segments`。每段仅含整数毫秒 `start_ms`、`end_ms` 和脱敏后的 `text`。本机语音活动检测器根据停顿分段，约 500 毫秒的静默可形成新段，连续长段会在约 25 秒内切分。说话人交替、抢话和短促回应可能落在同一段，请对照录音拆分、校时和指定角色。识别结果不提供说话人身份，也不推断解决状态。

使用 `make verify-voice-asr` 在本机实测「故障工单进度查询」这通 9.364 秒的双角色合成录音。base 模型生成草稿耗时 1.519 秒。客户提问落在 104–3,256 毫秒，坐席回答落在 5,448–9,364 毫秒。语音检测会保留边缘静音，因此草稿边界与手工切分点可能不同。对「服务投诉转接」这类双方抢话的录音，自动分段可能合并两人的话。运行 `.venv/bin/python -m pytest -q tests/test_voice_asr_draft.py` 可检查权限、无模型降级、时间换算和无持久化行为。

### 已导入录音的选段转写

`POST /api/voice/calls/{id}/transcribe` 使用当前会话、`X-Tenant` 和 `X-CSRF-Token`。仅该工作区的 FDE 可用。请求体示例为 `{"start_ms":200,"end_ms":3111}`。两个值都是整数毫秒，从通话开始计时，前闭后开。响应为 `{"text":"…","model":"faster-whisper-base"}`。手机号、身份证号和邮箱按平台已有规则脱敏，仍需人工核对其他敏感信息。

每个服务进程按需启动一个常驻识别进程，用 CPU int8 和 4 个推理线程。读取时只从已授权的 SQLite 录音中提取所选 PCM 帧。推理前关闭数据库事务，只把片段通过本机管道交给模型。识别结束后再次检查会话、租户、录音授权和样本可见性。识别不向外部服务发送音频，不生成临时音频文件，不在数据库中保存建议，响应禁止缓存。

| 返回码 | 原因与处理 |
| --- | --- |
| 401、403、409 | 会话、身份、工作区或请求校验不匹配，请重新确认登录与工作区。 |
| 404 | 录音不存在、未授权或关联样本当前不可见。 |
| 422 | 选段为空、超过 30 秒、超出通话时长或未识别出清晰语音。请调整范围。 |
| 429 | 同一服务进程正在处理另一段录音。按 `Retry-After` 提示稍后重试。 |
| 503 | 本地依赖或模型未就绪，或识别进程异常退出。仍可手动标注。 |
| 504 | 选段识别超过 45 秒或整通草稿识别超过 180 秒。进程已终止，下次请求会重新加载模型。 |

## 可复现实测

在项目根目录运行以下命令。它使用临时测试库、演示合同和仓库中的合成录音 `fdg/assets/voice-demo.wav`，不接触工作台业务数据。

```sh
.venv/bin/python - <<'PY'
from time import perf_counter
from tests.support import fresh_app, client_for
from tests.test_voice_calls import URL, ok, project

app = fresh_app()
try:
    client = client_for(app)
    agreement = project(client)
    path = f"/api/voice/projects/{agreement['project_id']}/contracts/1/calls"
    row = next(r for r in ok(client.get(path))["items"] if r["external_id"] == "DEMO-06")
    for start, end in ((200, 3111), (5511, 9064), (3111, 5511), (200, 3111)):
        t = perf_counter()
        result = client.post(f"{URL}/{row['id']}/transcribe",
                             json={"start_ms": start, "end_ms": end})
        print(start, end, result.status_code, result.json(), round(perf_counter() - t, 3))
finally:
    app.state.tmpdir.cleanup()
PY
```

本机使用 Chromium 和 faster-whisper-base 复核「故障工单进度查询」。草稿与客户选段的识别结果均保留了原句中的故障、查单和转人工含义。浏览器采用草稿后再次识别首段，单次耗时 0.491 秒。以上数值仅针对这条合成录音，不能据此估算真实话务的识别准确率或时延分布。用 `.venv/bin/python -m pytest -q tests/test_voice_asr.py` 验证无模型环境下的授权、时间边界、故障恢复和并发行为。
