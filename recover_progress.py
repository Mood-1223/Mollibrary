#!/usr/bin/env python3
"""
Recover translation progress from a bilingual_temp.epub file.

When the translation is interrupted, a _bilingual_temp.epub is saved with
completed translations. This script extracts those translations into a .bin
file so you can resume with --resume on the ORIGINAL epub.

Usage:
    python recover_progress.py <bilingual_temp.epub> [--original <original.epub>]

    If --original is provided, also checks how many paragraphs differ between
    the original and the bilingual version to estimate progress.
"""

import argparse
import pickle
import sys
from pathlib import Path

from bs4 import BeautifulSoup as bs
from ebooklib import ITEM_DOCUMENT, epub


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
            bin_path = Path(orig_path.parent) / f".{orig_path.stem}.temp.bin"

        # Save only the translated portion
        to_save = translations[:translated_count]
        print(f"Saving {len(to_save)} translations to {bin_path} ...")
        with open(bin_path, "wb") as f:
            pickle.dump(to_save, f)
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
            bin_path = Path(bilingual_path.parent) / f".{orig_stem}.temp.bin"

        # Save all as progress
        print(f"Saving {len(translations)} translations to {bin_path} ...")
        with open(bin_path, "wb") as f:
            pickle.dump(translations, f)
        print(f"Done!")
        print(f"NOTE: Without --original, this saves ALL paragraphs as progress.")
        print(f"If the bilingual epub contains duplicates, use --original to compare.")


if __name__ == "__main__":
    main()
