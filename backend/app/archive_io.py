"""Private, reproducible gzip files for local migrations. Pins must come from a trusted export."""
from __future__ import annotations

import csv
import gzip
from hashlib import sha256
from hmac import compare_digest
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def pack(content: dict, limit: int) -> bytes:
    raw = json.dumps(content, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > limit:
        raise ValueError("归档超过大小限制")
    return gzip.compress(raw, compresslevel=9, mtime=0)


def write_exclusive(path: Path, payload: bytes) -> None:
    # Publish as one filesystem operation. A prior export must never be replaced.
    with NamedTemporaryFile(dir=path.parent) as temp:
        temp.write(payload)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path)


def write_csv(path: Path, rows: list) -> None:
    contents = StringIO(newline="")
    csv.writer(contents).writerows(rows)
    write_exclusive(path, contents.getvalue().encode("utf-8-sig"))


def load_archive(path: Path, expected: str | None, *, require_pin: bool, limit: int) -> tuple[bytes, dict]:
    if require_pin and not expected:
        raise ValueError("导入时必须指定可信来源提供的 --sha256")
    with path.open("rb") as f:
        payload = f.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("压缩包超过大小限制")
    if expected is not None and not compare_digest(sha256(payload).hexdigest(), expected.lower()):
        raise ValueError("文件摘要不匹配")
    with gzip.GzipFile(fileobj=BytesIO(payload)) as archive:
        raw = archive.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("解压后超过大小限制")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("归档格式错误")
    return payload, data
