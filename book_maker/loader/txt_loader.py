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


class TXTBookLoader(BaseBookLoader):
    def __init__(
        self,
        txt_name,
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
        self.txt_name = txt_name
        self.translate_model = model(
            key,
            language,
            api_base=model_api_base,
            temperature=temperature,
            translation_profile=translation_profile,
            source_language=source_language,
            **prompt_config_to_kwargs(prompt_config),
        )
        self.is_test = is_test
        self.p_to_save = []
        self.bilingual_result = []
        self.bilingual_temp_result = []
        self.test_num = test_num
        self.batch_size = 10
        self.single_translate = single_translate
        self.translation_first = translation_first
        # glossary prescan switches, set by cli.py after construction
        self.glossary_flag = False
        self.glossary_refresh = False

        try:
            with open(f"{txt_name}", encoding="utf-8") as f:
                self.origin_book = f.read().splitlines()

        except Exception as e:
            raise Exception("can not load file") from e

        self.resume = resume
        self.bin_path = str(bin_path_for(txt_name))
        if self.resume:
            self.load_state()

    @staticmethod
    def _is_special_text(text):
        return text.isdigit() or text.isspace() or len(text) == 0

    def _make_new_book(self, book):
        pass

    def make_bilingual_book(self):
        if getattr(self, "glossary_flag", False):
            from book_maker.glossary import ensure_glossary

            paragraphs = [
                line.strip()
                for line in self.origin_book
                if line.strip() and not self._is_special_text(line.strip())
            ]
            self.translate_model.set_glossary(
                ensure_glossary(
                    Path(self.txt_name),
                    self.translate_model,
                    paragraphs,
                    refresh=getattr(self, "glossary_refresh", False),
                )
            )

        index = 0
        p_to_save_len = len(self.p_to_save)

        try:
            sliced_list = [
                self.origin_book[i : i + self.batch_size]
                for i in range(0, len(self.origin_book), self.batch_size)
            ]
            for i in sliced_list:
                # fix the format thanks https://github.com/tudoujunha
                batch_text = "\n".join(i)
                if self._is_special_text(batch_text):
                    continue
                if not self.resume or index >= p_to_save_len:
                    try:
                        temp = self.translate_model.translate(batch_text)
                    except Exception as e:
                        _safe_print(e)
                        raise Exception("Something is wrong when translate") from e
                    if not isinstance(temp, str) or not temp.strip():
                        # 服务/网络故障导致空译文：绝不写入检查点（宁可中断续译）
                        raise ServiceUnavailableError(
                            f"batch {index // self.batch_size + 1} received empty translation"
                        )
                    self.p_to_save.append(temp)
                    if not self.is_test:
                        self._save_progress()
                else:
                    # resume: fetch the already-translated batch back so the
                    # final book contains the WHOLE text (previously resumed
                    # batches were skipped entirely and the output only held
                    # the second half). Special batches `continue` before
                    # `index +=` and p_to_save only stores non-special
                    # batches, so this mapping is exact.
                    temp = self.p_to_save[index // self.batch_size]
                if self.single_translate:
                    self.bilingual_result.append(temp)
                elif self.translation_first:
                    self.bilingual_result.append(temp)
                    self.bilingual_result.append(batch_text)
                else:
                    self.bilingual_result.append(batch_text)
                    self.bilingual_result.append(temp)
                index += self.batch_size
                if self.is_test and index > self.test_num:
                    break

            self.save_file(
                f"{Path(self.txt_name).parent}/{Path(self.txt_name).stem}_bilingual.txt",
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
        index = 0
        sliced_list = [
            self.origin_book[i : i + self.batch_size]
            for i in range(0, len(self.origin_book), self.batch_size)
        ]

        for i in range(len(sliced_list)):
            batch_text = "".join(sliced_list[i])
            if self._is_special_text(batch_text):
                self.bilingual_temp_result.append(batch_text)
                continue
            if index < len(self.p_to_save):
                temp = self.p_to_save[index]
                if self.single_translate:
                    self.bilingual_temp_result.append(temp)
                elif self.translation_first:
                    self.bilingual_temp_result.append(temp)
                    self.bilingual_temp_result.append(batch_text)
                else:
                    self.bilingual_temp_result.append(batch_text)
                    self.bilingual_temp_result.append(temp)
            else:
                self.bilingual_temp_result.append(batch_text)
            index += 1

        self.save_file(
            f"{Path(self.txt_name).parent}/{Path(self.txt_name).stem}_bilingual_temp.txt",
            self.bilingual_temp_result,
        )

    def _save_progress(self):
        try:
            atomic_write_text(Path(self.bin_path), "\n".join(self.p_to_save))
        except Exception as e:
            raise Exception("can not save resume file") from e

    def load_state(self):
        try:
            with open(self.bin_path, encoding="utf-8") as f:
                self.p_to_save = f.read().splitlines()
        except Exception as e:
            raise Exception("can not load resume file") from e

    def save_file(self, book_path, content):
        try:
            with open(book_path, "w", encoding="utf-8") as f:
                f.write("\n".join(content))
        except:
            raise Exception("can not save file")
