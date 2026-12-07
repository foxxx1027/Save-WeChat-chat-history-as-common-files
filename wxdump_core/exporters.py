"""多格式导出：CSV / TXT / DOCX / SQLite .db / Markdown / JSONL（零第三方依赖）。

DOCX 通过 zipfile + 手写最小 OOXML 结构生成，无需 python-docx。
语音导出为可选增强：传入 voice_map 时，type=34 消息导出音频文件并在文本中引用。
"""
from __future__ import annotations

import csv
import dataclasses
import json
import re
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

from .chat_store import ChatMessage

FORMATS = ("csv", "txt", "docx", "db", "md", "jsonl", "html")


def safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name.strip())[:60] or "contact"


def export_chat(messages: list[ChatMessage], contact_name: str, out_dir: Path,
                formats: list[str], voice_map: dict[int, bytes] | None = None,
                self_wxid: str | None = None, peer_wxid: str | None = None,
                transcripts: dict[int, str] | None = None,
                transcribe: bool = False, asr_model: str = "small",
                progress=None) -> list[Path]:
    """把一个联系人的消息导出为指定格式，返回生成的文件列表。

    voice_map: {server_id: 语音 silk BLOB}（来自 voice.collect_voices）。
    提供时对语音消息导出音频文件（voice/ 子目录，有 pilk 出 .wav，否则 .silk），
    文本渲染为 [语音 ↓ voice/xxx.wav (12")]。
    self_wxid / peer_wxid: 提供时发送者显示美化（本人→"我"，单聊对方→联系人名，
    群聊成员 wxid 原样保留）。
    transcripts: {server_id: 转写文本}（来自 transcribe.transcribe_voices），
    语音条目下附「↳ 转文字: …」。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    base = f"{safe_filename(contact_name)}-聊天记录"
    files: list[Path] = []

    if self_wxid:
        messages = [_pretty_sender(m, self_wxid, peer_wxid, contact_name) for m in messages]


    voice_paths: dict[int, Path] = {}
    if voice_map:
        messages, voice_files, voice_paths = _materialize_voices(
            messages, out_dir, voice_map, transcripts=transcripts)
        files.extend(voice_files)
        if transcribe and voice_paths:
            from .transcribe import has_engine, transcribe_voices
            if not has_engine():
                from .transcribe import TranscribeUnavailable
                raise TranscribeUnavailable(
                    "语音转文字需要 faster-whisper: "
                    "pip3 install --user --break-system-packages faster-whisper 'av<19'")
            fresh = transcribe_voices(voice_paths, asr_model, progress=progress)
            transcripts = {**(transcripts or {}), **fresh}
            messages = [_append_asr(m, transcripts) for m in messages]

    for fmt in formats:
        fmt = fmt.lower().strip(".")
        if fmt == "csv":
            files.append(_export_csv(messages, out_dir / f"{base}.csv", contact_name))
        elif fmt == "txt":
            files.append(_export_txt(messages, out_dir / f"{base}.txt", contact_name))
        elif fmt == "docx" or fmt == "word":
            files.append(_export_docx(messages, out_dir / f"{base}.docx", contact_name))
        elif fmt == "db":
            files.append(_export_db(messages, out_dir / f"{base}.db", contact_name,
                                    voice_paths=voice_paths, transcripts=transcripts))
        elif fmt == "md":
            files.append(_export_md(messages, out_dir / f"{base}.md", contact_name))
        elif fmt in ("jsonl", "json"):
            files.append(_export_jsonl(messages, out_dir / f"{base}.jsonl", contact_name))
        elif fmt == "html":
            files.append(_export_html(messages, out_dir / f"{base}.html", contact_name,
                                      voice_paths=voice_paths, transcripts=transcripts))
        else:
            raise ValueError(f"不支持的格式: {fmt}（可选 {', '.join(FORMATS)}）")
    return files


def _append_asr(m: ChatMessage, transcripts: dict[int, str]) -> ChatMessage:
    """转写完成后在语音消息文本下追加转写行。"""
    asr = transcripts.get(m.server_id, "")
    if asr and m.msg_type == 34 and "↳ 转文字" not in m.text:
        return dataclasses.replace(m, text=f"{m.text}\n    ↳ 转文字: {asr}")
    return m


def _pretty_sender(m: ChatMessage, self_wxid: str, peer_wxid: str | None,
                   contact_name: str) -> ChatMessage:
    """发送者显示美化：本人→"我"，单聊对方→联系人名，群成员 wxid 原样保留。"""
    if m.sender == self_wxid:
        return dataclasses.replace(m, sender="我")
    if peer_wxid and m.sender == peer_wxid:
        return dataclasses.replace(m, sender=contact_name)
    return m


def _materialize_voices(messages: list[ChatMessage], out_dir: Path, voice_map: dict[int, bytes],
                        transcripts: dict[int, str] | None = None
                        ) -> tuple[list[ChatMessage], list[Path], dict[int, Path]]:
    """把语音 BLOB 落盘为音频文件，返回 (文本替换后的消息, 音频文件, {server_id: 音频路径})。"""
    from .voice import export_voice_file, voice_length_ms

    out_files: list[Path] = []
    replaced: list[ChatMessage] = []
    voice_paths: dict[int, Path] = {}
    voice_dir = out_dir / "voice"
    voice_dir.mkdir(parents=True, exist_ok=True)
    for m in messages:
        if m.msg_type == 34 and m.server_id and m.server_id in voice_map:
            stem = f"{datetime.fromtimestamp(m.timestamp).strftime('%Y%m%d_%H%M%S')}_{m.server_id}"
            try:
                path, _ext = export_voice_file(voice_map[m.server_id], voice_dir / stem)
            except Exception:
                replaced.append(m)
                continue
            out_files.append(path)
            voice_paths[m.server_id] = path
            dur_s = voice_length_ms(m.content or "") / 1000
            ref = f"[语音 ↓ voice/{path.name}]"
            text = f"{ref} ({dur_s:.0f}\")" if dur_s >= 1 else ref
            asr = (transcripts or {}).get(m.server_id, "")
            if asr:
                text += f"\n    ↳ 转文字: {asr}"
            m2 = dataclasses.replace(m, text=text)
            replaced.append(m2)
        else:
            replaced.append(m)
    return replaced, out_files, voice_paths


def pack_zip(files: list[Path], zip_path: Path) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, f.name)
    return zip_path


# ---------- 各格式实现 ----------

def _export_csv(messages: list[ChatMessage], path: Path, name: str) -> Path:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["时间", "发送者", "类型", "内容"])
        for m in messages:
            writer.writerow([m.time_str, m.sender, m.type_name, m.text])
    return path


def _export_txt(messages: list[ChatMessage], path: Path, name: str) -> Path:
    lines = [f"与 {name} 的聊天记录（共 {len(messages)} 条）", "=" * 40, ""]
    lines += [f"[{m.time_str}] {m.sender}: {m.text}" for m in messages]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _export_md(messages: list[ChatMessage], path: Path, name: str) -> Path:
    if messages:
        t0, t1 = messages[0].time_str, messages[-1].time_str
        header = f"# 与 {name} 的聊天记录\n\n共 {len(messages)} 条消息 | 时间范围 {t0} ~ {t1}\n\n---\n\n"
    else:
        header = f"# 与 {name} 的聊天记录\n\n（无消息）\n\n"
    body = "".join(f"[{m.time_str}] {m.sender}: {m.text}\n" for m in messages)
    path.write_text(header + body, encoding="utf-8")
    return path


def _export_jsonl(messages: list[ChatMessage], path: Path, name: str) -> Path:
    with open(path, "w", encoding="utf-8") as f:
        for m in messages:
            f.write(json.dumps(m.to_dict(), ensure_ascii=False) + "\n")
    return path


def _export_db(messages: list[ChatMessage], path: Path, name: str,
               voice_paths: dict[int, Path] | None = None,
               transcripts: dict[int, str] | None = None) -> Path:
    """语音以 BLOB 存入 voice 列（wav 字节，无 pilk 时为规范化 silk 字节）。"""
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE messages ("
                 "id INTEGER PRIMARY KEY, time TEXT, timestamp INTEGER, sender TEXT, "
                 "type TEXT, type_code INTEGER, content TEXT, voice BLOB, transcript TEXT)")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('contact', ?)", (name,))
    conn.execute("INSERT INTO meta VALUES ('count', ?)", (str(len(messages)),))
    conn.execute("INSERT INTO meta VALUES ('voice_format', ?)",
                 (("wav" if voice_paths and any(p.suffix == ".wav" for p in voice_paths.values())
                   else "silk-norm"),))
    for m in messages:
        blob = None
        if voice_paths and m.server_id in voice_paths:
            blob = voice_paths[m.server_id].read_bytes()
        asr = (transcripts or {}).get(m.server_id)
        conn.execute(
            "INSERT INTO messages (time, timestamp, sender, type, type_code, content, voice, transcript) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (m.time_str, m.timestamp, m.sender, m.type_name, m.msg_type, m.text, blob, asr),
        )
    conn.commit()
    conn.close()
    return path


_HTML_HEAD = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>
 body{{font:14px/1.7 -apple-system,"Noto Sans CJK SC","Microsoft YaHei",sans-serif;background:#f5f6f8;margin:0;padding:24px}}
 .wrap{{max-width:860px;margin:0 auto}}
 h1{{font-size:20px}} .sub{{color:#888;margin-bottom:18px}}
 .m{{background:#fff;border-radius:8px;padding:8px 14px;margin:6px 0;box-shadow:0 1px 2px rgba(0,0,0,.05)}}
 .m.me{{background:#e7f2ff}}
 .t{{color:#999;font-size:12px;margin-right:8px}} .s{{font-weight:600}}
 audio{{height:32px;vertical-align:middle;max-width:260px}}
 .asr{{color:#555;font-size:13px;background:#f0f3f7;border-radius:6px;padding:4px 10px;margin-top:4px}}
</style></head><body><div class="wrap">
<h1>{title}</h1>
<p class="sub">{sub}</p>
"""


