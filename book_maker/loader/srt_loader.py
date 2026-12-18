"""
inspired by: https://github.com/jesselau76/srt-gpt-translator, MIT License
"""

import re
import sys
from pathlib import Path

from book_maker.book_paths import bin_path_for
from book_maker.checkpoint import atomic_write_text
from book_maker.errors import SERVICE_UNAVAILABLE_MARK, ServiceUnavailableError
from book_maker.utils import prompt_config_to_kwargs

from .base_loader import BaseBookLoader


def _safe_print(*args, **kwargs):
    """stdout 管道断裂时静默放弃打印，绝不中断检查点保存等收尾工作。"""
    try:
        print(*args, **kwargs)
    except (BrokenPipeError, OSError, ValueError):
        pass


class SRTBookLoader(BaseBookLoader):
    def __init__(
        self,
        srt_name,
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
        translation_first=False,
        translation_profile="standard",
        max_segment_chars=320,
        source_language=None,
    ) -> None:
        self.srt_name = srt_name
        self.translate_model = model(
            key,
            language,
            api_base=model_api_base,
            temperature=temperature,
            translation_profile=translation_profile,
            source_language=source_language,
            **prompt_config_to_kwargs(
                {
                    "system": "You are a srt subtitle file translator.",
                    "user": "Translate the following subtitle text into {language}, but keep the subtitle number and timeline and newlines unchanged: \n{text}",
                }
            ),
        )
        self.is_test = is_test
        self.p_to_save = []
        self.bilingual_result = []
        self.bilingual_temp_result = []
        self.test_num = test_num
        self.accumulated_num = 1
        self.blocks = []
        self.single_translate = single_translate
        self.translation_first = translation_first
        # glossary prescan switches, set by cli.py after construction
        self.glossary_flag = False
        self.glossary_refresh = False

        self.resume = resume
        self.bin_path = str(bin_path_for(srt_name))
        if self.resume:
            self.load_state()

    def _make_new_book(self, book):
        pass

    @staticmethod
    def _parse_srt(srt_text):
        blocks = re.split(r"\n\s*\n", srt_text)

        final_blocks = []
        new_block = {}
        for i in range(0, len(blocks)):
            block = blocks[i]
            if block.strip() == "":
                continue

            lines = block.strip().splitlines()
            new_block["number"] = lines[0].strip()
            timestamp = lines[1].strip()
            new_block["time"] = timestamp
            text = "\n".join(lines[2:]).strip()
            new_block["text"] = text
            final_blocks.append(new_block)
            new_block = {}

        return final_blocks

    def _get_block_text(self, block):
        return f"{block['number']}\n{block['time']}\n{block['text']}"

    def _get_block_except_text(self, block):
        return f"{block['number']}\n{block['time']}"

    def _get_block_bilingual(self, block, text):
        """Assemble one SRT cue according to the output-order switches.

        The cue number and timeline are always the first two lines so the
        result stays a valid SRT block in every mode.
        """
        if self.single_translate:
            return f"{self._get_block_except_text(block)}\n{text}"
        if self.translation_first:
            return f"{self._get_block_except_text(block)}\n{text}\n{block['text']}"
        return f"{self._get_block_text(block)}\n{text}"

    def _concat_blocks(self, sliced_text: str, text: str):
        return f"{sliced_text}\n\n{text}" if sliced_text else text

    def _get_block_translate(self, block):
        return f"{block['number']}\n{block['text']}"

    def _get_block_from(self, text):
        text = text.strip()
        if not text:
            return {}

        block = text.splitlines()
        if len(block) < 2:
            return {"number": block[0], "text": ""}

        return {"number": block[0], "text": "\n".join(block[1:])}

    def _get_blocks_from(self, translate: str):
        if not translate:
            return []

        blocks = []
        blocks_text = translate.strip().split("\n\n")
        for text in blocks_text:
            blocks.append(self._get_block_from(text))

        return blocks

    def _check_blocks(self, translate_blocks, origin_blocks):
        """
        Check if the translated blocks match the original text, with only a simple check of the beginning numbers.
        """
        if len(translate_blocks) != len(origin_blocks):
            return False

        for t in zip(translate_blocks, origin_blocks):
            i = 0
            try:
                i = int(t[0].get("number", 0))
            except ValueError:
                m = re.search(r"\s*\d+", t[0].get("number"))
                if m:
                    i = int(m.group())

            j = int(t[1].get("number", -1))
            if i != j:
                print(f"check failed: {i}!={j}")
                return False

        return True

    def _get_sliced_list(self):
        sliced_list = []
        sliced_text = ""
        begin_index = 0
        for i, block in enumerate(self.blocks):
            text = self._get_block_translate(block)
            if not text:
                continue

            if len(sliced_text + text) < self.accumulated_num:
                sliced_text = self._concat_blocks(sliced_text, text)
            else:
                if sliced_text:
                    sliced_list.append((begin_index, i, sliced_text))
                sliced_text = text
                begin_index = i

        sliced_list.append((begin_index, len(self.blocks), sliced_text))
        return sliced_list

    def make_bilingual_book(self):
        if self.accumulated_num > 512:
            print(f"{self.accumulated_num} is too large, shrink it to 512.")
            self.accumulated_num = 512

        try:
            with open(f"{self.srt_name}", encoding="utf-8") as f:
                self.blocks = self._parse_srt(f.read())
        except Exception as e:
            raise Exception("can not load file") from e

        if getattr(self, "glossary_flag", False):
            from book_maker.glossary import ensure_glossary

            paragraphs = [
                block["text"]
                for block in self.blocks
                if block.get("text", "").strip()
            ]
            self.translate_model.set_glossary(
                ensure_glossary(
                    Path(self.srt_name),
                    self.translate_model,
                    paragraphs,
                    refresh=getattr(self, "glossary_refresh", False),
                )
            )

        index = 0
        p_to_save_len = len(self.p_to_save)

        try:
            sliced_list = self._get_sliced_list()

            for sliced in sliced_list:
                begin, end, text = sliced

                if not self.resume or index + (end - begin) > p_to_save_len:
                    if index < p_to_save_len:
                        self.p_to_save = self.p_to_save[:index]

                    try:
                        temp = self.translate_model.translate(text)
                    except Exception as e:
                        _safe_print(e)
                        raise Exception("Something is wrong when translate") from e
                    if not isinstance(temp, str) or not temp.strip():
                        # 服务/网络故障导致空译文：绝不写入检查点（宁可中断续译）
                        raise ServiceUnavailableError(
                            f"subtitle blocks {begin + 1}-{end} received empty translation"
                        )

                    translated_blocks = self._get_blocks_from(temp)

                    if self.accumulated_num > 1:
                        if not self._check_blocks(
                            translated_blocks, self.blocks[begin:end]
                        ):
                            translated_blocks = []
                            # try to translate one by one, so don't accumulate too much
                            _safe_print(
                                f"retry it one by one:  {self.blocks[begin]['number']} - {self.blocks[end - 1]['number']}"
                            )
                            for block in self.blocks[begin:end]:
                                try:
                                    temp = self.translate_model.translate(
                                        self._get_block_translate(block)
                                    )
                                except Exception as e:
                                    _safe_print(e)
                                    raise Exception(
                                        "Something is wrong when translate"
                                    ) from e
                                if not isinstance(temp, str) or not temp.strip():
                                    raise ServiceUnavailableError(
                                        f"subtitle block {block.get('number')} received empty translation"
                                    )
                                translated_blocks.append(self._get_block_from(temp))

                            if not self._check_blocks(
                                translated_blocks, self.blocks[begin:end]
                            ):
                                raise Exception(
                                    f"retry failed, adjust the srt manually."
                                )

                    for i, block in enumerate(translated_blocks):
                        text = block.get("text", "")
                        self.p_to_save.append(text)
                        self.bilingual_result.append(
                            self._get_block_bilingual(self.blocks[begin + i], text)
                        )
                    if not self.is_test and self.p_to_save:
                        self._save_progress()
                else:
                    for i, block in enumerate(self.blocks[begin:end]):
                        text = self.p_to_save[begin + i]
                        self.bilingual_result.append(
                            self._get_block_bilingual(self.blocks[begin + i], text)
                        )

                index += end - begin
                if self.is_test and index > self.test_num:
                    break

            self.save_file(
                f"{Path(self.srt_name).parent}/{Path(self.srt_name).stem}_bilingual.srt",
                self.bilingual_result,
            )

        except (KeyboardInterrupt, Exception) as e:
            # 先落盘检查点，再打印：stdout 管道断裂时绝不能丢进度
            try:
                self._save_progress()
                self._save_temp_book()
            except Exception as save_err:
                _safe_print(f"[red]Warning: Failed to save progress cleanly: {save_err}[/red]")
            if isinstance(e, ServiceUnavailableError):
                _safe_print(
                    f"[red]Error: 翻译服务不可用（进度已保存，服务恢复后可续译）："
                    f"{str(e).replace(SERVICE_UNAVAILABLE_MARK, '')}[/red]"
                )
            elif isinstance(e, KeyboardInterrupt):
                _safe_print("[yellow]Interrupted by user[/yellow]")
                _safe_print("you can resume it next time")
            else:
                _safe_print(e)
                _safe_print("you can resume it next time")
            sys.exit(0 if isinstance(e, KeyboardInterrupt) else 1)

    def _save_temp_book(self):
        for i, block in enumerate(self.blocks):
            if i < len(self.p_to_save):
                text = self.p_to_save[i]
                self.bilingual_temp_result.append(self._get_block_bilingual(block, text))
            else:
                self.bilingual_temp_result.append(f"{self._get_block_text(block)}\n")

        self.save_file(
            f"{Path(self.srt_name).parent}/{Path(self.srt_name).stem}_bilingual_temp.srt",
            self.bilingual_temp_result,
        )

    def _save_progress(self):
        try:
            atomic_write_text(Path(self.bin_path), "===".join(self.p_to_save))
        except Exception as e:
            raise Exception("can not save resume file") from e

    def load_state(self):
        try:
            with open(self.bin_path, encoding="utf-8") as f:
                text = f.read()
                if text:
                    self.p_to_save = text.split("===")
                else:
                    self.p_to_save = []

        except Exception as e:
            raise Exception("can not load resume file") from e

    def save_file(self, book_path, content):
        try:
            with open(book_path, "w", encoding="utf-8") as f:
                f.write("\n\n".join(content))
        except:
            raise Exception("can not save file")
