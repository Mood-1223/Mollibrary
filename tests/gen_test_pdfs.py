#!/usr/bin/env python
"""Generate test fixtures for the document_processing pipeline:
  tests/fixtures/sample_text.pdf    - text-layer PDF, 3 chapters, headers/footers/page numbers, bookmarks
  tests/fixtures/sample_scanned.pdf - same content rendered as page images (no text layer) -> exercises OCR
Run with the conda ocr env python (has fpdf2 + pillow + img2pdf):
  /home/lain/miniconda3/envs/ocr/bin/python tests/gen_test_pdfs.py
"""
import io
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
FIX.mkdir(exist_ok=True)

FONT = "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc"
FONT_BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"

CHAPTERS = [
    ("第一章 清晨的雾", [
        "雾从河面上升起来，像一匹缓慢展开的灰布，把对岸的灯火一层层裹进去。",
        "林秋站在桥栏边，数着远处驳船上的灯。一共七盏，和他昨夜梦里数到的数目一样。他觉得这是一个信号，虽然他说不清信号的内容是什么。",
        "卖豆浆的摊子在天亮前就支起来了，白汽混进雾里，分不清哪一缕是豆浆的，哪一缕是河的。老板娘隔着雾气喊他的名字，声音被水沾湿，听起来像从很远的地方传来。",
        "他应了一声，却没有立刻过去。他在等一个人，一个说过会在雾最大的那天回来的人。",
    ]),
    ("第二章 旧信", [
        "信封的边缘已经磨圆了，邮票上的帆船褪成了淡蓝色，像雾天的海。",
        "林秋把信抽出来，展开。纸很薄，字迹是钢笔写的，笔画在纸上留下浅浅的沟壑。写信的人用力很轻，像是怕惊动纸的另一面。",
        "「如果你看到这封信的时候雾很大，」信上写，「那就来桥上等我。雾会把别的路都藏起来，只留下这一条。」",
        "落款的日期是三年前，也是这样一个雾大的清晨。那天他没有去桥上，他在医院的走廊里，等着一个不会被宣布的结果。",
        "三年里他搬了两次家，换了一份工作，学会了在豆浆里不加糖。信却一直跟着他，像一枚不肯沉下去的硬币。",
    ]),
    ("第三章 归航", [
        "驳船的汽笛响了七声，每响一声，雾就退开一点，仿佛声音是有重量的，可以把雾压实、压薄。",
        "一个人影从跳板上走下来，提着旧行李箱，箱子的轮子坏了一只，在水泥地上划出断续的声响。",
        "林秋认出了那个走路的姿势——右肩略沉，像是常年背着什么重物。他站在原地，忽然发现自己准备好的所有话都太轻了，配不上这三年的重量。",
        "「雾真大。」走近的人先开口，笑了笑，「还好，我记得路。」",
        "河对岸的灯火一盏一盏亮回来。豆浆摊的白汽还在升。林秋想，信号的内容他现在懂了：有些人回来，不需要理由，就像雾升起，不需要预告。",
        "他们并肩往镇里走。身后，第七盏灯终于完全亮了起来，像一只慢慢睁开的眼睛。",
    ]),
]


def build_text_pdf(path: Path):
    from fpdf import FPDF

    class BookPDF(FPDF):
        def header(self):
            if self.page_no() == 1:
                return
            self.set_y(6)
            self.set_font("cjk", "", 8)
            self.cell(0, 5, "《雾中来信》 · 测试版", align="C", new_x="LMARGIN", new_y="NEXT")

        def footer(self):
            if self.page_no() == 1:
                return
            self.set_y(-14)
            self.set_font("cjk", "", 8)
            self.cell(0, 5, f"- {self.page_no()} -", align="C")

    pdf = BookPDF(format="A5")
    pdf.set_auto_page_break(auto=True, margin=20)
    pdf.add_font("cjk", "", FONT)
    pdf.add_font("cjk", "B", FONT_BOLD)
    pdf.set_title("雾中来信")
    pdf.set_author("测试作者")
    pdf.set_lang("zh-CN")

    # cover page
    pdf.add_page()
    pdf.set_font("cjk", "B", 26)
    pdf.ln(50)
    pdf.cell(0, 15, "雾中来信", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("cjk", "", 12)
    pdf.cell(0, 10, "测试作者 著", align="C", new_x="LMARGIN", new_y="NEXT")

    for title, paras in CHAPTERS:
        pdf.add_page()
        pdf.start_section(title, level=0)  # creates bookmark/outline
        pdf.set_font("cjk", "B", 16)
        pdf.cell(0, 12, title, align="C", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)
        pdf.set_font("cjk", "", 11)
        # header & footer to test cleaning
        for i, p in enumerate(paras):
            # every page gets a running header and page number footer via fpdf hooks;
            # simpler: manually stamp header/footer per page below
            pdf.multi_cell(0, 7, "　　" + p)
            pdf.ln(2)
    pdf.output(str(path))
    print("wrote", path)


def build_scanned_pdf(text_pdf: Path, out: Path):
    """Render each page of the text PDF to an image (via pymupdf if available, else
    rebuild pages from text with PIL), then img2pdf them into a scanned PDF."""
    import img2pdf

    images = []
    try:
        import pymupdf  # noqa
        doc = pymupdf.open(str(text_pdf))
        for page in doc:
            pix = page.get_pixmap(dpi=150)
            images.append(io.BytesIO(pix.tobytes("png")))
        doc.close()
    except ImportError:
        from PIL import Image, ImageDraw, ImageFont

        font = ImageFont.truetype(FONT, 34)
        bold = ImageFont.truetype(FONT_BOLD, 60)
        y0 = 0
        pages = [("cover", None)] + [(t, p) for t, p in CHAPTERS]
        for kind, body in pages:
            img = Image.new("RGB", (1240, 1754), "white")
            d = ImageDraw.Draw(img)
            if kind == "cover":
                d.text((620, 500), "雾中来信", font=bold, anchor="mm", fill="black")
                d.text((620, 620), "测试作者 著", font=font, anchor="mm", fill="black")
            else:
                d.text((620, 120), kind, font=bold, anchor="mm", fill="black")
                y = 260
                for para in body:
                    # crude wrap
                    line = ""
                    for ch in para:
                        line += ch
                        if len(line) >= 22:
                            d.text((120, y), line, font=font, fill="black")
                            y += 52
                            line = ""
                    if line:
                        d.text((120, y), line, font=font, fill="black")
                        y += 52
                    y += 30
            buf = io.BytesIO()
            img.save(buf, "PNG")
            images.append(buf)
    with open(out, "wb") as f:
        f.write(img2pdf.convert([b.getvalue() for b in images]))
    print("wrote", out)


if __name__ == "__main__":
    t = FIX / "sample_text.pdf"
    build_text_pdf(t)
    build_scanned_pdf(t, FIX / "sample_scanned.pdf")
