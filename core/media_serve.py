"""Development media serving with RFC 7233 HTTP Range (206 Partial Content) support."""
from __future__ import annotations

import mimetypes
import os
import posixpath
import re
from typing import Iterator

from django.core.exceptions import SuspiciousFileOperation
from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from django.utils._os import safe_join
from django.utils.http import http_date

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CHUNK_SIZE = 64 * 1024


def _file_slice_iterator(fullpath: str, start: int, length: int) -> Iterator[bytes]:
    remaining = length
    with open(fullpath, "rb") as fh:
        fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def serve_media_with_range(request, path: str, document_root: str | None = None):
    if not document_root:
        raise Http404("Media root is not configured.")

    norm_path = posixpath.normpath(path).lstrip("/")
    if not norm_path or norm_path == "." or norm_path.startswith("../") or "/../" in norm_path:
        raise Http404("Invalid media path.")

    try:
        real_root = os.path.realpath(str(document_root))
        fullpath = safe_join(real_root, norm_path)
        real_full = os.path.realpath(fullpath)
        if os.path.commonpath([real_root, real_full]) != real_root:
            raise Http404("Invalid media path.")
        if not os.path.exists(real_full) or os.path.isdir(real_full):
            raise Http404("Media file not found.")
    except (SuspiciousFileOperation, ValueError, OSError) as exc:
        raise Http404("Invalid media path.") from exc

    fullpath = real_full
    statobj = os.stat(fullpath)
    file_size = statobj.st_size
    content_type, encoding = mimetypes.guess_type(fullpath)
    content_type = content_type or "application/octet-stream"
    last_modified = http_date(statobj.st_mtime)

    range_header = (request.META.get("HTTP_RANGE") or "").strip()
    if not range_header:
        if request.method == "HEAD":
            response = HttpResponse(content_type=content_type)
        else:
            response = FileResponse(open(fullpath, "rb"), content_type=content_type)
        response["Accept-Ranges"] = "bytes"
        response["Content-Length"] = str(file_size)
        response["Last-Modified"] = last_modified
        if encoding:
            response["Content-Encoding"] = encoding
        return response

    match = _RANGE_RE.match(range_header)
    if not match or file_size == 0:
        resp = HttpResponse(status=416)
        resp["Accept-Ranges"] = "bytes"
        resp["Content-Range"] = f"bytes */{file_size}"
        return resp

    start_str, end_str = match.groups()
    if start_str == "" and end_str == "":
        resp = HttpResponse(status=416)
        resp["Accept-Ranges"] = "bytes"
        resp["Content-Range"] = f"bytes */{file_size}"
        return resp

    if start_str == "":
        # Suffix range: bytes=-N
        suffix = int(end_str)
        if suffix <= 0:
            resp = HttpResponse(status=416)
            resp["Accept-Ranges"] = "bytes"
            resp["Content-Range"] = f"bytes */{file_size}"
            return resp
        start = max(0, file_size - suffix)
        end = file_size - 1
    else:
        start = int(start_str)
        end = int(end_str) if end_str != "" else file_size - 1
        if end >= file_size:
            end = file_size - 1

    if start < 0 or start > end or start >= file_size:
        resp = HttpResponse(status=416)
        resp["Accept-Ranges"] = "bytes"
        resp["Content-Range"] = f"bytes */{file_size}"
        return resp

    length = end - start + 1
    if request.method == "HEAD":
        response = HttpResponse(status=206, content_type=content_type)
    else:
        response = StreamingHttpResponse(
            _file_slice_iterator(fullpath, start, length),
            status=206,
            content_type=content_type,
        )
    response["Accept-Ranges"] = "bytes"
    response["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    response["Content-Length"] = str(length)
    response["Last-Modified"] = last_modified
    if encoding:
        response["Content-Encoding"] = encoding
    return response
