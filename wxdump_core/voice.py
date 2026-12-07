"""语音消息提取与转码：media_0.db VoiceInfo 表 → WAV 文件。

实测结论（微信 4.1.13.9，Linux）：
- 语音 BLOB 存于 message/media_0.db 的 VoiceInfo 表（chat_name_id/create_time/
  local_id/svr_id/voice_data/data_index）
- 关联键：消息表 server_id ↔ VoiceInfo.svr_id（607/607 = 100%）
- BLOB 格式：微信封装的 SILK v3 —— 首字节 b'\\x02' 需剥除、结尾需补 b'\\xFF\\xFF'
- 消息 XML 的 voicelength 属性即时长（毫秒）

转码依赖（可选）：pip3 install --user --break-system-packages pilk
无 pilk 时导出规范化后的 .silk 文件（多数播放器可经 ffmpeg 播放/转换）。
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

SILK_MAGIC = b"#!SILK_V3"
WX_SILK_PREFIX = b"\x02"


class VoiceUnavailable(RuntimeError):
    """pilk 未安装或转码失败。"""


def collect_voices(media_db: Path, server_ids: set[int]) -> dict[int, bytes]:
    """从（明文）media_0.db 按 svr_id 批量提取语音 BLOB。

    同一 svr_id 多行时按 data_index 数值序拼接（长语音分段存储）。
    """
    if not media_db.exists():
        return {}
    conn = sqlite3.connect(f"file:{media_db}?mode=ro", uri=True)
    try:
        parts: dict[int, list[tuple[int, bytes]]] = {}
        # 分批 IN 查询（SQLite 默认变量上限 999）
        ids = list(server_ids)
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            marks = ",".join("?" * len(chunk))
            for svr, idx, data in conn.execute(
                f"SELECT svr_id, data_index, voice_data FROM VoiceInfo WHERE svr_id IN ({marks})",
                chunk,
            ):
                parts.setdefault(svr, []).append(
                    (int(idx) if str(idx).isdigit() else 0, data or b""))
        return {svr: b"".join(d for _i, d in sorted(v, key=lambda t: t[0]))
                for svr, v in parts.items()}
    finally:
        conn.close()


def normalize_silk(blob: bytes) -> bytes:
    """微信封装 → 标准 SILK v3：剥首字节 \\x02，补结尾 \\xFF\\xFF。"""
    if blob[:1] == WX_SILK_PREFIX and blob[1:1 + len(SILK_MAGIC)] == SILK_MAGIC:
        blob = blob[1:]
    if not blob.endswith(b"\xff\xff"):
        blob += b"\xff\xff"
    return blob


def voice_length_ms(message_content: str) -> int:
    """从 type=34 消息 XML 提取 voicelength（毫秒）。"""
    m = re.search(r'voicelength="(\d+)"', message_content or "")
    return int(m.group(1)) if m else 0


def has_pilk() -> bool:
    try:
        import pilk  # noqa: F401
        return True
    except ImportError:
        return False


def silk_to_wav(silk_blob: bytes, wav_path: Path, rate: int = 24000) -> Path:
    """规范化微信 silk BLOB 并转 WAV。需要 pilk；失败抛 VoiceUnavailable。"""
    try:
        import pilk
    except ImportError as e:
        raise VoiceUnavailable(
            "需要 pilk 才能转 WAV: pip3 install --user --break-system-packages pilk"
        ) from e
    silk_path = wav_path.with_suffix(".silk.tmp")
    try:
        silk_path.write_bytes(normalize_silk(silk_blob))
        pilk.silk_to_wav(str(silk_path), str(wav_path), rate)
    except Exception as e:
        raise VoiceUnavailable(f"silk 转 wav 失败: {e}") from e
    finally:
        silk_path.unlink(missing_ok=True)
    return wav_path


def export_voice_file(silk_blob: bytes, out_path: Path) -> tuple[Path, str]:
    """导出一条语音：有 pilk 出 .wav，否则出规范化 .silk。返回 (路径, 扩展名)。"""
    if has_pilk():
        try:
            return silk_to_wav(silk_blob, out_path.with_suffix(".wav")), "wav"
        except VoiceUnavailable:
            pass
    silk_path = out_path.with_suffix(".silk")
    silk_path.write_bytes(normalize_silk(silk_blob))
    return silk_path, "silk"
