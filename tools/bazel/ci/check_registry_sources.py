"""Check the registries and source URLs recorded by an image build."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from tools.bazel.ci.https_download import open_https


SONIC = "https://raw.githubusercontent.com/sonic-net/sonic-bazel-registry"
REGISTRY_PATH = re.compile(
    r"^(?:https://bcr\.bazel\.build|"
    + re.escape(SONIC) + r"/(?:main|[0-9a-f]{40}))/"
    r"(?:bazel_registry\.json|modules/[a-z0-9._-]+/[^/?#]+/(?:MODULE\.bazel|source\.json))$"
)
GITHUB_HOSTS = {
    "github.com", "www.github.com", "api.github.com",
    "raw.githubusercontent.com", "codeload.github.com", "objects.githubusercontent.com",
}


def check_urls(value):
    if isinstance(value, dict):
        for item in value.values():
            check_urls(item)
    elif isinstance(value, list):
        for item in value:
            check_urls(item)
    elif isinstance(value, str) and value.startswith(("https://", "http://", "git://", "ssh://")):
        url = urlsplit(value)
        if url.hostname in GITHUB_HOSTS:
            parts = unquote(url.path).strip("/").casefold().split("/")
            if url.hostname == "api.github.com" and parts[:1] == ["repos"]:
                parts = parts[1:]
            if parts[:1] == ["securely1g"]:
                raise ValueError(f"personal source URL: {url.hostname}{url.path}")


def fetch(url):
    with open_https(url, urlsplit(url).hostname, timeout=45) as response:
        return response.read()


def check_lock(lock, read=fetch):
    hashes = lock["registryFileHashes"]
    for url in hashes:
        if not REGISTRY_PATH.fullmatch(url):
            raise ValueError(f"unexpected registry lookup: {url}")
    sources = [(url, digest) for url, digest in hashes.items()
               if url.endswith("/source.json") and digest != "not found"]
    if not sources:
        raise ValueError("the build lock has no resolved source manifests")

    def check_manifest(source):
        url, digest = source
        data = read(url)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"source manifest changed since build: {url}")
        check_urls(json.loads(data))

    with ThreadPoolExecutor(max_workers=8) as pool:
        for _ in pool.map(check_manifest, sources):
            pass
    check_urls(lock["moduleExtensions"])
    return len(sources)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lock", type=Path)
    args = parser.parse_args()
    count = check_lock(json.loads(args.lock.read_bytes()))
    print(f"Checked {count} resolved source manifests and the recorded module extensions.")
