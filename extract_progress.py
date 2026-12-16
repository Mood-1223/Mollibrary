#!/usr/bin/env python3
"""
[LEGACY / DEPRECATED FOR V2 CONTAINER & BILINGUAL-WRAPPER LAYOUTS]

从旧版（非容器、未切段）_bilingual_temp.epub 中提取翻译进度。
注意：当前版本默认使用 bilingual-source / bilingual-translation 容器与 V2
分段检查点，且内置了 .progress.bin.bak 与带时间戳的 .bak 自动备份机制。
对新版容器结构强行按裸 <p> 配对提取会导致译文与原文混提、下标错位，
本脚本在检测到新版容器布局时会拒绝继续，请改用 .progress.bin.bak 备份恢复。
"""

import pickle
import sys
from copy import copy
from pathlib import Path

from bs4 import BeautifulSoup as bs
from ebooklib import ITEM_DOCUMENT, epub

from book_maker.book_paths import bin_path_for
from book_maker.checkpoint import atomic_write_bytes, create_timestamped_backup


def extract_and_clean(bilingual_path, translate_tags="p"):
    """
    解析 bilingual epub，返回:
    - clean_items: [(item, new_soup)] 去掉译文的干净内容
    - translations: [str] 已完成翻译的文本列表
    """
    book = epub.read_epub(str(bilingual_path))
    new_book = epub.EpubBook()
    new_book.metadata = book.metadata
    new_book.spine = book.spine
    new_book.toc = book.toc

    translations = []
    total_originals = 0
    translated_count = 0

    clean_items = []

    for item in book.get_items():
        if item.get_type() != ITEM_DOCUMENT:
            new_book.add_item(item)
            continue

        soup = bs(item.content, "html.parser")
        if soup.find("div", class_="bilingual-source") or soup.find(
            "div", class_="bilingual-translation"
        ):
            raise RuntimeError(
                "检测到新版 bilingual-source/bilingual-translation 容器布局；"
                "extract_progress.py 仅适用于旧版非分段裸 <p> 输出，请改用 .progress.bin.bak 备份恢复。"
            )
        p_list = soup.findAll(translate_tags.split(","))

        # 去嵌套
        tag_set = set(translate_tags.split(","))
        filtered = []
        for p in p_list:
            parent = p.parent
            # 检查是否有祖先也在 p_list 中
            has_ancestor = False
            while parent:
                if hasattr(parent, 'name') and parent.name in tag_set:
                    has_ancestor = True
                    break
                parent = getattr(parent, 'parent', None)
            if not has_ancestor:
                filtered.append(p)

        p_list = filtered
        i = 0
        while i < len(p_list):
            p = p_list[i]
            text = p.get_text(strip=False)

            # 跳过空段落和特殊文本
            if not text or not text.strip():
                i += 1
                continue

            total_originals += 1

            # 检查下一个 p 是否是不同的文本（即译文）
            next_p = p_list[i + 1] if i + 1 < len(p_list) else None
            if next_p:
                next_text = next_p.get_text(strip=False)
                # 如果下一个文本不同且不是空的，判定为译文
                if (next_text
                        and next_text.strip()
                        and text.strip() != next_text.strip()):
                    # 这是已翻译的段落：原文 + 译文
                    translations.append(next_text.strip())
                    translated_count += 1
                    # 删除译文段落（保留原文）
                    next_p.extract()
                    i += 2
                    continue

            # 未翻译的段落，保留原文
            i += 1

        # 更新 item 内容为去掉译文后的干净版本
        item.content = soup.encode()
        clean_items.append(item)

    return book, translations, total_originals, translated_count


def main():
    bilingual_path = Path(sys.argv[1] if len(sys.argv) > 1 else "")
    if not bilingual_path.exists():
        print("用法: python extract_progress.py <bilingual_temp.epub>")
        sys.exit(1)

    print(f"解析 {bilingual_path.name} ...")
    book, translations, total, translated = extract_and_clean(bilingual_path)

    print(f"  总段落数: {total}")
    print(f"  已翻译: {translated}")
    print(f"  待翻译: {total - translated}")

    if translated == 0:
        print("\n⚠️  没有检测到已翻译的段落。")
        print("   可能原因: 1) 没有设置 translation_style 无法区分 2) 确实没有翻译过")
        print("   建议: 直接用原始 epub 重新翻译")
        sys.exit(1)

    # 保存 .bin 进度文件
    name = bilingual_path.stem
    if name.endswith("_bilingual_temp"):
        clean_name = name[:-len("_bilingual_temp")]
    else:
        clean_name = name + "_clean"

    bin_path = bin_path_for(bilingual_path.parent / f"{clean_name}.epub")
    if bin_path.is_file():
        bak = create_timestamped_backup(bin_path, tag="pre-extract")
        print(f"已备份原有检查点: {bak}")
    atomic_write_bytes(bin_path, pickle.dumps(translations, protocol=4))
    print(f"\n✓ 进度文件: {bin_path}")

    # 保存干净的原文 epub
    clean_epub_path = bilingual_path.parent / f"{clean_name}.epub"
    epub.write_epub(str(clean_epub_path), book, {})
    print(f"✓ 干净原文: {clean_epub_path}")

    print(f"""
{'='*60}
现在运行以下命令继续翻译:

  python make_book.py \\
    --book_name "{clean_epub_path}" \\
    --resume

已翻译 {translated}/{total} 段 ({100*translated/total:.1f}%)，将从第 {translated+1} 段继续。
{'='*60}
""")


if __name__ == "__main__":
    main()
