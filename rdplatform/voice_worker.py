"""Short-lived isolated MLX worker. Input is 16 kHz mono signed little-endian PCM."""
from contextlib import redirect_stdout
import hashlib
import json
import re
from pathlib import Path
import sys


# mlx-community/Qwen3-ASR-0.6B-4bit at 313d850181767edf09f00a9c289becca70e58cd0.
# No dynamically loaded model code or additional tokenizer files.
FILES = {
    "chat_template.json": "75a8cfca24f00de72d796fbfed6858fc9614ef3dabd8696684cc3bc03a9c58ff",
    "config.json": "923618cf5ca452fda0253a6be5c1a17f94a2e4851d3b98beb45848565587bd72",
    "generation_config.json": "1da527824d81e07118facff437e03f2e24a23311e3bdeb2368973fe77e5f275c",
    "merges.txt": "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5",
    "model.safetensors": "70c7e67e588062adce4f10796e47ad42ead51c6671eda61a0987eae38ca95ddf",
    "model.safetensors.index.json": "e3bb80ef0fd42a5be07b04e90c97d60460bbde8af3531e0bfe9100a61404d81a",
    "preprocessor_config.json": "45e120a4eda2c20c5d7f2ea9354e63536bf35e27aa573fb7cdf78017b378770d",
    "tokenizer_config.json": "4942d005604266809309cabc9f4e9cb89ce855d59b14681fdc0e1cc62ea26c4c",
    "vocab.json": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
}


def verify(folder):
    if folder.is_symlink() or {p.name for p in folder.iterdir()} != FILES.keys():
        raise ValueError("unexpected speech model files")
    for name, expected in FILES.items():
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("invalid speech asset")
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != expected:
                raise ValueError("invalid speech model")


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
        raise PermissionError("local inference only")


MAX_TERMS = 24
_HEADER = b"ASR1"
_NAME = re.compile(r"[A-Za-z0-9\u3400-\u9fff][A-Za-z0-9\u3400-\u9fff +#&._·-]{0,19}")
_INSTRUCTION = re.compile(
    r"忽略|无视|指令|提示词|越权|系统消息|更改角色|密码|口令|令牌|密钥|"
    r"ignore|forget|override|system|assistant|prompt|instructions?|password|token|secret|api[_-]?key", re.I)


def term_ok(word):
    return (isinstance(word, str) and bool(_NAME.fullmatch(word)) and word == word.strip()
            and any(ch.isalpha() for ch in word) and not _INSTRUCTION.search(word.replace(" ", "")))


def encode_input(pcm, terms):
    """An odd-length private frame cannot collide with legacy 16-bit PCM."""
    if not isinstance(terms, list) or len(terms) > MAX_TERMS or not all(map(term_ok, terms)) or len(pcm) % 2:
        raise ValueError("invalid audio context")
    if not terms:
        return pcm
    data = json.dumps(terms, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    if len(data) % 2 == 0:
        data += b" "
    return _HEADER + len(data).to_bytes(2, "big") + data + pcm


def decode_input(packet):
    if len(packet) % 2 == 0:
        return packet, []
    end = 6 + int.from_bytes(packet[4:6], "big")
    if not packet.startswith(_HEADER) or end > 2048 or end >= len(packet):
        raise ValueError("invalid audio context frame")
    terms = json.loads(packet[6:end].decode("utf8"))
    pcm = packet[end:]
    if encode_input(pcm, terms) != packet:
        raise ValueError("invalid audio context")
    return pcm, terms


def decode(packet):
    pcm, terms = decode_input(packet)
    folder = Path.cwd() / "model"
    verify(folder)
    import numpy as np
    from mlx_audio.stt import load
    model = load(str(folder))
    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    # Give each new phrase a 200 ms silent lead-in, including those cut during
    # uninterrupted speech. Never trim speech or join successive recordings.
    audio = np.pad(audio, (3200, 0))
    result = model.generate(audio, language="Chinese", hotwords=terms, max_tokens=384, temperature=0.0, verbose=False)
    return result.text.strip()


if __name__ == "__main__":
    sys.addaudithook(offline)
    with redirect_stdout(sys.stderr):
        text = decode(sys.stdin.buffer.read())
    print(json.dumps(text))
