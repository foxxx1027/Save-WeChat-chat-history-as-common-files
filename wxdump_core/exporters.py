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

FORMATS = ("csv", "txt", "docx", "db", "md", "jsonl")


def safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name.strip())[:60] or "contact"


def export_chat(messages: list[ChatMessage], contact_name: str, out_dir: Path,
                formats: list[str], voice_map: dict[int, bytes] | None = None,
                self_wxid: str | None = None, peer_wxid: str | None = None) -> list[Path]:
    """把一个联系人的消息导出为指定格式，返回生成的文件列表。

    voice_map: {server_id: 语音 silk BLOB}（来自 voice.collect_voices）。
    提供时对语音消息导出音频文件（voice/ 子目录，有 pilk 出 .wav，否则 .silk），
    文本渲染为 [语音 ↓ voice/xxx.wav (12")]。
    self_wxid / peer_wxid: 提供时发送者显示美化（本人→"我"，单聊对方→联系人名，
    群聊成员 wxid 原样保留）。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    base = f"{safe_filename(contact_name)}-聊天记录"
    files: list[Path] = []

    if self_wxid:
        messages = [_pretty_sender(m, self_wxid, peer_wxid, contact_name) for m in messages]


    if voice_map:
        messages, voice_files = _materialize_voices(messages, out_dir, voice_map)
        files.extend(voice_files)

    for fmt in formats:
        fmt = fmt.lower().strip(".")
        if fmt == "csv":
            files.append(_export_csv(messages, out_dir / f"{base}.csv", contact_name))
        elif fmt == "txt":
            files.append(_export_txt(messages, out_dir / f"{base}.txt", contact_name))
        elif fmt == "docx" or fmt == "word":
            files.append(_export_docx(messages, out_dir / f"{base}.docx", contact_name))
        elif fmt == "db":
            files.append(_export_db(messages, out_dir / f"{base}.db", contact_name))
        elif fmt == "md":
            files.append(_export_md(messages, out_dir / f"{base}.md", contact_name))
        elif fmt in ("jsonl", "json"):
            files.append(_export_jsonl(messages, out_dir / f"{base}.jsonl", contact_name))
        else:
            raise ValueError(f"不支持的格式: {fmt}（可选 {', '.join(FORMATS)}）")
    return files


def _pretty_sender(m: ChatMessage, self_wxid: str, peer_wxid: str | None,
                   contact_name: str) -> ChatMessage:
    """发送者显示美化：本人→"我"，单聊对方→联系人名，群成员 wxid 原样保留。"""
    if m.sender == self_wxid:
        return dataclasses.replace(m, sender="我")
    if peer_wxid and m.sender == peer_wxid:
        return dataclasses.replace(m, sender=contact_name)
    return m


def _materialize_voices(messages: list[ChatMessage], out_dir: Path,
                        voice_map: dict[int, bytes]) -> tuple[list[ChatMessage], list[Path]]:
    """把语音 BLOB 落盘为音频文件，并返回文本替换后的消息副本列表。"""
    from .voice import export_voice_file, voice_length_ms

    out_files: list[Path] = []
    replaced: list[ChatMessage] = []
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
            dur_s = voice_length_ms(m.content or "") / 1000
            ref = f"[语音 ↓ voice/{path.name}]"
            text = f"{ref} ({dur_s:.0f}\")" if dur_s >= 1 else ref
            m2 = dataclasses.replace(m, text=text)
            replaced.append(m2)
        else:
            replaced.append(m)
    return replaced, out_files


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


def _export_db(messages: list[ChatMessage], path: Path, name: str) -> Path:
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE messages ("
                 "id INTEGER PRIMARY KEY, time TEXT, timestamp INTEGER, sender TEXT, "
                 "type TEXT, type_code INTEGER, content TEXT)")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('contact', ?)", (name,))
    conn.execute("INSERT INTO meta VALUES ('count', ?)", (str(len(messages)),))
    conn.executemany(
        "INSERT INTO messages (time, timestamp, sender, type, type_code, content) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [(m.time_str, m.timestamp, m.sender, m.type_name, m.msg_type, m.text) for m in messages],
    )
    conn.commit()
    conn.close()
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
