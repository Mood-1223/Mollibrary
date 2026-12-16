#!/usr/bin/env python3
"""
[LEGACY / DEPRECATED FOR V2 CONTAINER & BILINGUAL-WRAPPER LAYOUTS]

Recover translation progress from a legacy (pre-wrapper, unsplit) bilingual_temp.epub file.

Note: Modern Mollibrary uses ``div.bilingual-source`` / ``div.bilingual-translation``
wrappers, V2 segmented checkpoints with ``source_hash``/``config_fingerprint``, and
automatic ``.progress.bin.bak`` / timestamped ``.bak`` backups managed by
``book_maker/checkpoint.py``. Prefer restoring from ``.progress.bin.bak`` instead of
running this legacy script on modern bilingual outputs.
"""

import argparse
import pickle
import sys
from pathlib import Path

from bs4 import BeautifulSoup as bs
from ebooklib import ITEM_DOCUMENT, epub

from book_maker.book_paths import bin_path_for
from book_maker.checkpoint import atomic_write_bytes, create_timestamped_backup


def _has_modern_bilingual_wrappers(bilingual_epub_path):
    book = epub.read_epub(bilingual_epub_path)
    for item in book.get_items_of_type(ITEM_DOCUMENT):
        soup = bs(item.content, "html.parser")
        if soup.find("div", class_="bilingual-source") or soup.find(
            "div", class_="bilingual-translation"
        ):
            return True
    return False


def extract_translations(bilingual_epub_path, translate_tags="p"):
    """Extract translated text from a bilingual epub."""
    book = epub.read_epub(bilingual_epub_path)
    translations = []

    for item in book.get_items_of_type(ITEM_DOCUMENT):
        soup = bs(item.content, "html.parser")
        p_list = soup.findAll(translate_tags.split(","))

        for p in p_list:
            text = p.get_text(strip=False) if hasattr(p, 'get_text') else str(p)
            if text and text.strip():
                translations.append(text)

    return translations


def main():
    parser = argparse.ArgumentParser(
        description="Recover translation progress from bilingual_temp.epub"
    )
    parser.add_argument("bilingual_epub", help="Path to the _bilingual_temp.epub file")
    parser.add_argument("--original", help="Path to the original epub (for comparison)")
    parser.add_argument(
        "--output-bin",
        help="Custom output path for the .bin file (default: based on original name)",
    )
    parser.add_argument(
        "--tags",
        default="p",
        help="Translate tags used (default: p)",
    )
    args = parser.parse_args()

    bilingual_path = Path(args.bilingual_epub)
    if not bilingual_path.exists():
        print(f"Error: {bilingual_path} not found")
        sys.exit(1)

    if _has_modern_bilingual_wrappers(str(bilingual_path)):
        print(
            "Error: 检测到新版 bilingual-source/bilingual-translation 容器布局。"
            "该离线脚本仅适用于旧版非分段裸 <p> 输出，强行提取会导致原文与译文混提错位。"
            "请直接使用同目录下的 .progress.bin.bak 或带时间戳的 .bak 检查点备份恢复。"
        )
        sys.exit(2)

    print(f"Reading {bilingual_path} ...")
    translations = extract_translations(str(bilingual_path), args.tags)
    print(f"Found {len(translations)} paragraphs in bilingual epub")

    if args.original:
        orig_path = Path(args.original)
        if not orig_path.exists():
            print(f"Error: {orig_path} not found")
            sys.exit(1)
        orig_translations = extract_translations(str(orig_path), args.tags)
        print(f"Found {len(orig_translations)} paragraphs in original epub")

        # Count how many differ (i.e., have been translated)
        translated_count = 0
        for i, (orig, biling) in enumerate(
            zip(orig_translations, translations[: len(orig_translations)])
        ):
            if orig.strip() != biling.strip():
                translated_count = i + 1
        print(f"Estimated translated paragraphs: {translated_count}/{len(orig_translations)}")
        print(f"Progress: {100 * translated_count / len(orig_translations):.1f}%")

        # Determine bin path
        if args.output_bin:
            bin_path = Path(args.output_bin)
        else:
            bin_path = bin_path_for(orig_path)

        # Save only the translated portion
        to_save = translations[:translated_count]
        if bin_path.is_file():
            bak = create_timestamped_backup(bin_path, tag="pre-recover")
            print(f"Backed up existing checkpoint to {bak}")
        print(f"Saving {len(to_save)} translations to {bin_path} ...")
        atomic_write_bytes(bin_path, pickle.dumps(to_save, protocol=4))
        print(f"Done! Now run:")
        print(f'  python make_book.py --book_name "{orig_path}" --resume')
    else:
        # Without original, save all non-original paragraphs as-is
        # Determine bin path from bilingual epub name
        # Strip _bilingual_temp suffix to guess original name
        name = bilingual_path.stem
        if name.endswith("_bilingual_temp"):
            orig_name = name[: -len("_bilingual_temp")]
            orig_stem = orig_name
        else:
            orig_stem = name

        if args.output_bin:
            bin_path = Path(args.output_bin)
        else:
            bin_path = bin_path_for(bilingual_path.parent / f"{orig_stem}.epub")

        # Save all as progress
        if bin_path.is_file():
            bak = create_timestamped_backup(bin_path, tag="pre-recover")
            print(f"Backed up existing checkpoint to {bak}")
        print(f"Saving {len(translations)} translations to {bin_path} ...")
        atomic_write_bytes(bin_path, pickle.dumps(translations, protocol=4))
        print(f"Done!")
        print(f"NOTE: Without --original, this saves ALL paragraphs as progress.")
        print(f"If the bilingual epub contains duplicates, use --original to compare.")


if __name__ == "__main__":
    main()
