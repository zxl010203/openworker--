"""P2 (2026-12-11): xlsx table attachments — stdlib parsing, the note the model
sees (sheets/rows/caps), raw-file preservation in the workspace, every rejection
as a visible note, and the reviewer/title neutral-marker contract."""

import base64
import io
import zipfile
from xml.sax.saxutils import escape

from coworker.attachments import (
    MAX_TABLE_BYTES,
    TABLE_LISTING_PREFIX,
    build_user_content,
    content_to_text,
    expand_table_attachment,
    reviewer_text,
)


def make_xlsx(
    shared=("Alice", "Bob", "总计"),
    sheet1_rows=((1, 2), (3, 4), (5, 6)),
    sheets=("数据", "Extra"),
    extra_rows=((1,), (2,),),
) -> bytes:
    """Build a minimal-but-real .xlsx: sharedStrings + workbook + rels + sheets."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        sst = "".join(f"<si><t>{escape(s)}</t></si>" for s in shared)
        z.writestr(
            "xl/sharedStrings.xml",
            f'<?xml version="1.0"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(shared)}" uniqueCount="{len(shared)}">{sst}</sst>',
        )
        sheet_tags = "".join(
            f'<sheet name="{escape(n)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>'
            for i, n in enumerate(sheets)
        )
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{sheet_tags}</sheets></workbook>",
        )
        rels = "".join(
            f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i + 1}.xml"/>'
            for i in range(len(sheets))
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{rels}</Relationships>",
        )

        def sheet_xml(rows):
            body = ""
            for r, row in enumerate(rows, start=1):
                cells = ""
                for c, v in enumerate(row, start=1):
                    ref = f"{chr(64 + c)}{r}"
                    if isinstance(v, int):  # numeric index → shared string
                        cells += f'<c r="{ref}" t="s"><v>{v}</v></c>'
                    else:
                        cells += f'<c r="{ref}"><v>{v}</v></c>'
                body += f"<row r=\"{r}\">{cells}</row>"
            return (
                '<?xml version="1.0"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{body}</sheetData></worksheet>"
            )

        z.writestr("xl/worksheets/sheet1.xml", sheet_xml(sheet1_rows))
        for i, rows in enumerate(extra_rows if False else [extra_rows]):
            z.writestr(f"xl/worksheets/sheet{i + 2}.xml", sheet_xml(rows))
    return buf.getvalue()


def _url(data: bytes) -> str:
    return "data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64," + base64.b64encode(data).decode()


def _content_parts(text, attachments, archive_dir=None):
    out = build_user_content(text, attachments, archive_dir=archive_dir)
    return out if isinstance(out, list) else []


def _text_parts(content):
    return [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]


# -- happy path ------------------------------------------------------------------

def test_table_note_carries_sheet_rows_and_header(tmp_path):
    # Row 1 = shared-string refs (header), rows 2-3 numeric — the classic shape.
    data = make_xlsx(sheet1_rows=((0, 2), (100.5, 200.5), (300.25, 400.25)))
    note = expand_table_attachment("销量.xlsx", _url(data))["text"]
    assert note.startswith(TABLE_LISTING_PREFIX + "销量.xlsx]")
    assert "Alice" in note and "总计" in note  # shared strings resolved
    assert "工作表「数据」共 3 行" in note
    assert "| 100.5 | 200.5 |" in note


def test_table_row_cap_is_visible(tmp_path):
    data = make_xlsx(sheet1_rows=((float(i),) for i in range(1, 301)))
    note = expand_table_attachment("big.xlsx", _url(data))["text"]
    assert "共 300 行" in note
    assert "其余 100 行未显示" in note


def test_multi_sheet_note_lists_both(tmp_path):
    note = expand_table_attachment("two.xlsx", _url(make_xlsx()))["text"]
    assert "工作表「数据」" in note and "工作表「Extra」" in note


def test_build_user_content_saves_original_into_workspace(tmp_path):
    content = _content_parts(
        "分析一下", [{"kind": "table", "name": "sales.xlsx", "data_url": _url(make_xlsx())}],
        archive_dir=tmp_path,
    )
    texts = _text_parts(content)
    assert any(TABLE_LISTING_PREFIX + "sales.xlsx]" in t for t in texts)
    saved = list(tmp_path.rglob("*.xlsx"))
    assert len(saved) == 1 and saved[0].stat().st_size > 0
    note = next(t for t in texts if TABLE_LISTING_PREFIX in t)
    # The workspace pointer names the SAVED path so the agent can open it verbatim.
    assert saved[0].name in note


def test_same_second_same_name_no_overwrite(tmp_path):
    """Two same-named workbooks in one message land in the same clock second —
    the discriminator must keep the second from clobbering the first (P2 sweep)."""
    for _ in range(2):
        expand_table_attachment("same.xlsx", _url(make_xlsx()), dest_dir=tmp_path)
    saved = list(tmp_path.rglob("*.xlsx"))
    assert len(saved) == 2
    assert len({p.name for p in saved}) == 2


# -- rejections are visible notes ---------------------------------------------------

def test_xls_rejected_with_actionable_note():
    note = expand_table_attachment("old.xls", _url(b"whatever"))["text"]
    assert "另存为 .xlsx" in note


def test_oversized_table_rejected(tmp_path):
    big = b"0" * (MAX_TABLE_BYTES + 1)
    note = expand_table_attachment("huge.xlsx", _url(big))["text"]
    assert "超过" in note and "已跳过" in note


def test_corrupt_workbook_rejected_visibly():
    blob = make_xlsx()
    broken = blob[:-80]  # corrupt the zip tail
    note = expand_table_attachment("bad.xlsx", _url(broken))["text"]
    assert "无法解析" in note or "解码失败" in note


def test_empty_workbook_rejected():
    note = expand_table_attachment("empty.xlsx", _url(make_xlsx(sheet1_rows=(), sheets=("S1",), extra_rows=())))["text"]
    assert "没有可读的数据行" in note


def test_missing_data_url_rejected():
    content = _content_parts("hi", [{"kind": "table", "name": "x.xlsx", "data_url": "not-a-url"}])
    assert any("已跳过" in t for t in _text_parts(content))


# -- reviewer / title contracts ------------------------------------------------------

def test_reviewer_sees_neutral_marker_only():
    content = _content_parts(
        "帮我分析",
        [{"kind": "table", "name": "sales.xlsx", "data_url": _url(make_xlsx())}],
        archive_dir=None,
    )
    seen = reviewer_text(content)
    assert "帮我分析" in seen
    assert "[user attached: sales.xlsx]" in seen
    assert "Alice" not in seen  # payload never reaches the judge


def test_title_view_collapses_to_table_marker():
    content = _content_parts(
        "帮我分析",
        [{"kind": "table", "name": "sales.xlsx", "data_url": _url(make_xlsx())}],
    )
    assert content_to_text(content) == "帮我分析 [table]"
