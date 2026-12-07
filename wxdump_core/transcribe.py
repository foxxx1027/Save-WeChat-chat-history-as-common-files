"""语音转文字（本地 ASR，可选依赖 faster-whisper）。

- 引擎：faster-whisper（CPU int8），模型 tiny/base/small/medium/large-v3 可选；
  默认 small（中文质量与速度的平衡点；微信语音常带口音，base 以下错字明显）
- 模型下载：首次运行自动从 HuggingFace 拉取；国内网络建议先
  `export HF_ENDPOINT=https://hf-mirror.com`
- 结果缓存：~/.wxdump/transcripts/<音频文件名>.txt（重复导出不重复转写）
- 全程本地处理，不上传任何音频
"""
from __future__ import annotations

from pathlib import Path

CACHE_DIR = Path.home() / ".wxdump" / "transcripts"
INITIAL_PROMPT = "以下是普通话简体中文句子。"  # 引导简体输出


class TranscribeUnavailable(RuntimeError):
    pass


def has_engine() -> bool:
    try:
        from faster_whisper import WhisperModel  # noqa: F401
        return True
    except ImportError:
        return False


_engine = None
_engine_key: tuple[str, str] | None = None


def _resolve_model(model_size: str) -> str:
    """模型标识解析：显式目录 > ~/.wxdump/asr-models 本地缓存 > HF hub id。"""
    local = Path(model_size).expanduser()
    if local.is_dir():
        return str(local)
    default_local = Path.home() / ".wxdump" / "asr-models" / f"faster-whisper-{model_size}"
    if default_local.is_dir():
        return str(default_local)
    return model_size


def _get_engine(model_size: str = "small"):
    global _engine, _engine_key
    key = (model_size, "cpu-int8")
    if _engine is None or _engine_key != key:
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise TranscribeUnavailable(
                "需要 faster-whisper: pip3 install --user --break-system-packages faster-whisper 'av<19'"
            ) from e
        _engine = WhisperModel(_resolve_model(model_size), device="cpu", compute_type="int8")
        _engine_key = key
    return _engine


def transcribe_file(wav_path: Path, model_size: str = "small") -> str:
    """转写单个音频文件（带磁盘缓存，键含模型名避免换模型串缓存）。"""
    cache = CACHE_DIR / f"{wav_path.stem}.{model_size}.txt"
    if cache.exists():
        return cache.read_text(encoding="utf-8")
    engine = _get_engine(model_size)
    segments, _info = engine.transcribe(
        str(wav_path), language="zh", vad_filter=True,
        initial_prompt=INITIAL_PROMPT, temperature=0,
    )
    text = "".join(s.text.strip() for s in segments).strip()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache.write_text(text, encoding="utf-8")
    return text


def transcribe_voices(voice_paths: dict[int, Path], model_size: str = "small",
                      progress=None) -> dict[int, str]:
    """批量转写 {server_id: wav路径} → {server_id: 文本}。"""
    results: dict[int, str] = {}
    total = len(voice_paths)
    for i, (svr, path) in enumerate(voice_paths.items(), 1):
        if path.suffix != ".wav":  # silk 降级模式无法直接转写
            continue
        try:
            results[svr] = transcribe_file(path, model_size)
        except Exception:
            results[svr] = ""
        if progress and (i % 10 == 0 or i == total):
            progress(i, total)
    return results
