import pytest

from documents_helpers import mkdocx, mkpdf
from lgagent.knowledge import IndexingFailed, InvalidDocument, check, parse

MAX = 1024


def test_check_gives_back_the_name_without_directories():
    assert check("dir\\sub/Notes.MD", b"# hi", MAX) == "Notes.MD"


@pytest.mark.parametrize(
    "name, data, why",
    [
        ("", b"x", "name of 1 to 255"),
        ("a.exe", b"x", "not a supported type"),
        ("noextension", b"x", "not a supported type"),
        ("a.txt", b"", "is empty"),
        ("a.txt", b"x" * (MAX + 1), "larger than"),
        ("a.txt", b"\xff\xfe\x00", "not UTF-8 text"),
        ("a.md", b"\xff\xfe\x00", "not UTF-8 text"),
        ("a.pdf", b"not a pdf", "not a valid pdf"),
        ("a.docx", b"not a zip", "not a valid docx"),
    ],
)
def test_check_refuses_what_the_engine_cannot_read(name, data, why):
    with pytest.raises(InvalidDocument, match=why):
        check(name, data, MAX)


def test_check_accepts_the_four_types():
    for name, data in [("a.txt", b"hi"), ("a.md", "你好".encode()), ("a.pdf", mkpdf("hi")), ("a.docx", mkdocx("hi"))]:
        assert check(name, data, 100_000) == name


def test_parse_reads_text_markdown_pdf_and_docx(tmp_path):
    files = {
        "a.txt": "plain 文字".encode(),
        "b.md": b"# heading\n\nbody",
        "c.pdf": mkpdf("hello pdf world"),
        "d.docx": mkdocx("你好 docx world"),
    }
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    assert parse(tmp_path / "a.txt") == "plain 文字"
    assert "heading" in parse(tmp_path / "b.md")
    assert "hello pdf world" in parse(tmp_path / "c.pdf")
    assert "你好 docx world" in parse(tmp_path / "d.docx")


def test_parse_of_a_document_without_text_fails_with_a_reason(tmp_path):
    (tmp_path / "blank.txt").write_text("  \n ", encoding="utf-8")
    with pytest.raises(IndexingFailed, match="no text could be extracted"):
        parse(tmp_path / "blank.txt")
