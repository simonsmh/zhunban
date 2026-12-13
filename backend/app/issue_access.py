"""Issue a local high-entropy access token without printing it. Store only its hash on the server."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import tempfile

from pydantic import TypeAdapter

from app.access import Grant


def issue(directory: Path, user: str, account: str, strategies: list[str], actions: list[str]) -> tuple[Path, Path]:
    token = secrets.token_urlsafe(32)
    grant = Grant.model_validate(dict(user=user, account=account, strategies=strategies, actions=actions,
                                      sha256=sha256(token.encode()).hexdigest()))
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    config = directory / "access.env"
    prefix = "STRATEGY_ACCESS='"
    entries: list[Grant] = []
    if config.exists():
        content = config.read_text(encoding="utf-8").strip()
        if not content.startswith(prefix) or not content.endswith("'") or "\n" in content:
            raise ValueError("请选择只含本工具生成的 access.env 的目录")
        entries = TypeAdapter(list[Grant]).validate_json(content[len(prefix):-1])
    if any((p.user, p.account) == (grant.user, grant.account) for p in entries):
        raise ValueError("该用户与账户组合已存在。轮换令牌请先在新目录生成并替换对应授权。")
    entries.append(grant)
    payload = json.dumps([p.model_dump(mode="json") for p in entries], separators=(",", ":"))
    path = directory / f"{grant.account}.{grant.user}.token"
    # Exclusive creation: never overwrite a deployed key. Both token and hash manifest are owner-only.
    with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
        out.write(token + "\n")
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, encoding="utf-8", delete=False) as temp:
        temp.write(prefix + payload + "'\n")
    os.replace(temp.name, config)
    return path, config


def main():
    parser = argparse.ArgumentParser(description="生成用户的访问令牌，或向本地授权清单追加一名用户")
    parser.add_argument("--directory", type=Path, default=Path(".access"), help="本地输出目录")
    parser.add_argument("--user", required=True, help="用户标识，限字母、数字、下划线和短横线")
    parser.add_argument("--account", required=True, help="账户标识，同一账户内共享授权策略数据")
    parser.add_argument("--strategies", nargs="+", choices=["long", "short"], required=True)
    parser.add_argument("--actions", nargs="*", choices=["write", "record", "subscribe"], default=[],
                        help="选填，省略时只读")
    args = parser.parse_args()
    try:
        token, manifest = issue(**vars(args))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"用户令牌已写入 {token}。服务端只读取 {manifest}。")


if __name__ == "__main__":
    main()
