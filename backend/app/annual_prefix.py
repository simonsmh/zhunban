"""Generate a digest-pinned, optional set of completed ETF windows for first startup."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path

from app.archive_io import load_archive, write_exclusive
from app.engine.annual import research_report
from app.engine.forward import definition_hash
from app.engine.risk_model import RESEARCH_HASH
from app.services.research_cache import _source_version

# Frozen original report before the incremental path existed. Do not update
# automatically. A changed reference requires comparison with the prior ledger.
REFERENCE = "92ca85c32a4e66d1d41cc409cd885bcd3e0c36e102460de22a844b72d303d19d"


def build(archive: Path) -> bytes:
    _, snapshot = load_archive(archive, RESEARCH_HASH, require_pin=True, limit=8 * 1024 * 1024)
    data = snapshot["datasets"]
    if definition_hash() != data["research.forward.v2"]["definition"]:
        raise ValueError("冻结登记规则不匹配")
    # Bypass both caches: every historical account must be replayed in full.
    report = research_report(data["research.raw.v2"])
    canonical = json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if sha256(canonical).hexdigest() != REFERENCE:
        raise ValueError("完整回放与原已核对报告有差异，暂停生成")
    fragment = {key: report[key] for key in ("as_of", "hash", "entries")}
    fragment.update(allocation={"choices": report["allocation"]["choices"]}, source=_source_version())
    return (json.dumps(fragment, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = build(args.archive)
    write_exclusive(args.output, payload)
    print(sha256(payload).hexdigest())


if __name__ == "__main__":
    main()
