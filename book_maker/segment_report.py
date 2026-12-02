"""分段诊断工具：对一本 EPUB 统计分段长度分布，检查分段质量。

开发者用法::

    python -m book_maker.segment_report <book.epub>               # 三个预设档位
    python -m book_maker.segment_report book.epub --max-chars 320 # 单个档位
    python -m book_maker.segment_report book.epub --json          # 机器可读输出
    python -m book_maker.segment_report book.epub --examples 5    # 展示典型分段

只做离线分段统计，不调用任何翻译模型。段落筛选与 EPUBBookLoader
的翻译路径保持一致（p 标签、嵌套标签过滤、特殊文本跳过）。
"""

from __future__ import annotations

import argparse
import json
import string
import sys
from dataclasses import asdict
from pathlib import Path

from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub

from book_maker.text_segmenter import (
    format_segment_stats,
    join_segments,
    resolve_tier,
    segment_stats,
    split_long_text_verbose,
)


def collect_paragraphs(epub_path: str):
    """按翻译路径同样的规则收集需要翻译的段落 (text, has_inline_tags)。"""
    book = epub.read_epub(epub_path)
    paragraphs = []
    for item in book.get_items_of_type(ITEM_DOCUMENT):
        soup = BeautifulSoup(item.content, "html.parser")
        for p in soup.findAll("p"):
            t = p.get_text(strip=True)
            if not t or t.isdigit() or all(ch in string.punctuation for ch in t):
                continue
            # 与 loader 一致：段内含行内标签时不会拆段（整段翻译）
            paragraphs.append((p.text, p.find(True) is not None))
    return paragraphs


def analyze(epub_path: str, max_chars: int, examples: int = 0):
    tier = resolve_tier(max_chars)
    if tier is None:
        raise SystemExit("max_chars 必须大于 0（0 表示不分段，没有可统计的分段）")

    notes = []
    lengths = []
    splittable_lengths = []
    split_paragraphs = 0
    tail_short = 0
    rejoin_mismatch = 0
    example_rows = []
    for text, has_inline_tags in collect_paragraphs(epub_path):
        result = split_long_text_verbose(text, max_chars)
        notes.extend(result.notes)
        if len(result.segments) > 1:
            split_paragraphs += 1
            lengths.extend(len(s) for s in result.segments)
            splittable_lengths.extend(len(s) for s in result.segments)
            if join_segments(result.segments) != text:
                rejoin_mismatch += 1
            if len(result.segments[-1]) < tier.ideal_min / 2:
                tail_short += 1
            if examples and len(example_rows) < examples:
                example_rows.append(
                    {"paragraph": text[:80], "segments": result.segments[:6]}
                )
        else:
            lengths.append(len(result.segments[0]) if result.segments else 0)

    stats = segment_stats(lengths, max_chars, unbreakable_count=len(notes))
    stats.splittable_only = segment_stats(splittable_lengths, max_chars)
    return {
        "tier": asdict(tier),
        "paragraph_total": sum(1 for _ in collect_paragraphs(epub_path)),
        "paragraph_split": split_paragraphs,
        "tail_too_short": tail_short,
        "rejoin_mismatch": rejoin_mismatch,
        "stats": asdict(stats),
        "stats_split_only": asdict(stats.splittable_only),
        "notes": notes[:20],
        "note_count": len(notes),
        "examples": example_rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="EPUB 分段质量诊断")
    parser.add_argument("book", help="EPUB 文件路径")
    parser.add_argument(
        "--max-chars",
        type=int,
        default=320,
        help="分段档位目标长度（160/320/640 为预设档，默认 320）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--examples", type=int, default=0, help="展示前 N 个拆分段落")
    args = parser.parse_args(argv)

    if not Path(args.book).is_file():
        parser.error(f"找不到 EPUB 文件: {args.book}")

    report = analyze(args.book, args.max_chars, args.examples)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    print(f"书籍: {Path(args.book).name}")
    print(f"段落总数: {report['paragraph_total']}   被拆分段落: {report['paragraph_split']}")
    print(format_segment_stats(
        segment_stats(
            report["stats"]["lengths"], args.max_chars, report["note_count"]
        )
    ))
    s = report["stats_split_only"]
    print(
        f"仅拆分段产生的分段: {s['count']} 个，平均 {s['mean']} / 中位 {s['median']}"
        f" / P95 {s['p95']} / 最短 {s['min_length']}"
    )
    print(f"拆分段落中尾部过短 (<{report['tier']['ideal_min'] // 2}): {report['tail_too_short']}")
    print(f"拼回原文不一致: {report['rejoin_mismatch']}")
    print(f"无法自然切分的特殊分段: {report['note_count']}")
    for note in report["notes"][:5]:
        print(f"  [特殊] {note}")
    for row in report["examples"]:
        print(f"  [示例] 段落: {row['paragraph']}...")
        for seg in row["segments"]:
            print(f"     ({len(seg)} 字符) {seg[:60]}{'...' if len(seg) > 60 else ''}")


if __name__ == "__main__":
    main()
