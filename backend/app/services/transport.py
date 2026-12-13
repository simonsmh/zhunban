"""Market HTTP clients share verified CA roots, never cookies, headers or responses."""
from functools import lru_cache
import ssl

import httpx


@lru_cache(maxsize=1)
def provider_tls() -> ssl.SSLContext:
    # Same certificate verification and environment handling as HTTPX's default client.
    # All providers use the same HTTP/1.1 settings. Never put client certificates here.
    return httpx.create_ssl_context(verify=True, trust_env=True)
