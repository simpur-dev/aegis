# /// script
# requires-python = ">=3.11"
# dependencies = ["pypdfium2==5.14.0", "Pillow>=10"]
# ///
"""Build a local, version-bound literature index. No network or production database access."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import pypdfium2 as pdf

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend/src"))
from aegis.agents.hazards.literature_catalog import DOCUMENTS, PASSAGES  # noqa: E402

RECEIPT = ROOT / "data/intake/20261229/manifest.json"
TARGET = ROOT / "backend/data/research_v1/literature.sqlite"


def execute(args: list[str | Path]) -> None:
    subprocess.run(args, check=True, timeout=240, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def extract(key: str, path: Path, temp: Path) -> list[str]:
    if path.suffix == ".doc":
        office = shutil.which("soffice.com") or shutil.which("soffice")
        if not office:
            raise RuntimeError("缺少 LibreOffice，请将 soffice 加入 PATH")
        # Use a private profile so conversion cannot attach to an open Writer session.
        execute(
            [
                office,
                "-env:UserInstallation=" + (temp / "profile").as_uri(),
                "--headless",
                "--norestore",
                "--convert-to",
                "pdf:writer_pdf_Export",
                "--outdir",
                temp,
                path,
            ]
        )
        path = path.with_suffix(".pdf")
    pages = []
    with pdf.PdfDocument(path) as doc:
        for number in range(1, len(doc) + 1):
            with closing(doc[number - 1]) as page:
                if key == "lake_outburst":
                    # The legacy embedded font has no usable Unicode mapping.
                    with closing(page.render(scale=3)) as bitmap:
                        bitmap.to_pil().save(temp / f"page-{number:02}.png")
                else:
                    with closing(page.get_textpage()) as text:
                        pages.append(text.get_text_bounded())
        if key == "lake_outburst":
            execute(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    Path(__file__).with_name("ocr_research_pages.ps1"),
                    "-Directory",
                    temp,
                ]
            )
            pages = [(temp / f"page-{n:02}.txt").read_text("utf-8-sig") for n in range(1, len(doc) + 1)]
    return ["".join(page.split()) for page in pages]


def build() -> None:
    manifest = RECEIPT.read_bytes()
    version = hashlib.sha256(manifest).hexdigest()
    receipt = json.loads(manifest)
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TARGET.parent) as folder:
        temp = Path(folder)
        staging = temp / TARGET.name
        with closing(sqlite3.connect(staging)) as db, db:
            db.executescript("""
                CREATE TABLE documents(id TEXT PRIMARY KEY, version TEXT, file TEXT, sha256 TEXT);
                CREATE TABLE pages(document TEXT, page INTEGER, content TEXT NOT NULL, PRIMARY KEY(document,page));
            """)
            for key, source in DOCUMENTS.items():
                original = RECEIPT.parent / "originals" / source.filename
                name = original.relative_to(ROOT).as_posix()
                for group in ("originals", "members"):
                    if not any(f["path"] == name and f["sha256"] == source.sha256 for f in receipt[group]):
                        raise ValueError(f"文献与导入清单不符 {name}")
                copy = temp / (key + original.suffix)
                shutil.copyfile(original, copy)
                with copy.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != source.sha256:
                        raise ValueError(f"文献版本已变化 {name}")
                pages = extract(key, copy, temp)
                passages = [p for p in PASSAGES if p.document == key]
                for passage in passages:
                    passage.extract(pages[passage.page - 1])
                db.execute("INSERT INTO documents VALUES (?,?,?,?)", (key, version, name, source.sha256))
                db.executemany("INSERT INTO pages VALUES (?,?,?)", ((key, i, text) for i, text in enumerate(pages, 1)))
                print(f"{source.title} · {len(pages)} 页 · 已核对 {len(passages)} 段", flush=True)
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",) or RECEIPT.read_bytes() != manifest:
                raise ValueError("索引完整性或资料版本校验失败")
        staging.replace(TARGET)
    print(f"已发布 {TARGET.name} · {version}")


if __name__ == "__main__":
    build()
