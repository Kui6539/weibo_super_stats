"""Publish a portable ZIP alongside one completed export directory."""
from __future__ import annotations

import html
import os
import re
import shutil
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, unquote, urlsplit
from urllib.request import url2pathname
from zipfile import ZIP_DEFLATED, BadZipFile, LargeZipFile, ZipFile, ZipInfo

from modules.weibo_emoticons import DEFAULT_EMOTICON_CACHE_DIR

_MARKER = b"weibo_super_stats/export-v1"
_TEXT = {".html", ".json", ".md", ".txt", ".csv"}
_IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
_PREVIEW_IMG = re.compile(r'(<img class="(weibo-emoticon|post-image|comment-image)" src=")([^"]+)"')


def archive_destination(run_dir: Path) -> Path:
    """Re-use only our own ZIP. Never replace a manually created backup."""
    root = run_dir.resolve()
    index = 0
    while True:
        suffix = "" if index == 0 else "_自动导出" if index == 1 else f"_自动导出_{index}"
        path = root.with_name(f"{root.name}{suffix}.zip")
        if not os.path.lexists(path):
            return path
        if not path.is_symlink() and path.is_file():
            with suppress(OSError, BadZipFile):
                with ZipFile(path) as previous:
                    if previous.comment == _MARKER:
                        return path
        index += 1


def _local(path: Path, base: Path) -> bool:
    # On Windows resolve also follows directory junctions. Never follow one
    # into unrelated folders, including a linked subdirectory of images/.
    return path.is_relative_to(base) and path.resolve() == path and not path.is_symlink()


def _assets(folder: Path, suffixes: set[str]) -> Iterable[Path]:
    # Use the file type already returned by the directory scan. Resolving each
    # small comment JSON independently is expensive on synced Windows drives.
    with os.scandir(folder) as entries:
        for entry in sorted(entries, key=lambda item: item.name):
            if entry.name.startswith((".", "~$")) or entry.is_symlink():
                continue
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                if _local(path, folder):
                    yield from _assets(path, suffixes)
            elif path.suffix.lower() in suffixes and entry.is_file(follow_symlinks=False):
                yield path


def _add_file(package: ZipFile, path: Path, name: str) -> None:
    if path.suffix.lower() in _TEXT:
        package.write(path, name, compress_type=ZIP_DEFLATED)
        return
    # JPEGs and Office files are already compressed. Stream in larger blocks
    # than ZipFile.write's 8 KiB buffer, without loading a whole book in RAM.
    info = ZipInfo.from_file(path, name, strict_timestamps=False)
    with path.open("rb") as source, package.open(info, "w") as output:
        shutil.copyfileobj(source, output, length=1024 * 1024)


def _portable_preview(preview: Path, extra: dict[str, Path], birthday_images: Path | None) -> str:
    """Only the archived HTML needs local copies of its out-of-folder assets."""
    def replace(match: re.Match) -> str:
        prefix, kind, raw = match.groups()
        if kind != "weibo-emoticon" and birthday_images is None:
            return match.group()
        url = urlsplit(html.unescape(raw))
        if url.netloc or url.scheme not in ("", "file"):
            return match.group()
        value = url2pathname(url.path) if url.scheme else unquote(url.path)
        source = Path(os.path.abspath(preview.parent / value))
        if kind == "weibo-emoticon":
            # An extracted ZIP can itself be re-exported with only the text
            # selected. Its existing preview already uses local emoticons.
            folder = "emoticons"
            local = preview.parent / folder
            base = local if source.is_relative_to(local) else DEFAULT_EMOTICON_CACHE_DIR
        else:
            base, folder = birthday_images, "images"
        if base is None or source.suffix.lower() not in _IMAGES or not _local(source, base) or not source.is_file():
            return match.group()
        relative = (Path(folder) / source.relative_to(base)).as_posix()
        extra[relative] = source
        return prefix + quote(relative, safe="/") + '"'

    return _PREVIEW_IMG.sub(replace, preview.read_text(encoding="utf-8"))


def _write_zip(package: ZipFile, root: Path, members: Iterable[str | Path], birthday_images: Path | None) -> None:
    package.comment = _MARKER
    package.write(root, root.name)
    for rel in sorted({Path(name) for name in members if name}):
        if rel.anchor or ".." in rel.parts or rel.name.startswith((".", "~$")):
            continue
        path = root / rel
        if not _local(path, root) or not path.exists():
            continue
        arcname = (Path(root.name) / rel).as_posix()
        if rel in (Path("images"), Path("cache")) and path.is_dir():
            package.write(path, arcname)
            for asset in _assets(path, _IMAGES if rel.name == "images" else {".json"}):
                _add_file(package, asset, asset.relative_to(root.parent).as_posix())
        elif path.is_file() and path.name == "preview.html":
            extra: dict[str, Path] = {}
            portable = _portable_preview(path, extra, birthday_images)
            package.writestr(arcname, portable, compress_type=ZIP_DEFLATED)
            for name, source in extra.items():
                _add_file(package, source, (Path(arcname).parent / name).as_posix())
        elif path.is_file() and path.suffix.lower() in _TEXT | _IMAGES | {".docx", ".xlsx"}:
            _add_file(package, path, arcname)


def export_zip(
    run_dir: Path,
    members: Iterable[str | Path],
    warnings: list[str],
    *,
    destination: Path | None = None,
    birthday_images: Path | None = None,
) -> Path | None:
    """Do not make an otherwise usable report fail if the ZIP cannot be written."""
    tmp = None
    try:
        root = run_dir.resolve()
        target = destination or archive_destination(root)
        with NamedTemporaryFile(dir=root.parent, prefix=".weibo-", suffix=".tmp", delete=False) as stream:
            tmp = Path(stream.name)
            with ZipFile(stream, "w", compresslevel=1, strict_timestamps=False) as package:
                _write_zip(package, root, members, birthday_images)
        tmp.replace(target)
        return target
    except (OSError, BadZipFile, LargeZipFile, ValueError, RuntimeError) as err:
        warnings.append(f"原文件已保存，本次 ZIP 未生成或未更新。请检查磁盘空间、写入权限及文件占用情况。{type(err).__name__}")
        return None
    finally:
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)
