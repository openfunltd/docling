"""Resolve source bytes, render Office previews, and write portable outputs."""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import urlopen

from markdown_it import MarkdownIt
from models import Options, Sample

STYLE = "body{font:16px/1.75 system-ui;margin:20px;overflow-wrap:anywhere;color:#234236}table{border-collapse:collapse;width:100%;font-size:14px}td,th{border:1px solid #aaa;padding:7px;vertical-align:top}img{max-width:100%}pre{white-space:pre-wrap}"


def dump(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render_html(markdown: str) -> str:
    renderer = MarkdownIt("commonmark", {"html": True}).enable("table")
    return (
        '<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>'
        + STYLE
        + "</style><body>"
        + renderer.render(markdown)
        + "</body></html>"
    )


def write_markdown(path: Path, markdown: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")
    path.with_suffix(".html").write_text(render_html(markdown), encoding="utf-8")


def resolve_input(sample: Sample, options: Options, dest: Path) -> Path:
    relative = Path(sample.input)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Manifest input must stay under --input-root")
    source = options.input_root / relative
    expected = sample.archive_sha256 if sample.archive_member else sample.sha256
    if not source.is_file() and options.download:
        host = urlsplit(sample.download_url).hostname or ""
        if not host.endswith((".gov.tw", ".gov.taipei")):
            raise ValueError("Download URL must use an official government host")
        source.parent.mkdir(parents=True, exist_ok=True)
        with urlopen(sample.download_url, timeout=120) as response:
            final_host = urlsplit(response.url).hostname or ""
            if not final_host.endswith((".gov.tw", ".gov.taipei")):
                raise ValueError("Redirect left the official host scope")
            data = response.read()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Downloaded bytes differ from the manifest snapshot")
        source.write_bytes(data)
    if not source.is_file():
        raise FileNotFoundError(f"Missing source: {relative}")
    if sha256(source) != expected:
        raise ValueError(f"Source hash mismatch: {relative}")
    if sample.archive_member:
        with zipfile.ZipFile(source) as archive:
            data = archive.read(sample.archive_member)
        if hashlib.sha256(data).hexdigest() != sample.sha256:
            raise ValueError("ZIP member hash mismatch")
        member = dest / "input-member.pdf"
        member.write_bytes(data)
        return member
    return source


def office_environment(work: Path) -> dict[str, str]:
    env = os.environ.copy()
    if platform.system() != "Darwin":
        return env
    # The headless macOS build needs an explicit fontconfig search path.
    # The generated config is local to this process; no user setting is changed.
    folders = [
        Path("/System/Library/Fonts"),
        Path("/System/Library/Fonts/Supplemental"),
        Path("/Library/Fonts"),
        Path.home() / "Library/Fonts",
    ]
    import html  # Conditional macOS configuration, not part of the parser.

    config = work / "fonts.conf"
    content = '<?xml version="1.0"?><fontconfig>'
    content += "".join(
        "<dir>" + html.escape(str(p)) + "</dir>" for p in folders if p.is_dir()
    )
    content += (
        "<cachedir>"
        + html.escape(str(work / "font-cache"))
        + "</cachedir></fontconfig>"
    )
    config.write_text(content, encoding="utf-8")
    env["FONTCONFIG_FILE"] = str(config)
    return env


def office_convert(source: Path, target: Path, kind: str, executable: str) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    program = shutil.which(executable)
    if program is None:
        raise FileNotFoundError(
            "LibreOffice is required: set --soffice or install soffice"
        )
    suffix = "docx" if kind == "docx" else "pdf"
    filter_name = (
        "docx:Office Open XML Text"
        if kind == "docx"
        else 'pdf:writer_pdf_Export:{"PageRange":{"type":"string","value":"1"}}'
    )
    with TemporaryDirectory(prefix="office-", dir=target) as tmp:
        work = Path(tmp)
        command = [
            program,
            "-env:UserInstallation=" + (work / "profile").as_uri(),
            "--headless",
            "--convert-to",
            filter_name,
            "--outdir",
            str(target),
            str(source),
        ]
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
            env=office_environment(work),
        )
        produced = target / (source.stem + "." + suffix)
        if result.returncode != 0 or not produced.is_file():
            raise RuntimeError(
                "LibreOffice failed: " + result.stderr[-500:] + result.stdout[-500:]
            )
    return produced
