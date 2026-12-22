"""Optional, loopback-only Qwen dictation. Audio never enters the document action log."""
import array
import base64
import binascii
import json
from pathlib import Path
import subprocess
import sys
import threading

from . import documents, maintenance
from .domain import PlatformError, seed


RUNTIME = Path(__file__).resolve().parents[1] / ".data/model-runtime/voice-69"
slot = threading.BoundedSemaphore(1)
MAX_BYTES = 30 * 16000 * 2


def ready():
    return ((RUNTIME / "venv/bin/python").is_file()
            and (RUNTIME / "model/model.safetensors").is_file())


def infer(pcm):
    try:
        result = subprocess.run(
            [str(RUNTIME / "venv/bin/python"), "-I", "-B",
             str(Path(__file__).with_name("voice_worker.py").resolve())],
            input=pcm, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=RUNTIME,
            env={"HOME": str(RUNTIME), "PATH": "/usr/bin:/bin", "HF_HUB_OFFLINE": "1",
                 "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                 "TOKENIZERS_PARALLELISM": "false"}, check=True, timeout=60)
        text = json.loads(result.stdout)
        if not isinstance(text, str):
            raise ValueError
    except (OSError, ValueError, subprocess.SubprocessError):
        raise PlatformError("本机 Qwen 语音服务暂不可用，请稍后重试", 503) from None
    text = text.strip()
    if not text or len(text) > 2000:
        raise PlatformError("未获得完整转写，请缩短录入并重试", 422)
    return text


def _authorize(store, actor, scope):
    with store.transaction(write=False) as db:
        current = maintenance.check_actor(db, actor, registered=True)
        state = store.load(db, current.workspace) or seed(current.workspace)
        documents._offline_scope(db, state, current, scope)


def transcribe(store, session, payload):
    scope = {k: v for k, v in payload.items() if k != "pcm"}
    keys = ({"project", "document", "edit_token"} if "document" in scope else {"project", "create_token"})
    if set(scope) != keys or not all(isinstance(v, str) and 0 < len(v) <= 256 for v in scope.values()):
        raise PlatformError("请核对文档与项目授权", 400)
    actor = session()
    _authorize(store, actor, scope)
    if "pcm" not in payload:
        return {"available": ready()}
    if not ready():
        raise PlatformError("本机未安装 Qwen 语音包", 503)
    try:
        encoded = payload["pcm"]
        if not isinstance(encoded, str) or len(encoded) > 4 * MAX_BYTES // 3:
            raise ValueError
        pcm = base64.b64decode(encoded, validate=True)
        if not 9600 <= len(pcm) <= MAX_BYTES or len(pcm) % 2:
            raise ValueError
        samples = array.array("h", pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        if max(samples) - min(samples) < 96:
            raise ValueError
    except (ValueError, binascii.Error):
        raise PlatformError("请录入 0.3 至 30 秒清晰的语音", 400) from None
    if not slot.acquire(blocking=False):
        raise PlatformError("本机正在转写另一段语音，请稍后重试", 429)
    try:
        text = infer(pcm)
        # The user may have signed out, lost access or moved the document while MLX ran.
        latest = session()
        if latest != actor:
            raise PlatformError("会话已变化，请重新打开文档", 403)
        _authorize(store, latest, scope)
        return {"text": text}
    finally:
        slot.release()
