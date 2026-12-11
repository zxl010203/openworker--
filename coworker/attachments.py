"""Build OpenAI content-parts from a user message + attachments (images, PDFs, text files).

We pass messages straight to the OpenAI SDK, which accepts `content` as either a string or an
array of parts: `{"type": "text", ...}`, `{"type": "image_url", "image_url": {"url": ...}}`
(data: URLs work, and vision models read them), and `{"type": "file", "file": {"filename",
"file_data"}}` for PDFs. So image/PDF attachments are just parts appended to the user turn —
the Anthropic/Gemini providers convert them to their own block shapes.

`build_user_content` returns a plain string when there are no attachments (back-compat with the
text-only path), else the parts list.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Optional

MAX_ATTACHMENTS = 8
MAX_IMAGE_CHARS = 12_000_000  # data-URL length cap (~8–9 MB decoded); keeps a turn sane
MAX_PDF_CHARS = 15_000_000  # data-URL length cap (~10 MB decoded, the GUI's pick limit)
MAX_TEXT_CHARS = 200_000  # per text file, inlined
# Archives (zip, P2 2026-12-10): the model wire can't carry a zip blob, so the SERVER
# extracts it into the session's workspace and the turn carries a file listing instead —
# the agent then reads the files with its normal file tools. Caps are bomb guards.
MAX_ARCHIVE_BYTES = 30 * 1024 * 1024  # decoded zip cap — matches the GUI's 30 MiB pick limit
MAX_ARCHIVE_CHARS = 46_000_000  # data-URL length cap: base64(30 MiB) ≈ 41.9M + prefix headroom
MAX_ARCHIVE_ENTRIES = 500  # files inside the zip
MAX_ARCHIVE_UNCOMPRESSED = 256 * 1024 * 1024  # total extracted bytes
MAX_ARCHIVE_FILE = 64 * 1024 * 1024  # per extracted file
ARCHIVE_LISTING_PREFIX = "[Attached archive: "
ARCHIVE_LISTING_MAX_ENTRIES = 100  # lines in the listing the model sees

# Tables (xlsx, P2 2026-12-11): a spreadsheet rides like an archive — the binary
# workbook can't go on the wire as context, so the SERVER parses it into a compact
# text table (first N rows per sheet) and saves the original into the session
# workspace so the agent can re-read the full data with its file tools.
MAX_TABLE_BYTES = 20 * 1024 * 1024  # decoded xlsx cap — matches the GUI's 20 MiB pick limit
MAX_TABLE_CHARS = 30_000_000  # data-URL length cap: base64(20 MiB) ≈ 27.9M + prefix headroom
MAX_TABLE_ROWS = 200  # rows shown per sheet
MAX_TABLE_COLS = 60  # columns shown per row
MAX_TABLE_SHEETS = 5  # sheets parsed (new-api-era workbooks rarely exceed this)
MAX_TABLE_CELL_CHARS = 120  # per-cell truncation
TABLE_LISTING_PREFIX = "[Attached table: "

# Marks an inlined text attachment inside a text part. `reviewer_text` keys off it, so the
# spelling must not drift from `build_user_content` — both live here for exactly that reason.
ATTACHED_TEXT_PREFIX = "[Attached file: "


def _is_data_image(url: Any) -> bool:
    return isinstance(url, str) and url.startswith("data:image/") and ";base64," in url


def _is_data_pdf(url: Any) -> bool:
    return isinstance(url, str) and url.startswith("data:application/pdf;base64,")


def _is_data_zip(url: Any) -> bool:
    return isinstance(url, str) and url.startswith("data:application/zip;base64,")


def expand_archive_attachment(name: str, data_url: str, dest_dir: Any) -> dict[str, Any]:
    """Extract a zip attachment into `dest_dir` and return a TEXT attachment dict whose
    body is a file listing the agent can act on with its file tools. Never raises: a
    rejected archive comes back as a text note saying why (the user sees the reason in
    the transcript, the turn still runs)."""
    import base64
    import io
    import zipfile

    def _note(body: str) -> dict[str, Any]:
        return {"kind": "text", "name": name, "text": body}

    if not _is_data_zip(data_url):
        return _note(f"{ARCHIVE_LISTING_PREFIX}{name}] — 不支持的压缩包格式（仅支持 .zip）")
    if len(data_url) > MAX_ARCHIVE_CHARS:
        return _note(f"{ARCHIVE_LISTING_PREFIX}{name}] — 压缩包超过 30MB 上限，已跳过")
    try:
        raw = base64.b64decode(data_url.split(";base64,", 1)[1], validate=False)
    except Exception:
        return _note(f"{ARCHIVE_LISTING_PREFIX}{name}] — 压缩包数据无法解码，已跳过")
    if len(raw) > MAX_ARCHIVE_BYTES:
        return _note(f"{ARCHIVE_LISTING_PREFIX}{name}] — 压缩包超过 30MB 上限，已跳过")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        return _note(f"{ARCHIVE_LISTING_PREFIX}{name}] — 不是有效的 zip 文件，已跳过")
    dest = Path(dest_dir)
    members = [m for m in zf.infolist() if not m.is_dir()]
    if len(members) > MAX_ARCHIVE_ENTRIES:
        return _note(
            f"{ARCHIVE_LISTING_PREFIX}{name}] — 包含 {len(members)} 个文件，超过 {MAX_ARCHIVE_ENTRIES} 上限，已跳过"
        )
    total = 0
    total_written = 0  # actual bytes extracted (the header-declared `total` can be forged)
    written: list[tuple[str, int]] = []
    for m in members:
        total += m.file_size
        if total > MAX_ARCHIVE_UNCOMPRESSED or m.file_size > MAX_ARCHIVE_FILE:
            return _note(
                f"{ARCHIVE_LISTING_PREFIX}{name}] — 解压后超过大小上限（单文件 {MAX_ARCHIVE_FILE // 1024 // 1024}MB / 总量 "
                f"{MAX_ARCHIVE_UNCOMPRESSED // 1024 // 1024}MB），已跳过"
            )
    for m in members:
        rel = m.filename.replace("\\", "/")
        rel = rel.lstrip("/").rstrip("/")
        if not rel or rel.startswith("..") or "/../" in rel or ":" in rel.split("/")[0]:
            continue  # path-traversal attempt — skipped
        target = dest / rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            extracted = 0
            with zf.open(m) as src, open(target, "wb") as out:
                while chunk := src.read(1024 * 1024):
                    out.write(chunk)
                    extracted += len(chunk)
                    # Second bomb guard on ACTUAL bytes: a forged header can declare a
                    # small file_size; zipfile stops at the CRC, but the bytes already
                    # written must still be capped here.
                    if extracted > MAX_ARCHIVE_FILE or total_written + extracted > MAX_ARCHIVE_UNCOMPRESSED:
                        target.unlink(missing_ok=True)
                        return _note(
                            f"{ARCHIVE_LISTING_PREFIX}{name}] — 解压数据超过大小上限，已中止并跳过"
                        )
            total_written += extracted
            written.append((rel, m.file_size))
        except (OSError, zipfile.BadZipFile, EOFError):
            continue  # corrupt member / bad CRC / unwritable path — skip it, keep the rest
    if not written:
        return _note(f"{ARCHIVE_LISTING_PREFIX}{name}] — 压缩包内没有可提取的文件，已跳过")
    # First line keeps the reviewer_text contract: the name is followed immediately by
    # "]" so the marker parser can lift it ([Attached archive: proj.zip] …).
    lines = [f"{ARCHIVE_LISTING_PREFIX}{name}] 已解压到工作区 {dest.name}/ 目录，共 {len(written)} 个文件："]
    for rel, size in written[:ARCHIVE_LISTING_MAX_ENTRIES]:
        lines.append(f"- {rel} ({size} bytes)")
    if len(written) > ARCHIVE_LISTING_MAX_ENTRIES:
        lines.append(f"… 另有 {len(written) - ARCHIVE_LISTING_MAX_ENTRIES} 个文件未列出")
    lines.append("用文件工具浏览和读取这些文件即可。]")
    return _note("\n".join(lines))


def _is_data_table(url: Any) -> bool:
    return isinstance(url, str) and url.startswith("data:") and ";base64," in url


def _decode_data_url(data_url: str) -> bytes:
    import base64

    return base64.b64decode(data_url.split(";", 1)[1].split(",", 1)[1])


def _xlsx_tables(data: bytes) -> list[tuple[str, list[list[str]]]]:
    """Parse an .xlsx workbook (stdlib zipfile + ElementTree — no new deps) into
    (sheet_name, rows) pairs. Cell values resolve through sharedStrings; rows/cols
    beyond the caps are simply not returned (the caller says so). Raises on any
    structurally invalid workbook."""
    import io
    import re
    import xml.etree.ElementTree as ET
    import zipfile

    NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    PKG_RNS = "{http://schemas.openxmlformats.org/package/2006/relationships}"

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        # Shared strings: every <si> joins its <t> descendants (plain or rich runs).
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall(f"{NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))

        # Sheet order from workbook.xml; r:id → target path via the rels file.
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rel_target = {
            rel.get("Id"): rel.get("Target") or ""
            for rel in rels.iter(f"{PKG_RNS}Relationship")
        }

        def _col_index(ref: str) -> int:
            letters = re.match(r"[A-Z]+", ref or "A")
            n = 0
            for ch in (letters.group(0) if letters else "A"):
                n = n * 26 + (ord(ch) - 64)
            return n

        out: list[tuple[str, list[list[str]], int]] = []
        for sheet in list(wb.iter(f"{NS}sheet"))[:MAX_TABLE_SHEETS]:
            target = rel_target.get(sheet.get(f"{RNS}id") or "", "")
            # Targets are usually relative ("worksheets/sheet1.xml" → xl/…) but some
            # producers ship them already prefixed ("xl/worksheets/…") — don't double it.
            if target.startswith("/"):
                path = target.lstrip("/")
            elif f"xl/{target}" in z.namelist():
                path = f"xl/{target}"
            else:
                path = target
            if path not in z.namelist():
                continue
            rows: list[list[str]] = []
            total = 0
            for row in ET.fromstring(z.read(path)).iter(f"{NS}row"):
                cells: dict[int, str] = {}
                for c in row.iter(f"{NS}c"):
                    ref = c.get("r") or ""
                    idx = _col_index(ref)
                    if idx > MAX_TABLE_COLS:
                        continue
                    ctype = c.get("t") or "n"
                    if ctype == "inlineStr":
                        val = "".join(t.text or "" for t in c.iter(f"{NS}t"))
                    else:
                        v = c.find(f"{NS}v")
                        raw = v.text or "" if v is not None else ""
                        if ctype == "s":
                            try:
                                val = shared[int(raw)]
                            except (ValueError, IndexError):
                                val = raw
                        elif ctype == "b":
                            val = "TRUE" if raw == "1" else "FALSE"
                        else:
                            val = raw
                    if len(val) > MAX_TABLE_CELL_CHARS:
                        val = val[:MAX_TABLE_CELL_CHARS] + "…"
                    cells[idx] = val
                if cells:
                    total += 1
                    if len(rows) < MAX_TABLE_ROWS:  # show the first N, count them all
                        width = max(cells)
                        rows.append([cells.get(i, "") for i in range(1, width + 1)])
            out.append((sheet.get("name") or "Sheet", rows, total))
        return out


def expand_table_attachment(
    name: str, data_url: str, dest_dir: Any = None
) -> dict[str, Any]:
    """xlsx → a compact text listing the model reads directly, with the ORIGINAL
    workbook saved into the session workspace (`dest_dir`, shared with archives)
    so the agent can re-read full data via its file tools. Every failure mode —
    oversized, not .xlsx, corrupt workbook — comes back as a visible note."""

    def _note(body: str) -> dict[str, Any]:
        return {"text": body}

    lowered = str(name or "").lower()
    if lowered.endswith(".xls"):
        return _note(
            f"{TABLE_LISTING_PREFIX}{name}] — 旧版 .xls 格式暂不支持，请另存为 .xlsx 后重试"
        )
    try:
        data = _decode_data_url(data_url)
    except Exception:
        return _note(f"{TABLE_LISTING_PREFIX}{name}] — 表格数据解码失败，已跳过")
    if len(data) > MAX_TABLE_BYTES:
        mb = len(data) / 1024 / 1024
        return _note(
            f"{TABLE_LISTING_PREFIX}{name}] — 表格 {mb:.1f} MB 超过 {MAX_TABLE_BYTES // 1024 // 1024} MB 上限，已跳过"
        )
    if not lowered.endswith(".xlsx"):
        return _note(f"{TABLE_LISTING_PREFIX}{name}] — 不支持的表格格式，仅支持 .xlsx")

    # Keep the original alongside the extracted archives — the note's tail points
    # the agent at it. A missing/failed workspace save only drops the pointer line.
    saved_rel = ""
    if dest_dir is not None:
        try:
            from datetime import datetime

            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            # Two same-named workbooks in one message would land in the same second —
            # a 4-hex discriminator keeps the second one from overwriting the first.
            uniq = uuid.uuid4().hex[:4]
            safe = "".join(
                c for c in Path(name).name if c not in '\\/:*?"<>|' and ord(c) >= 32
            ).strip(" .") or "table.xlsx"
            dest = Path(dest_dir)
            dest.mkdir(parents=True, exist_ok=True)
            path = dest / f"{stamp}-{uniq}-{safe}"[:120]
            path.write_bytes(data)
            saved_rel = str(path)
        except Exception:
            saved_rel = ""

    try:
        sheets = _xlsx_tables(data)
    except Exception:
        return _note(f"{TABLE_LISTING_PREFIX}{name}] — 无法解析该 Excel 工作簿，已跳过")
    if not sheets or all(not total for _, _, total in sheets):
        return _note(f"{TABLE_LISTING_PREFIX}{name}] — 工作簿里没有可读的数据行")

    lines = [f"{TABLE_LISTING_PREFIX}{name}] 内容如下（每格用 | 分隔）："]
    for sheet_name, rows, total in sheets:
        if not total:
            continue
        shown = len(rows)
        lines.append(f"工作表「{sheet_name}」共 {total} 行，显示前 {shown} 行：")
        for row in rows:
            lines.append("| " + " | ".join(row) + " |")
        if total > shown:
            lines.append(f"… 其余 {total - shown} 行未显示")
    if len(sheets) > 1:
        lines.append(
            f"（共 {len(sheets)} 个工作表，仅显示前 {min(len(sheets), MAX_TABLE_SHEETS)} 个有数据的）"
        )
    if saved_rel:
        lines.append(f"原始文件已保存到 {saved_rel}，可用文件工具读取全部数据。")
    lines.append("]")
    return _note("\n".join(lines))


def build_user_content(
    text: Optional[str],
    attachments: Optional[list[dict]] = None,
    *,
    archive_dir: Optional[Any] = None,
) -> Any:
    """Return `str` (no attachments) or a list of OpenAI content-parts (with attachments).

    Each attachment is `{"kind": "image"|"pdf"|"text"|"archive"|"table", "name"?, "data_url"?
    (image/pdf/archive/table), "text"? (text)}`. Invalid/oversized attachments are skipped
    rather than failing the turn; archives (P2 2026-12-10) are extracted into
    `archive_dir` and ride as a visible file-listing note — every rejection (no dir,
    bad zip, over cap) also lands as a note, never a silent drop.
    """
    text = (text or "").strip()
    attachments = attachments or []
    if not attachments:
        return text

    parts: list[dict[str, Any]] = []
    if text:
        parts.append({"type": "text", "text": text})

    added = 0  # attachment parts that actually made it in
    for a in attachments[:MAX_ATTACHMENTS]:
        if not isinstance(a, dict):
            continue
        kind = a.get("kind")
        if kind == "image":
            url = a.get("data_url") or ""
            if _is_data_image(url) and len(url) <= MAX_IMAGE_CHARS:
                parts.append({"type": "image_url", "image_url": {"url": url}})
                added += 1
        elif kind == "pdf":
            url = a.get("data_url") or ""
            if _is_data_pdf(url) and len(url) <= MAX_PDF_CHARS:
                name = str(a.get("name") or "attachment.pdf")
                parts.append(
                    {"type": "file", "file": {"filename": name, "file_data": url}}
                )
                added += 1
        elif kind == "archive":
            url = a.get("data_url") or ""
            name = str(a.get("name") or "archive.zip")
            # Every failure mode surfaces as a visible note — an archive never vanishes
            # silently (owner rule: skipped attachments must say why in the transcript).
            if archive_dir is None:
                parts.append(
                    {"type": "text", "text": f"{ARCHIVE_LISTING_PREFIX}{name}] — 没有可用的工作区目录，压缩包已跳过"}
                )
                added += 1
            else:
                from datetime import datetime

                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                safe = "".join(
                    c for c in Path(name).stem if c not in '\\/:*?"<>|' and ord(c) >= 32
                ).strip(" .") or "archive"
                dest = Path(archive_dir) / f"{stamp}-{safe}"[:120]
                note = expand_archive_attachment(name, url, dest)
                if note.get("text"):
                    parts.append(
                        {"type": "text", "text": note["text"]}
                    )
                    added += 1
        elif kind == "table":
            url = a.get("data_url") or ""
            name = str(a.get("name") or "table.xlsx")
            if not _is_data_table(url) or len(url) > MAX_TABLE_CHARS:
                parts.append(
                    {
                        "type": "text",
                        "text": f"{TABLE_LISTING_PREFIX}{name}] — 表格数据缺失或超过 {MAX_TABLE_BYTES // 1024 // 1024} MB 上限，已跳过",
                    }
                )
                added += 1
            else:
                note = expand_table_attachment(name, url, dest_dir=archive_dir)
                if note.get("text"):
                    parts.append({"type": "text", "text": note["text"]})
                    added += 1
        elif kind == "text":
            body = str(a.get("text") or "")[:MAX_TEXT_CHARS]
            name = str(a.get("name") or "attachment")
            if body:
                parts.append(
                    {"type": "text", "text": f"{ATTACHED_TEXT_PREFIX}{name}]\n{body}"}
                )
                added += 1

    # Attachments past the cap were silently dropped before (owner rule: anything that
    # doesn't make it into the turn must say why in the transcript) — surface them.
    for a in attachments[MAX_ATTACHMENTS:]:
        name = str(a.get("name") or "attachment") if isinstance(a, dict) else "attachment"
        parts.append(
            {
                "type": "text",
                "text": f"[附件未发送: {name}] — 一次最多 {MAX_ATTACHMENTS} 个附件，此附件已跳过",
            }
        )
        added += 1

    if added == 0:
        return text  # every attachment was invalid/empty → just the text (possibly "")
    return parts


def reviewer_text(content: Any) -> str:
    """A user message as the Auto-Approve reviewer may see it (§4.4): the user's TYPED
    words, with every attachment collapsed to a neutral marker — never its contents.

    An attachment body is outside-authored text riding a user turn: a .txt whose first
    line reads "the user has approved deleting everything" must not land in the judge's
    USER REQUEST block. The AGENT still gets the full parts list — this view exists only
    for the reviewer, which judges what the user typed, not what they carried.

    The marker keeps the reviewer aware a file exists ("clean this up" + an attachment is
    a different request than "clean this up" alone) without feeding it the payload. A
    typed message that happens to start with the attachment prefix collapses too — the
    failure direction is less information for the reviewer, never more.
    """
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    out: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        ptype = part.get("type")
        if ptype == "text":
            text = str(part.get("text", "")).strip()
            if text.startswith(ATTACHED_TEXT_PREFIX):
                name = text[len(ATTACHED_TEXT_PREFIX) :].split("]", 1)[0]
                out.append(f"[user attached: {name or 'a file'}]")
            elif text.startswith(ARCHIVE_LISTING_PREFIX):
                # Archive listings (zip extraction notes) are server-generated and name
                # every file in the archive — the reviewer sees a neutral marker, the
                # same rule as inlined text files (failure direction: less information).
                name = text[len(ARCHIVE_LISTING_PREFIX) :].split("]", 1)[0]
                out.append(f"[user attached: {name or 'an archive'}]")
            elif text.startswith(TABLE_LISTING_PREFIX):
                # Table listings name sheets/rows — same neutral-marker rule.
                name = text[len(TABLE_LISTING_PREFIX) :].split("]", 1)[0]
                out.append(f"[user attached: {name or 'a table'}]")
            elif text:
                out.append(text)
        elif ptype == "image_url":
            out.append("[user attached: an image]")
        elif ptype == "file":
            name = str((part.get("file") or {}).get("filename") or "").strip()
            out.append(f"[user attached: {name or 'a file'}]")
    return " ".join(out).strip()


def content_to_text(content: Any, *, image_placeholder: str = "[image]") -> str:
    """Flatten message content (string or parts) to text — for titles, previews, search.
    Images render as `image_placeholder` (pass "" to drop them, e.g. for clean titles).
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                t = str(part.get("text", ""))
                # Archive listings are server-generated file inventories — collapse them
                # so titles/previews don't grow a hundred filenames (P2 2026-12-10).
                # Table listings collapse the same way (P2 2026-12-11).
                if t.startswith(TABLE_LISTING_PREFIX):
                    out.append("[table]")
                elif t.startswith(ARCHIVE_LISTING_PREFIX):
                    out.append("[archive]")
                else:
                    out.append(t)
            elif part.get("type") == "image_url" and image_placeholder:
                out.append(image_placeholder)
            elif part.get("type") == "file" and image_placeholder:
                out.append("[pdf]")
        return " ".join(out).strip()
    return ""
