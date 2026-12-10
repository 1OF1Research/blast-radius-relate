#!/usr/bin/env python3
"""Measured scale run on real code this project did not ship.

Copies the running interpreter's own CPython standard-library
``asyncio`` package (static AST ingest only -- none of it is imported
or run) into a temporary directory, ingests it whole into a temporary
Relate store, and asks for the blast radius of
``base_events._run_once``, whose chain can be checked by hand in
``asyncio/base_events.py``: ``run_forever`` calls ``self._run_once()``
and ``run_until_complete`` calls ``self.run_forever()``.

Run: .venv/bin/python scale_check.py

Counts are specific to the interpreter version printed in the result;
timings are specific to the machine. The shipped sample store is not
touched.
"""
import json
import platform
import shutil
import sysconfig
import tempfile
import time
from pathlib import Path

from blast import blast_radius, ingest


def main():
    src = Path(sysconfig.get_path("stdlib")) / "asyncio"
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "asyncio"
        shutil.copytree(src, root,
                        ignore=shutil.ignore_patterns("__pycache__"))
        lines = sum(len(p.read_text(errors="ignore").splitlines())
                    for p in root.rglob("*.py"))
        store = Path(td) / "scale.relate"
        start = time.perf_counter()
        stats = ingest(root, store)
        ingest_seconds = round(time.perf_counter() - start, 3)
        start = time.perf_counter()
        answer = blast_radius(store, "base_events._run_once")
        query_seconds = round(time.perf_counter() - start, 3)
    print(json.dumps({
        "package": "CPython standard library asyncio",
        "python": platform.python_version(),
        "source_lines": lines,
        "ingest": stats,
        "ingest_seconds": ingest_seconds,
        "query_seconds": query_seconds,
        "ask_base_events._run_once": answer,
    }, indent=2))


if __name__ == "__main__":
    main()
