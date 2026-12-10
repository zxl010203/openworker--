"""P2 2026-12-10: zip attachments — the server extracts them into the session workspace
(.uploads/) and the turn carries a file listing the agent reads with its file tools.
Covers extraction, path-traversal defense, bomb guards, corrupt members, and the
build_user_content / reviewer_text / content_to_text wiring."""

import base64
import io
import zipfile

from coworker.attachments import (
    build_user_content,
    content_to_text,
    expand_archive_attachment,
    reviewer_text,
)


def _zip_data_url(files: dict[str, bytes]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return "data:application/zip;base64," + base64.b64encode(buf.getvalue()).decode()


def _expand(tmp_path, files: dict[str, bytes], name="proj.zip"):
    dest = tmp_path / ".uploads"
    dest.mkdir(parents=True, exist_ok=True)
    return dest, expand_archive_attachment(name, _zip_data_url(files), dest)


def test_zip_extracts_with_a_listing(tmp_path):
    dest, note = _expand(tmp_path, {"a.py": b"print(1)", "sub/b.md": b"# hi"})
    assert note["kind"] == "text" and note["name"] == "proj.zip"
    assert "已解压" in note["text"] and "2 个文件" in note["text"]
    assert "- a.py (8 bytes)" in note["text"] and "- sub/b.md (4 bytes)" in note["text"]
    assert (dest / "a.py").read_bytes() == b"print(1)"
    assert (dest / "sub" / "b.md").read_bytes() == b"# hi"


def test_path_traversal_entries_are_skipped(tmp_path):
    dest, note = _expand(tmp_path, {"ok.txt": b"fine", "../escape.txt": b"evil"})
    assert (dest / "ok.txt").exists()
    assert not (dest.parent / "escape.txt").exists()
    assert "1 个文件" in note["text"]


def test_bomb_guards_reject(tmp_path):
    # entry-count bomb
    many = {f"f{i}.txt": b"x" for i in range(501)}
    _, note = _expand(tmp_path, many)
    assert "上限" in note["text"] and "已跳过" in note["text"]
    # oversized single file (declare 65MB in the header — no payload needed to trip it)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("big.bin", b"")
        zf.getinfo("big.bin").file_size = 65 * 1024 * 1024
    dest = tmp_path / ".uploads"
    dest.mkdir(parents=True, exist_ok=True)
    url = "data:application/zip;base64," + base64.b64encode(buf.getvalue()).decode()
    note = expand_archive_attachment("big.zip", url, dest)
    assert "大小上限" in note["text"]
    # a decoded blob over 30 MiB is refused before even opening the zip
    url = "data:application/zip;base64," + base64.b64encode(b"Z" * (32 * 1024 * 1024)).decode()
    note = expand_archive_attachment("big.zip", url, dest)
    assert "30MB" in note["text"]


def test_corrupt_member_skipped_not_fatal(tmp_path):
    """A member whose payload doesn't match its CRC (BadZipFile on read) is skipped —
    the other files still extract and the turn never crashes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("good.txt", b"fine")
        zf.writestr("bad.txt", b"payload-here")
        # forge the CRC of bad.txt so reading it raises BadZipFile("Bad CRC-32")
        info = zf.getinfo("bad.txt")
        info.CRC = info.CRC ^ 0xFFFFFFFF
    dest = tmp_path / ".uploads"
    dest.mkdir(parents=True, exist_ok=True)
    url = "data:application/zip;base64," + base64.b64encode(buf.getvalue()).decode()
    note = expand_archive_attachment("proj.zip", url, dest)
    assert (dest / "good.txt").read_bytes() == b"fine"
    assert "1 个文件" in note["text"]


def test_invalid_archives_become_notes(tmp_path):
    dest = tmp_path / ".uploads"
    dest.mkdir(parents=True, exist_ok=True)
    # not a zip at all
    url = "data:application/zip;base64," + base64.b64encode(b"not a zip").decode()
    assert "不是有效的 zip" in expand_archive_attachment("x.zip", url, dest)["text"]
    # wrong data-URL family (e.g. a mislabeled image)
    assert "不支持的压缩包格式" in expand_archive_attachment("x.zip", "data:image/png;base64,AAAA", dest)["text"]
    # empty zip → nothing extractable
    _, note = _expand(tmp_path, {})
    assert "没有可提取的文件" in note["text"]


def test_build_user_content_archive_wiring(tmp_path):
    att = {"kind": "archive", "name": "proj.zip", "data_url": _zip_data_url({"a.py": b"print(1)"})}
    # with a destination: the archive becomes a listing text part
    parts = build_user_content("看一下", [att], archive_dir=tmp_path / ".uploads")
    assert isinstance(parts, list)
    texts = [p["text"] for p in parts if p.get("type") == "text"]
    assert any("已解压" in t for t in texts) and any("看一下" in t for t in texts)
    # files land in a stamped subfolder of the archive dir
    extracted = list((tmp_path / ".uploads").rglob("a.py"))
    assert extracted and extracted[0].read_bytes() == b"print(1)"
    # without a destination: a visible skip note, never a silent drop
    parts = build_user_content("看一下", [att])
    assert isinstance(parts, list)
    assert any("没有可用的工作区目录" in p["text"] for p in parts if p.get("type") == "text")


def test_mislabeled_archive_data_url_still_notes(tmp_path):
    """A zip attachment whose data URL carries a non-zip prefix (older GUI, or a browser
    that stamped its own mime) must surface a note, not vanish."""
    att = {
        "kind": "archive",
        "name": "proj.zip",
        "data_url": "data:;base64," + base64.b64encode(b"PK\x03\x04").decode(),
    }
    parts = build_user_content("hi", [att], archive_dir=tmp_path / ".uploads")
    assert any("不支持的压缩包格式" in p["text"] for p in parts if p.get("type") == "text")


def test_reviewer_and_text_views_collapse_archives(tmp_path):
    att = {"kind": "archive", "name": "proj.zip", "data_url": _zip_data_url({"a.py": b"print(1)"})}
    parts = build_user_content("clean this up", [att], archive_dir=tmp_path / ".uploads")
    # the reviewer sees a neutral marker — never the file inventory
    assert "[user attached: proj.zip]" in reviewer_text(parts)
    assert "a.py" not in reviewer_text(parts)
    # titles/previews collapse the listing too
    assert "a.py" not in content_to_text(parts)


def test_attachments_past_cap_say_why():
    # 9 text attachments — the 9th rides as a visible "skipped" note, never a silent drop.
    atts = [{"kind": "text", "name": f"f{i}.txt", "text": "hi"} for i in range(9)]
    content = build_user_content("do things", atts)
    assert isinstance(content, list)
    joined = "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    assert "f8.txt" in joined and "附件未发送" in joined and "已跳过" in joined
    # the first 8 still ride inline
    assert "[Attached file: f7.txt]" in joined


def test_overflow_note_reaches_reviewer_as_fact():
    atts = [{"kind": "text", "name": "a.txt", "text": "x"} for _ in range(9)]
    content = build_user_content("", atts)
    rt = reviewer_text(content)
    assert "附件未发送" in rt  # the reviewer sees the skip note (server-generated fact)