def _html_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _export_html(messages: list[ChatMessage], path: Path, name: str,
                 voice_paths: dict[int, Path] | None = None,
                 transcripts: dict[int, str] | None = None) -> Path:
    """自包含单文件 HTML：语音内嵌 base64 <audio>（wav 可播；silk 显示为附件链接）。"""
    import base64

    if messages:
        sub = f"共 {len(messages)} 条消息 | {messages[0].time_str} ~ {messages[-1].time_str}"
    else:
        sub = "（无消息）"
    parts = [_HTML_HEAD.format(title=_html_escape(f"与 {name} 的聊天记录"), sub=sub)]
    for m in messages:
        voice_html = ""
        asr_html = ""
        vpath = voice_paths.get(m.server_id) if voice_paths else None
        if vpath is not None and m.msg_type == 34:
            dur_m = re.search(r'\((\d+)"\)$', m.text.split("\n")[0])
            label = "[语音]" + (f" ({dur_m.group(1)}\")" if dur_m else "")
            if vpath.suffix == ".wav":
                b64 = base64.b64encode(vpath.read_bytes()).decode()
                voice_html = (f'<br><audio controls preload="none" '
                              f'src="data:audio/wav;base64,{b64}"></audio>')
            else:  # 无 pilk 降级：浏览器不能直接播 silk，给保存提示
                voice_html = f'<br><span class="t">[语音文件 {_html_escape(vpath.name)}，需转换后播放]</span>'
            asr = (transcripts or {}).get(m.server_id, "")
            if asr:
                asr_html = f'<div class="asr">↳ 转文字: {_html_escape(asr)}</div>'
            text = label
        else:
            text = _html_escape(m.text)
        parts.append(
            f'<div class="m{" me" if m.sender == "我" else ""}">'
            f'<span class="t">[{_html_escape(m.time_str)}]</span>'
            f'<span class="s">{_html_escape(m.sender)}:</span> {text}{voice_html}{asr_html}</div>\n')
    parts.append("</div></body></html>\n")
    path.write_text("".join(parts), encoding="utf-8")
    return path


# ---------- 零依赖 DOCX ----------

_DOC_CT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml"
 ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""


def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _para(text: str, bold: bool = False, size: int = 21) -> str:
    rpr = f'<w:rPr><w:b/><w:sz w:val="{size}"/></w:rPr>' if bold else f'<w:rPr><w:sz w:val="{size}"/></w:rPr>'
    return (f'<w:p><w:pPr><w:spacing w:after="60"/></w:pPr>'
            f'<w:r>{rpr}<w:t xml:space="preserve">{_xml_escape(text)}</w:t></w:r></w:p>')


def _export_docx(messages: list[ChatMessage], path: Path, name: str) -> Path:
    body = [_para(f"与 {name} 的聊天记录", bold=True, size=36),
            _para(f"共 {len(messages)} 条消息", size=20)]
    if messages:
        body.append(_para(f"{messages[0].time_str} ~ {messages[-1].time_str}", size=20))
    for m in messages:
        body.append(_para(f"[{m.time_str}] {m.sender}: {m.text}"))
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:body>{"".join(body)}<w:sectPr/></w:body></w:document>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _DOC_CT)
        zf.writestr("_rels/.rels", _DOC_RELS)
        zf.writestr("word/document.xml", document)
    return path
