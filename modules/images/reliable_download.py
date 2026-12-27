"""Download verified image bytes with bounded retries and an explicit result."""
from __future__ import annotations

import re
import tempfile
import time
from contextlib import suppress
from io import BytesIO
from pathlib import Path

from PIL import Image

from core.errors import JobCancelled


def valid_image(path: Path) -> bool:
    try:
        with Image.open(path) as img:
            img.load()
        return True
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


def _save_image(data: bytes, dest: Path, cancel_checker, pause) -> None:
    # Windows sync/indexing software can briefly lock a file during replace.
    # Retry the local operation with the same verified bytes and resolution.
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
        for attempt in range(4):
            if cancel_checker:
                cancel_checker()
            try:
                temp.replace(dest)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                pause(.1 * (2 ** attempt))
    finally:
        if temp is not None:
            with suppress(OSError):
                temp.unlink(missing_ok=True)


def fetch_image(session, url: str, dest: Path, *, cancel_checker=None, pause=time.sleep) -> dict:
    result = dict(url=url, local_path="", ok=False, attempts=[], error="")
    try:
        # Resolve only after the directory exists. A concurrent mkdir during
        # Windows path resolution can otherwise leak a device-path prefix.
        dest.parent.mkdir(parents=True, exist_ok=True)
        result["local_path"] = str(dest.resolve())
    except OSError as err:
        result["error"] = f"图片目录不可用：{type(err).__name__}"
        return result
    if dest.is_file() and valid_image(dest):
        result.update(ok=True, cached=True)
        return result
    variants = [url, url, url]
    # Same asset and CDN, different resolution; signed URLs must stay untouched.
    if "?" not in url and re.match(r"https://[^/]+\.sinaimg\.cn/", url):
        large = re.sub(r"/(?:orj\d+|mw\d+|bmiddle|thumb\d+)/", "/large/", url)
        if large != url:
            variants.append(large)
        elif "/large/" in url:
            variants.extend([url.replace("/large/", "/mw2000/"), url.replace("/large/", "/orj1080/")])
    for index, candidate in enumerate(variants):
        if cancel_checker:
            cancel_checker()
        if index:
            pause(min(.5 * index, 1.5))
            if cancel_checker:
                cancel_checker()
        try:
            response = session.get(candidate, timeout=(10, 30))
            if response.status_code != 200:
                error = f"HTTP {response.status_code}"
            else:
                data = response.content
                try:
                    with Image.open(BytesIO(data)) as img:
                        img.load()
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                    error = "响应不是完整的可解码图片"
                else:
                    try:
                        _save_image(data, dest, cancel_checker, pause)
                    except OSError as err:
                        error = f"图片保存失败：{type(err).__name__}"
                        result["attempts"].append(dict(url=candidate, error=error))
                        result.update(error=error, local_path="")
                        return result
                    result["attempts"].append(dict(url=candidate, status="saved"))
                    result.update(ok=True, download_url=candidate, error="")
                    return result
        except JobCancelled:
            raise
        except Exception as err:
            # Do not log request headers/cookies or arbitrary response bodies.
            error = type(err).__name__
        result["attempts"].append(dict(url=candidate, error=error))
        result["error"] = error
    result["local_path"] = ""
    return result
