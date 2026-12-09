# -*- coding: utf-8 -*-
"""zh-hans 目标 EPUB 译文写出侧简体规范化（OpenCC t2s）离线回归测试。

背景：提示层约束（base_translator.SIMPLIFIED_CHINESE_DIRECTIVE）不能保证
本地模型输出全为简体字形（真实五章运行仍有数千繁简变体差异）。本文件验证
写出侧第二道防线：

* helper.insert_trans / insert_segment_pairs / 合并段落路径对译文做标准
  t2s 转换（单字 + 词组表；藉口→借口、憑藉→凭借 这类词组转换只有词组表
  能给出；乾隆 不被单字表误转成 干隆）；
* 繁体（zh-hant / traditional chinese）与其他目标语言逐字不变；
* 只影响译文：源文节点、原书其余内容不经转换；
* 覆盖写入路径：单段整插、分段配对插入、合并段落（含检查点回放臂）、
  累积批量（translate_paragraphs_acc→deal_old）、batch_use_flag 单段写、
  完整 make_bilingual_book 正常写出、真实检查点 resume 回放；
* OpenCC 初始化/转换失败必须中止当前 EPUB 翻译（fail-closed），给出清楚
  错误，绝不静默输出繁简混杂字形。

不联网：翻译模型由确定性 FakeModel 顶替（与 test_epub_only_filelist.py
同一手法）；书内容为合成的通用英文句 + 通用繁体字形样例，不含任何私有
书籍内容。
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from book_maker.loader.epub_loader import EPUBBookLoader
from book_maker.loader.helper import EPUBBookLoaderHelper
from book_maker.simplified_chinese import (
    SimplifiedConversionError,
    get_t2s_converter,
    is_simplified_chinese_target,
    to_simplified,
)

# OpenCC 标准 t2s 数据实测样例（单字表 + 词组表行为）
TRAD_CHARS = "這裡的時間與記憶，當初發個後記"
SIMP_CHARS = "这里的时间与记忆，当初发个后记"
TRAD_SAMPLE = "藉口與憑藉：乾隆年間的記憶"
SIMP_SAMPLE = "借口与凭借：乾隆年间的记忆"


class FakeModel:
    """确定性离线替身：译文 = 「譯：」+ 原文（繁体前缀供 t2s 断言）。"""

    def __init__(self, key, language, **kwargs):
        self.language = language
        self.glossary = None
        self.calls = 0

    def translate(self, text, *args, **kwargs):
        self.calls += 1
        return "譯：" + str(text)

    def translate_list(self, text_list, *args, **kwargs):
        return [self.translate(getattr(t, "text", t)) for t in text_list]

    def batch_translate(self, index):
        return "譯：批量译文段落"

    def set_glossary(self, terms):
        self.glossary = terms or None

    def build_glossary_block(self, text):
        return ""


def _chapter(book, uid, file_name, title, body_html):
    ch = epub.EpubHtml(title=title, file_name=file_name, lang="en", uid=uid)
    # 内容不能带 <?xml ...?> 声明——ebooklib 0.18.1 get_body_content 遇声明返回空
    ch.content = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>'
        + title
        + "</title></head><body>"
        + body_html
        + "</body></html>"
    )
    book.add_item(ch)
    return ch


LONG_BODY = ("The garden changed slowly through the seasons. " * 12).strip()


def build_sample_epub(path):
    """两段样本书：短段（整段插入路径）+ 超长段（触发分段配对插入）。"""
    book = epub.EpubBook()
    book.set_identifier("mollibrary-zh-hans-output")
    book.set_title("Simplified Output Sample")
    book.set_language("en")
    _chapter(
        book,
        "c1",
        "text/c1.xhtml",
        "Chapter One",
        "<p>The weather turned warm after the rain stopped.</p>"
        f"<p>{LONG_BODY}</p>",
    )
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.toc = [epub.Link("text/c1.xhtml", "Chapter One", "c1l")]
    book.spine = ["nav"] + [i for i in book.get_items_of_type(ITEM_DOCUMENT)]
    epub.write_epub(str(path), book, {})
    return path


def make_loader(src, language="zh-hans", resume=False):
    loader = EPUBBookLoader(str(src), FakeModel, "key", resume, language)
    return loader


def output_xhtml_text(epub_path):
    with zipfile.ZipFile(epub_path) as zf:
        parts = []
        for name in zf.namelist():
            if name.lower().endswith((".xhtml", ".html", ".htm")):
                parts.append(zf.read(name).decode("utf-8"))
        return "\n".join(parts)


def soup_paragraph(text):
    soup = BeautifulSoup(
        f'<html><body><p id="src-1">{text}</p></body></html>', "html.parser"
    )
    return soup, soup.find("p")


# ---------- 模块层：转换器与失败语义 ----------


def test_to_simplified_converts_chars_and_phrases():
    assert to_simplified(TRAD_CHARS) == SIMP_CHARS
    assert to_simplified(TRAD_SAMPLE) == SIMP_SAMPLE
    # 词组表保护：单字表会把 乾 转成 干，词组条目必须保住 乾隆
    assert to_simplified("乾隆") == "乾隆"
    # 简体输入逐字恒等（ASCII 与标点原样）
    assert to_simplified("这里的译文 Model v2.0 <em>x</em>") == (
        "这里的译文 Model v2.0 <em>x</em>"
    )


def test_converter_is_lazy_and_reused():
    assert get_t2s_converter() is get_t2s_converter()


def test_import_failure_is_loud_not_silent(monkeypatch):
    import book_maker.simplified_chinese as sc

    monkeypatch.setattr(sc, "_converter", None)
    monkeypatch.setitem(sys.modules, "opencc", None)
    with pytest.raises(SimplifiedConversionError) as excinfo:
        to_simplified(TRAD_SAMPLE)
    assert "opencc" in str(excinfo.value)
    assert "中止" in str(excinfo.value)


# ---------- helper 层：统一插入点 ----------


def _make_helper(language):
    return EPUBBookLoaderHelper(FakeModel("key", language), 1, "", False, False)


def test_insert_trans_normalizes_translation_and_keeps_source():
    helper = _make_helper("zh-hans")
    source = "The weather turned warm after the rain stopped."
    soup, p = soup_paragraph(source)
    helper.insert_trans(p, TRAD_SAMPLE)
    source_box = soup.find("div", class_="bilingual-source")
    trans_box = soup.find("div", class_="bilingual-translation")
    assert source_box is not None and trans_box is not None
    # 译文已规范化（含词组 藉口→借口、憑藉→凭借，乾隆 保留）
    assert trans_box.get_text() == SIMP_SAMPLE
    # 源文节点逐字不变（英文原样，未被转换流程触碰）
    assert source_box.find("p").get_text() == source
    assert soup.find("p", id="src-1") is not None


def test_insert_trans_traditional_and_other_targets_byte_identical():
    trad = "當時的後記與記憶：藉口與憑藉"
    for language in ("traditional chinese", "zh-hant", "french", "fr", None):
        helper = _make_helper(language)
        soup, p = soup_paragraph("Original paragraph text.")
        helper.insert_trans(p, trad)
        trans_box = soup.find("div", class_="bilingual-translation")
        assert trans_box is not None
        assert trans_box.get_text() == trad, f"language={language!r} 被意外转换"


def test_normalize_translation_gating():
    assert _make_helper("zh-hans").normalize_translation(TRAD_CHARS) == SIMP_CHARS
    for language in ("zh-hant", "french", None):
        assert _make_helper(language).normalize_translation(TRAD_CHARS) == TRAD_CHARS
    # 非字符串不经转换（保持既有下游行为），zh-hans 的字符串才走 OpenCC
    assert _make_helper("zh-hans").normalize_translation(None) is None


def test_insert_segment_pairs_converts_each_segment():
    helper = _make_helper("zh-hans")
    source = "Alice walked through the garden. Then she closed the gate quietly."
    soup, p = soup_paragraph(source)
    helper.insert_segment_pairs(
        p,
        ["Alice walked through the garden.", "Then she closed the gate quietly."],
        ["這裡的時間與記憶。", "藉口與憑藉。"],
        "",
        False,
    )
    trans_texts = [
        b.get_text() for b in soup.find_all("div", class_="bilingual-translation")
    ]
    assert trans_texts == ["这里的时间与记忆。", "借口与凭借。"]
    source_texts = [
        b.get_text() for b in soup.find_all("div", class_="bilingual-source")
    ]
    assert source_texts == [
        "Alice walked through the garden.",
        "Then she closed the gate quietly.",
    ]


# ---------- loader 层：各写入路径 ----------


def test_combined_block_path_normalizes_before_assignment(tmp_path):
    loader = make_loader(build_sample_epub(tmp_path / "src.epub"))
    loader.single_translate = True

    soup = BeautifulSoup(
        "<html><body><p>First line.</p><p>Second line.</p></body></html>",
        "html.parser",
    )
    p_block = soup.find_all("p")
    # 每行都带繁体前缀，模拟合并译文按行拆回各段
    loader.translate_model.translate = lambda text: "\n".join(
        "譯：" + line for line in str(text).split("\n")
    )
    loader._process_combined_paragraph(p_block, 0, 0)
    # 合并模式译文替换进源段（既有行为），规范化必须发生在赋值之前
    assert p_block[0].string == "译：First line."
    assert p_block[1].string == "译：Second line."


def test_combined_checkpoint_replay_arm_normalizes(tmp_path):
    loader = make_loader(build_sample_epub(tmp_path / "src.epub"))
    loader.resume = True
    loader.p_to_save = [TRAD_SAMPLE]  # 旧检查点中的原始繁体译文
    soup, p = soup_paragraph("Original line.")
    loader._process_combined_paragraph([p], 0, 1)
    assert p.string == SIMP_SAMPLE


def test_accumulated_batch_path_normalizes(tmp_path):
    loader = make_loader(build_sample_epub(tmp_path / "src.epub"))
    soup = BeautifulSoup(
        "<html><body><p>First paragraph text here.</p>"
        "<p>Second paragraph text here.</p></body></html>",
        "html.parser",
    )
    loader.translate_paragraphs_acc(soup.find_all("p"), send_num=10000)
    trans_texts = [
        b.get_text() for b in soup.find_all("div", class_="bilingual-translation")
    ]
    assert trans_texts == [
        "译：First paragraph text here.",
        "译：Second paragraph text here.",
    ]
    source_texts = [
        b.get_text() for b in soup.find_all("div", class_="bilingual-source")
    ]
    assert source_texts == [
        "First paragraph text here.",
        "Second paragraph text here.",
    ]


def test_batch_use_flag_single_write_normalizes(tmp_path):
    loader = make_loader(build_sample_epub(tmp_path / "src.epub"))
    loader.is_test = True  # 单元级路径，跳过检查点落盘
    loader.batch_use_flag = True
    soup, p = soup_paragraph("Batch paragraph text.")
    new_p = p
    loader._process_paragraph(p, new_p, 0, 0, item_file="text/c1.xhtml")
    trans_box = soup.find("div", class_="bilingual-translation")
    assert trans_box.get_text() == "译：批量译文段落"


def test_full_run_and_checkpoint_resume_write_simplified(tmp_path):
    src = build_sample_epub(tmp_path / "src.epub")

    loader = make_loader(src)
    loader.make_bilingual_book()
    output = tmp_path / "src_bilingual.epub"
    assert output.exists()
    text = output_xhtml_text(output)
    # 正常写出路径：短段整插 + 超长段分段配对，译文前缀均已转简体
    assert "譯：" not in text
    assert text.count("译：") >= 3
    assert "The weather turned warm after the rain stopped." in text
    assert "The garden changed slowly through the seasons." in text

    # 检查点 resume 回放：全部段落走 _insert_saved_translation（整插 +
    # 分段两条子路径），回放译文同样规范化；原检查点为原始繁体
    output.unlink()
    resume_loader = make_loader(src, resume=True)
    assert len(resume_loader.p_to_save) == 2
    assert any("譯：" in str(entry) for entry in resume_loader.p_to_save)
    resume_loader.make_bilingual_book()
    assert output.exists()
    text2 = output_xhtml_text(output)
    assert "譯：" not in text2
    assert text2.count("译：") >= 3
    assert "The weather turned warm after the rain stopped." in text2


def test_conversion_failure_aborts_epub_translation(tmp_path, monkeypatch):
    src = build_sample_epub(tmp_path / "src.epub")
    loader = make_loader(src)

    import book_maker.loader.helper as helper_module

    def _boom(text):
        raise SimplifiedConversionError("OpenCC t2s 转换失败（测试注入）")

    monkeypatch.setattr(helper_module, "to_simplified", _boom)
    with pytest.raises(SystemExit) as excinfo:
        loader.make_bilingual_book()
    # fail-closed：通用异常路径 sys.exit(1)，进度检查点保留可续译
    assert excinfo.value.code == 1


# ---------- 判别函数（唯一真源迁移后的兼容性） ----------


def test_is_simplified_chinese_target_aliases():
    for value in (
        "zh-hans",
        "zh-hans-cn",
        "zh-cn",
        "zh",
        "simplified chinese",
        "Chinese Simplified",
        "简体中文",
        " 简体 ",
    ):
        assert is_simplified_chinese_target(value), value
    for value in ("zh-hant", "traditional chinese", "zh-tw", "french", "", None):
        assert not is_simplified_chinese_target(value), value
