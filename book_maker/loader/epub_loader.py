import os
import pickle
import posixpath
import string
import sys
import time
from copy import copy
from pathlib import Path

from bs4 import BeautifulSoup as bs
from bs4 import Tag
from bs4.element import NavigableString
from ebooklib import ITEM_DOCUMENT, epub
from rich import print
from tqdm import tqdm

from book_maker.utils import num_tokens_from_text, prompt_config_to_kwargs
from book_maker.text_segmenter import join_segments, split_long_text

from .base_loader import BaseBookLoader
from .helper import (
    BILINGUAL_CSS,
    BILINGUAL_CSS_FILE_NAME,
    BILINGUAL_SOURCE_CLASS,
    BILINGUAL_TRANSLATION_CLASS,
    EPUBBookLoaderHelper,
    is_text_link,
    not_trans,
)


class EPUBBookLoader(BaseBookLoader):
    def __init__(
        self,
        epub_name,
        model,
        key,
        resume,
        language,
        model_api_base=None,
        is_test=False,
        test_num=5,
        prompt_config=None,
        single_translate=False,
        context_flag=False,
        temperature=1.0,
        context_paragraph_limit=0,
        translation_first=False,
        translation_profile="standard",
        max_segment_chars=320,
        source_language=None,
    ):
        self.epub_name = epub_name
        self.new_epub = epub.EpubBook()
        self.translate_model = model(
            key,
            language,
            api_base=model_api_base,
            context_flag=context_flag,
            context_paragraph_limit=context_paragraph_limit,
            temperature=temperature,
            translation_profile=translation_profile,
            source_language=source_language,
            **prompt_config_to_kwargs(prompt_config),
        )
        self.is_test = is_test
        self.test_num = test_num
        self.translate_tags = "p"
        self.exclude_translate_tags = "sup"
        self.allow_navigable_strings = False
        self.accumulated_num = 1
        self.translation_style = ""
        self.context_flag = context_flag
        self.translation_first = translation_first
        self.max_segment_chars = max(0, int(max_segment_chars or 0))
        self.helper = EPUBBookLoaderHelper(
            self.translate_model,
            self.accumulated_num,
            self.translation_style,
            self.context_flag,
            self.translation_first,
        )
        self.retranslate = None
        self.exclude_filelist = ""
        self.only_filelist = ""
        self.single_translate = single_translate
        self.block_size = -1
        self.batch_use_flag = False
        self.batch_flag = False
        # glossary prescan switches, set by cli.py after construction
        self.glossary_flag = False
        self.glossary_refresh = False

        # monkey patch for # 173
        def _write_items_patch(obj):
            for item in obj.book.get_items():
                if isinstance(item, epub.EpubNcx):
                    obj.out.writestr(
                        "%s/%s" % (obj.book.FOLDER_NAME, item.file_name), obj._get_ncx()
                    )
                elif isinstance(item, epub.EpubNav):
                    obj.out.writestr(
                        "%s/%s" % (obj.book.FOLDER_NAME, item.file_name),
                        obj._get_nav(item),
                    )
                elif item.manifest:
                    obj.out.writestr(
                        "%s/%s" % (obj.book.FOLDER_NAME, item.file_name), item.content
                    )
                else:
                    obj.out.writestr("%s" % item.file_name, item.content)

        def _check_deprecated(obj):
            pass

        epub.EpubWriter._write_items = _write_items_patch
        epub.EpubReader._check_deprecated = _check_deprecated

        try:
            self.origin_book = epub.read_epub(self.epub_name)
        except Exception:
            # tricky monkey patch for #71 if you don't know why please check the issue and ignore this
            # when upstream change will TODO fix this
            def _load_spine(obj):
                spine = obj.container.find("{%s}%s" % (epub.NAMESPACES["OPF"], "spine"))

                obj.book.spine = [
                    (t.get("idref"), t.get("linear", "yes")) for t in spine
                ]
                obj.book.set_direction(spine.get("page-progression-direction", None))

            epub.EpubReader._load_spine = _load_spine
            self.origin_book = epub.read_epub(self.epub_name)

        self.p_to_save = []
        self.resume = resume
        self.bin_path = f"{Path(epub_name).parent}/.{Path(epub_name).stem}.temp.bin"
        if self.resume:
            self.load_state()

    @staticmethod
    def _is_special_text(text):
        return (
            text.isdigit()
            or text.isspace()
            or is_text_link(text)
            or all(char in string.punctuation for char in text)
        )

    def _make_new_book(self, book):
        new_book = epub.EpubBook()
        new_book.metadata = book.metadata
        new_book.spine = book.spine
        new_book.toc = book.toc
        return new_book

    @staticmethod
    def _is_already_translated(p):
        """Check if a paragraph already has a translation inserted after it.

        Recognizes both output layouts:
        * the default classed layout — the paragraph lives inside a
          ``bilingual-source`` / ``bilingual-translation`` wrapper div
          (this also skips the translation paragraph itself);
        * the legacy ``--translation_style`` layout — the next sibling
          <p> carries a style attribute.
        Without a recognizable marker we cannot reliably distinguish
        translated paragraphs from normal consecutive paragraphs in the
        original book, so we err on the side of translating rather than
        skipping.
        """
        parent = getattr(p, "parent", None)
        if parent is not None and getattr(parent, "name", None) == "div":
            classes = parent.get("class") or []
            if isinstance(classes, str):
                classes = classes.split()
            if (
                BILINGUAL_SOURCE_CLASS in classes
                or BILINGUAL_TRANSLATION_CLASS in classes
            ):
                return True
        if hasattr(p, 'next_sibling') and p.next_sibling:
            next_sib = p.next_sibling
            # Skip whitespace/navigable strings between elements
            while next_sib and isinstance(next_sib, NavigableString) and not next_sib.strip():
                next_sib = next_sib.next_sibling
            # Only skip if the next tag has a *style* attribute — that is how
            # insert_trans() marks inserted translations.  Without a style we
            # cannot tell a translation apart from the next original paragraph.
            if (
                next_sib
                and hasattr(next_sib, 'name')
                and next_sib.name == p.name
                and hasattr(next_sib, 'get')
            ):
                style = next_sib.get('style', '')
                if style:
                    return True
        return False

    def _extract_paragraph(self, p):
        for p_exclude in self.exclude_translate_tags.split(","):
            # for issue #280
            if type(p) == NavigableString:
                continue
            for pt in p.find_all(p_exclude):
                pt.extract()
        return p

    def _process_paragraph(self, p, new_p, index, p_to_save_len):
        if self.resume and index < p_to_save_len:
            saved = self.p_to_save[index]
        else:
            t_text = ""
            if self.batch_flag:
                self.translate_model.add_to_batch_translate_queue(index, new_p.text)
            elif self.batch_use_flag:
                t_text = self.translate_model.batch_translate(index)
            else:
                source_segments = split_long_text(new_p.text, self.max_segment_chars)
                translations = [self.translate_model.translate(segment) for segment in source_segments]
                if any(not translated or not translated.strip() for translated in translations):
                    raise ValueError(f"第 {index + 1} 段未收到完整译文，已保留此前的翻译进度")
                if len(source_segments) > 1:
                    saved = {
                        "version": 1,
                        "source_segments": source_segments,
                        "translations": translations,
                        "split_output": type(p) != NavigableString and p.find(True) is None,
                    }
                else:
                    saved = translations[0]
            if self.batch_flag:
                return index + 1
            if self.batch_use_flag and (not t_text or not t_text.strip()):
                raise ValueError(f"第 {index + 1} 段未收到译文，已保留此前的翻译进度")
            if self.batch_use_flag:
                saved = t_text
            self.p_to_save.append(saved)

        self._insert_saved_translation(p, saved)
        index += 1

        if index % 20 == 0:
            self._save_progress()
        # Save temp book every 200 paragraphs so we don't lose work
        if index % 200 == 0:
            self._save_temp_book()
        return index

    def _insert_saved_translation(self, p, saved):
        if isinstance(saved, dict) and saved.get("version") == 1:
            source_segments = saved.get("source_segments") or []
            translations = saved.get("translations") or []
            if saved.get("split_output") and source_segments and len(source_segments) == len(translations):
                self.helper.insert_segment_pairs(
                    p,
                    source_segments,
                    translations,
                    self.translation_style,
                    self.single_translate,
                )
                return
            translated = join_segments(str(value) for value in translations if value)
        else:
            translated = str(saved)
        self.helper.insert_trans(
            p, translated, self.translation_style, self.single_translate
        )

    def _process_combined_paragraph(self, p_block, index, p_to_save_len):
        text = []

        for p in p_block:
            if self.resume and index < p_to_save_len:
                p.string = self.p_to_save[index]
            else:
                p_text = p.text.rstrip()
                text.append(p_text)

            if self.is_test and index >= self.test_num:
                break

            index += 1

        if len(text) > 0:
            translated_text = self.translate_model.translate("\n".join(text))
            translated_text = translated_text.split("\n")
            text_len = len(translated_text)

            for i in range(text_len):
                t = translated_text[i]

                if i >= len(p_block):
                    p = p_block[-1]
                else:
                    p = p_block[i]

                if type(p) == NavigableString:
                    p = t
                else:
                    p.string = t

                self.helper.insert_trans(
                    p, p.string, self.translation_style, self.single_translate
                )

        self._save_progress()
        return index

    def translate_paragraphs_acc(self, p_list, send_num):
        count = 0
        wait_p_list = []
        for i in range(len(p_list)):
            p = p_list[i]
            print(f"translating {i}/{len(p_list)}")
            temp_p = copy(p)

            for p_exclude in self.exclude_translate_tags.split(","):
                # for issue #280
                if type(p) == NavigableString:
                    continue
                for pt in temp_p.find_all(p_exclude):
                    pt.extract()

            if any(
                [not p.text, self._is_special_text(temp_p.text), not_trans(temp_p.text)]
            ):
                if i == len(p_list) - 1:
                    self.helper.deal_old(wait_p_list, self.single_translate)
                continue
            length = num_tokens_from_text(temp_p.text)
            if length > send_num:
                self.helper.deal_new(p, wait_p_list, self.single_translate)
                continue
            if i == len(p_list) - 1:
                if count + length < send_num:
                    wait_p_list.append(p)
                    self.helper.deal_old(wait_p_list, self.single_translate)
                else:
                    self.helper.deal_new(p, wait_p_list, self.single_translate)
                break
            if count + length < send_num:
                count += length
                wait_p_list.append(p)
            else:
                self.helper.deal_old(wait_p_list, self.single_translate)
                wait_p_list.append(p)
                count = length

    def get_item(self, book, name):
        for item in book.get_items():
            if item.file_name == name:
                return item

    def find_items_containing_string(self, book, search_string):
        matching_items = []

        for item in book.get_items_of_type(ITEM_DOCUMENT):
            content = item.get_content().decode("utf-8")
            if search_string in content:
                matching_items.append(item)

        return matching_items

    def retranslate_book(self, index, p_to_save_len, pbar, trans_taglist, retranslate):
        complete_book_name = retranslate[0]
        fixname = retranslate[1]
        fixstart = retranslate[2]
        fixend = retranslate[3]

        if fixend == "":
            fixend = fixstart

        name_fix = complete_book_name

        complete_book = epub.read_epub(complete_book_name)

        if fixname == "":
            fixname = self.find_items_containing_string(complete_book, fixstart)[
                0
            ].file_name
            print(f"auto find fixname: {fixname}")

        new_book = self._make_new_book(complete_book)

        complete_item = self.get_item(complete_book, fixname)
        if complete_item is None:
            return

        ori_item = self.get_item(self.origin_book, fixname)
        if ori_item is None:
            return

        soup_complete = bs(complete_item.content, "html.parser")
        soup_ori = bs(ori_item.content, "html.parser")

        p_list_complete = soup_complete.findAll(trans_taglist)
        p_list_ori = soup_ori.findAll(trans_taglist)

        target = None
        tagl = []

        # extract from range
        find_end = False
        find_start = False
        for tag in p_list_complete:
            if find_end:
                tagl.append(tag)
                break

            if fixend in tag.text:
                find_end = True
            if fixstart in tag.text:
                find_start = True

            if find_start:
                if not target:
                    target = tag.previous_sibling
                tagl.append(tag)

        for t in tagl:
            t.extract()

        flag = False
        extract_p_list_ori = []
        for p in p_list_ori:
            if fixstart in p.text:
                flag = True
            if flag:
                extract_p_list_ori.append(p)
            if fixend in p.text:
                break

        for t in extract_p_list_ori:
            if target:
                target.insert_after(t)
                target = t

        for item in complete_book.get_items():
            if item.file_name != fixname:
                new_book.add_item(item)
        if soup_complete:
            complete_item.content = soup_complete.encode()

        index = self.process_item(
            complete_item,
            index,
            p_to_save_len,
            pbar,
            new_book,
            trans_taglist,
            fixstart,
            fixend,
        )
        epub.write_epub(f"{name_fix}", new_book, {})

    def has_nest_child(self, element, trans_taglist):
        if isinstance(element, Tag):
            for child in element.children:
                if child.name in trans_taglist:
                    return True
                if self.has_nest_child(child, trans_taglist):
                    return True
        return False

    def filter_nest_list(self, p_list, trans_taglist):
        filtered_list = [p for p in p_list if not self.has_nest_child(p, trans_taglist)]
        return filtered_list

    def _iter_glossary_paragraph_texts(self):
        """Yield paragraph texts for the glossary prescan.

        Mirrors the filtering used on the translation path (process_item):
        only_filelist / exclude_filelist item filtering, nested-tag
        filtering and special-text skipping, so the glossary is built from
        the same corpus that will actually be translated.
        """
        trans_taglist = self.translate_tags.split(",")
        for item in self.origin_book.get_items_of_type(ITEM_DOCUMENT):
            if self.only_filelist and (
                item.file_name not in self.only_filelist.split(",")
            ):
                continue
            if not self.only_filelist and (
                item.file_name in self.exclude_filelist.split(",")
            ):
                continue
            soup = bs(item.content, "html.parser")
            p_list = self.filter_nest_list(soup.findAll(trans_taglist), trans_taglist)
            for p in p_list:
                if not p.text or self._is_special_text(p.text):
                    continue
                yield p.get_text(strip=True)

    def _ensure_bilingual_styling(self, book, soup, item):
        """Attach the bilingual stylesheet to ``book`` and link it from this
        document (href computed relative to the document's own path)."""
        if self.translation_style or self.single_translate:
            # legacy inline-style mode / translation-only book: plain output,
            # no named classes and no stylesheet needed
            return
        if not any(i.file_name == BILINGUAL_CSS_FILE_NAME for i in book.get_items()):
            book.add_item(
                epub.EpubItem(
                    uid="bilingual-css",
                    file_name=BILINGUAL_CSS_FILE_NAME,
                    media_type="text/css",
                    content=BILINGUAL_CSS.encode("utf-8"),
                )
            )
        href = posixpath.relpath(
            BILINGUAL_CSS_FILE_NAME, posixpath.dirname(item.file_name or "")
        )
        if soup.find("link", attrs={"href": href}) is not None:
            return
        head = soup.find("head")
        if head is None:
            head = soup.new_tag("head")
            body = soup.find("body")
            if body is not None:
                body.insert_before(head)
            else:
                soup.insert(0, head)
        link = soup.new_tag("link", rel="stylesheet", type="text/css", href=href)
        head.append(link)

    def process_item(
        self,
        item,
        index,
        p_to_save_len,
        pbar,
        new_book,
        trans_taglist,
        fixstart=None,
        fixend=None,
    ):
        if self.only_filelist != "" and not item.file_name in self.only_filelist.split(
            ","
        ):
            return index
        elif self.only_filelist == "" and item.file_name in self.exclude_filelist.split(
            ","
        ):
            new_book.add_item(item)
            return index

        if not os.path.exists("log"):
            os.makedirs("log")

        soup = bs(item.content, "html.parser")
        p_list = soup.findAll(trans_taglist)

        p_list = self.filter_nest_list(p_list, trans_taglist)

        if self.retranslate:
            new_p_list = []

            if fixstart is None or fixend is None:
                return

            start_append = False
            for p in p_list:
                text = p.get_text()
                if fixstart in text or fixend in text or start_append:
                    start_append = True
                    new_p_list.append(p)
                if fixend in text:
                    p_list = new_p_list
                    break

        if self.allow_navigable_strings:
            p_list.extend(soup.findAll(text=True))

        send_num = self.accumulated_num
        if send_num > 1:
            with open("log/buglog.txt", "a") as f:
                print(f"------------- {item.file_name} -------------", file=f)

            print("------------------------------------------------------")
            print(f"dealing {item.file_name} ...")
            self.translate_paragraphs_acc(p_list, send_num)
        else:
            is_test_done = self.is_test and index >= self.test_num
            p_block = []
            block_len = 0
            skipped_already_translated = 0
            for p in p_list:
                if is_test_done:
                    break
                if not p.text or self._is_special_text(p.text):
                    pbar.update(1)
                    continue

                # Skip paragraphs that already have a translation inserted
                if self._is_already_translated(p):
                    skipped_already_translated += 1
                    pbar.update(1)
                    continue

                new_p = self._extract_paragraph(copy(p))
                if self.single_translate and self.block_size > 0:
                    p_len = num_tokens_from_text(new_p.text)
                    block_len += p_len
                    if block_len > self.block_size:
                        index = self._process_combined_paragraph(
                            p_block, index, p_to_save_len
                        )
                        p_block = [p]
                        block_len = p_len
                        print()
                    else:
                        p_block.append(p)
                else:
                    index = self._process_paragraph(p, new_p, index, p_to_save_len)
                    print()

                # pbar.update(delta) not pbar.update(index)?
                pbar.update(1)

                if self.is_test and index >= self.test_num:
                    break
            if skipped_already_translated > 0:
                print(f"[dim]Skipped {skipped_already_translated} already-translated paragraphs in {item.file_name}[/dim]")
            if self.single_translate and self.block_size > 0 and len(p_block) > 0:
                index = self._process_combined_paragraph(p_block, index, p_to_save_len)

        if soup:
            self._ensure_bilingual_styling(new_book, soup, item)
            item.content = soup.encode()
        new_book.add_item(item)

        return index

    def batch_init_then_wait(self):
        name, _ = os.path.splitext(self.epub_name)
        if self.batch_flag or self.batch_use_flag:
            self.translate_model.batch_init(name)
            if self.batch_use_flag:
                start_time = time.time()
                while not self.translate_model.is_completed_batch():
                    print("Batch translation is not completed yet")
                    time.sleep(2)
                    if time.time() - start_time > 300:  # 5 minutes
                        raise Exception("Batch translation timed out after 5 minutes")

    def make_bilingual_book(self):
        self.helper = EPUBBookLoaderHelper(
            self.translate_model,
            self.accumulated_num,
            self.translation_style,
            self.context_flag,
            self.translation_first,
        )
        if getattr(self, "glossary_flag", False):
            from book_maker.glossary import ensure_glossary

            terms = ensure_glossary(
                Path(self.epub_name),
                self.translate_model,
                self._iter_glossary_paragraph_texts(),
                refresh=getattr(self, "glossary_refresh", False),
            )
            self.translate_model.set_glossary(terms)
        self.batch_init_then_wait()
        new_book = self._make_new_book(self.origin_book)
        all_items = list(self.origin_book.get_items())
        trans_taglist = self.translate_tags.split(",")
        all_p_length = sum(
            (
                0
                if (
                    (i.get_type() != ITEM_DOCUMENT)
                    or (i.file_name in self.exclude_filelist.split(","))
                    or (
                        self.only_filelist
                        and i.file_name not in self.only_filelist.split(",")
                    )
                )
                else len(bs(i.content, "html.parser").findAll(trans_taglist))
            )
            for i in all_items
        )
        all_p_length += self.allow_navigable_strings * sum(
            (
                0
                if (
                    (i.get_type() != ITEM_DOCUMENT)
                    or (i.file_name in self.exclude_filelist.split(","))
                    or (
                        self.only_filelist
                        and i.file_name not in self.only_filelist.split(",")
                    )
                )
                else len(bs(i.content, "html.parser").findAll(text=True))
            )
            for i in all_items
        )
        pbar = tqdm(total=self.test_num) if self.is_test else tqdm(total=all_p_length)
        print()
        index = 0
        p_to_save_len = len(self.p_to_save)
        if p_to_save_len > 0:
            print(f"[info] Resuming from paragraph {p_to_save_len}/{all_p_length}")
        start_time = time.time()
        try:
            if self.retranslate:
                self.retranslate_book(
                    index, p_to_save_len, pbar, trans_taglist, self.retranslate
                )
                exit(0)
            # Add the things that don't need to be translated first, so that you can see the img after the interruption
            for item in self.origin_book.get_items():
                if item.get_type() != ITEM_DOCUMENT:
                    new_book.add_item(item)

            for item in self.origin_book.get_items_of_type(ITEM_DOCUMENT):
                index = self.process_item(
                    item, index, p_to_save_len, pbar, new_book, trans_taglist
                )

                if self.accumulated_num > 1:
                    name, _ = os.path.splitext(self.epub_name)
                    epub.write_epub(f"{name}_bilingual.epub", new_book, {})
            name, _ = os.path.splitext(self.epub_name)
            if self.batch_flag:
                self.translate_model.batch()
            else:
                output = Path(f"{name}_bilingual.epub")
                temporary = output.with_suffix(".epub.tmp")
                try:
                    writer = epub.EpubWriter(temporary, new_book, {})
                    writer.process()
                    writer.write()
                    temporary.replace(output)
                finally:
                    temporary.unlink(missing_ok=True)
            if self.accumulated_num == 1:
                pbar.close()

            # Print summary
            elapsed = time.time() - start_time
            stats = self.translate_model.get_stats() if hasattr(self.translate_model, 'get_stats') else {}
            print(f"\n[bold green]✓ Translation completed![/bold green]")
            print(f"  Total translated: {stats.get('total_translated', 'N/A')}")
            print(f"  Total failures: {stats.get('total_failures', 0)}")
            print(f"  Time elapsed: {elapsed/60:.1f} minutes")
            print(f"  Output: {name}_bilingual.epub")

        except KeyboardInterrupt:
            print(f"\n[yellow]Interrupted by user[/yellow]")
            if self.accumulated_num == 1:
                print(f"Progress saved. You can resume later with: --resume --book_name \"{self.epub_name}\"")
                self._save_progress()
                self._save_temp_book()
            sys.exit(0)
        except Exception as e:
            print(f"\n[red]Error: {e}[/red]")
            if self.accumulated_num == 1:
                print(f"Progress saved. You can resume later with: --resume --book_name \"{self.epub_name}\"")
                self._save_progress()
                self._save_temp_book()
            sys.exit(1)

    def load_state(self):
        try:
            with open(self.bin_path, "rb") as f:
                self.p_to_save = pickle.load(f)
        except Exception:
            raise Exception("can not load resume file")

    def _save_temp_book(self):
        """Save current progress as a bilingual epub. Uses cached original book for efficiency."""
        p_to_save_len = len(self.p_to_save)
        trans_taglist = self.translate_tags.split(",")
        index = 0

        # Use cached book if available, otherwise re-read (first call)
        if not hasattr(self, '_cached_origin_book'):
            try:
                self._cached_origin_book = epub.read_epub(self.epub_name)
            except Exception:
                self._cached_origin_book = self.origin_book

        new_temp_book = self._make_new_book(self._cached_origin_book)
        try:
            for item in self._cached_origin_book.get_items():
                if item.get_type() == ITEM_DOCUMENT:
                    soup = bs(item.content, "html.parser")
                    p_list = soup.findAll(trans_taglist)
                    if self.allow_navigable_strings:
                        p_list.extend(soup.findAll(text=True))
                    for p in p_list:
                        if not p.text or self._is_special_text(p.text):
                            continue
                        # The cached book may already hold insertions from an
                        # earlier temp save in this run: never re-insert on top
                        # of them, but the source paragraph still owns one
                        # p_to_save entry (its translation is already in the
                        # content), so advance the index to stay aligned with
                        # the progress file. An inserted translation paragraph
                        # owns no entry of its own.
                        if self._is_already_translated(p):
                            parent_classes = (
                                p.parent.get("class") or []
                                if getattr(p.parent, "get", None)
                                else []
                            )
                            if isinstance(parent_classes, str):
                                parent_classes = parent_classes.split()
                            if BILINGUAL_TRANSLATION_CLASS not in parent_classes:
                                index += 1
                            continue
                        if (
                            self.translation_style
                            and p.get("style") == self.translation_style
                        ):
                            # legacy layout: the translation paragraph itself
                            continue
                        if index < p_to_save_len:
                            self._insert_saved_translation(p, self.p_to_save[index])
                            index += 1
                        else:
                            break
                    if soup:
                        self._ensure_bilingual_styling(new_temp_book, soup, item)
                        item.content = soup.encode()
                new_temp_book.add_item(item)
            name, _ = os.path.splitext(self.epub_name)
            epub.write_epub(f"{name}_bilingual_temp.epub", new_temp_book, {})
        except Exception as e:
            print(f"[yellow]Warning: Could not save temp book: {e}[/yellow]")

    def _save_progress(self):
        checkpoint = Path(self.bin_path)
        temporary = checkpoint.with_suffix(".bin.tmp")
        try:
            with temporary.open("wb") as f:
                pickle.dump(self.p_to_save, f)
            temporary.replace(checkpoint)
        finally:
            temporary.unlink(missing_ok=True)
