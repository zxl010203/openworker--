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


def build_user_content(
    text: Optional[str],
    attachments: Optional[list[dict]] = None,
    *,
    archive_dir: Optional[Any] = None,
) -> Any:
    """Return `str` (no attachments) or a list of OpenAI content-parts (with attachments).

    Each attachment is `{"kind": "image"|"pdf"|"text"|"archive", "name"?, "data_url"?
    (image/pdf/archive), "text"? (text)}`. Invalid/oversized attachments are skipped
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
                out.append(t if not t.startswith(ARCHIVE_LISTING_PREFIX) else "[archive]")
            elif part.get("type") == "image_url" and image_placeholder:
                out.append(image_placeholder)
            elif part.get("type") == "file" and image_placeholder:
                out.append("[pdf]")
        return " ".join(out).strip()
    return ""
