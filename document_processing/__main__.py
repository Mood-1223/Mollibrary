"""``python -m document_processing`` → same CLI as ``python make_ebook.py``.

Keep this file three lines of logic: the entry point must stay trivial so the
WebUI subprocess and the CLI share one code path (DESIGN §5.2).
"""

from document_processing.cli import main

if __name__ == "__main__":
    main()
