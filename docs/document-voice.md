# 文档语音录入

## 写一段需求

1. 打开「文档中心」，新建文档或打开可编辑的文档。在需要插入文字的位置点一下。
2. 点击工具栏的「语音」。连接本机工作台时默认选中「本机 Qwen」，也可从右上角「…」进入「本机 Qwen 语音录入」。打开面板不会自动录音。点「开始录入」，首次使用时在浏览器中允许麦克风。看到录音计时后再说话。
3. 点「停止录入」结束。每段最多 29 秒，到时自动停止，转写在停录后进行。等文字出现后可以直接改字，也可以点「继续录入」追加内容。窄屏下可用右上角箭头收起面板。
4. 核对金额、时间、否定词和专有名词。点「插入」或在校对框按 ⌘ / Ctrl + Enter。插入后可撤销、重做，按文档原有设置自动保存或手工保存。
5. 如需用这段话生成需求，请先保存，再从「AI 分析与评审」继续。仅停留在校对框内的文字不会参与分析。

例如在「门店订单部分取消」中选中一段原文，口述补充说明。确认插入时文字接在选区之后，原文与已有格式保留。标题和图注只接受单行文字。录入表格时先点具体单元格。

- **位置变了**　如果协作者改过同一段或表格，先处理文档变更，再点新的插入处，按「使用新光标」重新定位。平台不会用口述内容覆盖别人刚写的文字。
- **暂时不写了**　点「取消」会丢弃未插入的文字。录入时按 Esc 可停止。切换到后台会尝试停止采集。离开页面、重新加载或撤权时，不能依靠草稿恢复尚未插入的内容。
- **听不到声音**　确认站点及系统允许麦克风，选择正确的输入设备。Qwen 录音至少 0.3 秒。遇到忙碌、权限变化、断线或超时，请确认连接与权限后重新录入。平台不保存录音供重试。

## 使用浏览器离线语音包

在「语音」面板的下拉框改选普通话、英语或中文繁体，点「开始录入」检查浏览器的设备端识别能力。离线编辑时默认选中普通话。部分环境首次使用会显示「安装语音包」，点击后由浏览器下载，完成后需再次点击开始录入。支持实时预览时，显示的末句可能继续变化。

如果浏览器不支持、安装后没有文字或识别中断，可点「改用本机 Qwen」或在下拉框选择「本机 Qwen」，然后开始录入。两种方式均不会自动切到云端。已装语音包不保证每种浏览器都能听写成功。浏览器方式可配合已打开的离线草稿使用，Qwen 方式需要连通本机工作台。

## 数据与权限

- 设备端识别只允许启用本地处理的浏览器接口。平台不接收这一路的音频。参见 [MDN 的本地识别说明](https://developer.mozilla.org/en-US/docs/Web/API/SpeechRecognition/processLocally)。
- 本机 Qwen 仅在本机回环地址启用。浏览器先检查登录和编辑权限，再采集语音。停录后把单声道 16 kHz 音频交给同源工作台。平台用内存和进程管道传递音频，不将其写入文档、草稿、操作日志或数据库。每次转写会校验模型文件，禁用联网取模型，同一服务进程一次只接受一段。
- 转写前后都复核会话、项目和文档授权。撤权再授权后需重新打开文档。确认插入的文字与手动输入一样，遵循文档的共享、版本和离线草稿规则。

## 为另一台 Mac 准备本机 Qwen

工作台自带浏览器入口。以下步骤只用于给新机器增加 Qwen 方式，已配置的工作台无需重复安装。实测环境为 Apple Silicon、macOS 26、原生 arm64 Python 3.11，使用 [MLX 社区的 Qwen3-ASR 0.6B 四位量化版](https://huggingface.co/mlx-community/Qwen3-ASR-0.6B-4bit/tree/313d850181767edf09f00a9c289becca70e58cd0)。[依赖文件](qwen-asr-macos-arm64.lock)锁定该环境的安装包和校验值。应用不会自动下载依赖或模型。

在项目根目录执行以下命令。仅安装时需要访问软件包源和模型仓库。首次安装前 `.data/model-runtime/voice-69` 应不存在，以免混入其他版本。若曾中断，仅补齐缺失步骤并重新校验。

```sh
set -e
runtime=.data/model-runtime/voice-69
test ! -e "$runtime"
mkdir -p "$runtime/model"
python3.11 -m venv "$runtime/venv"
"$runtime/venv/bin/python" -m pip install --only-binary=:all: --require-hashes -r docs/qwen-asr-macos-arm64.lock
"$runtime/venv/bin/python" -m pip check
python3.11 - <<'PY'
from pathlib import Path
import subprocess
from rdplatform.voice_worker import FILES, verify

folder = Path(".data/model-runtime/voice-69/model")
source = "https://huggingface.co/mlx-community/Qwen3-ASR-0.6B-4bit/resolve/313d850181767edf09f00a9c289becca70e58cd0"
for name in FILES:
    subprocess.run(["curl", "--fail", "--location", "--proto", "=https",
                    "--output", str(folder / name), f"{source}/{name}"], check=True)
verify(folder)
PY
```

九个文件名和 SHA-256 都由 [转写进程](../rdplatform/voice_worker.py)核对。不要把权重、录音或虚拟环境提交到 Git。安装失败时检查文件是否齐全、平台进程是否能读到该目录以及机器是否支持所用 Metal 版本。可用一篇测试文档录入短句，确认校对时正文保持原样，插入保存后重开仍有该句。
