#!/usr/bin/env python3
"""Builds apps.json, one SideStore source made from the apps listed in config.json.

SideStore refuses to install an app when the listed bundle ID, version or size
differs from the real IPA. So instead of trusting each upstream listing, this
opens every IPA (reading only the few KB it needs) and uses the real values.

If an app can't be fetched, its previous entry in apps.json is kept.
Needs only the Python standard library.
"""
import io
import json
import os
import plistlib
import re
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "apps.json"
UA = {"User-Agent": "megasource-builder"}


def request(url, **headers):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers={**UA, **headers}), timeout=60)


class RemoteFile(io.RawIOBase):
    """A seekable file over HTTP range requests."""

    def __init__(self, url):
        self.url, self.pos, self.whole = url, 0, None
        with request(url, Range="bytes=0-0") as r:
            self.modified = r.headers.get("Last-Modified")
            if r.status == 206:
                self.size = int(r.headers["Content-Range"].rsplit("/", 1)[1])
            else:  # the server ignores ranges, so take the whole file
                self.whole = r.read()
                self.size = len(self.whole)

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset + (0, self.pos, self.size)[whence]
        return self.pos

    def readinto(self, buf):
        end = min(self.pos + len(buf), self.size)
        if end <= self.pos:
            return 0
        if self.whole is not None:
            data = self.whole[self.pos:end]
        else:
            with request(self.url, Range=f"bytes={self.pos}-{end - 1}") as r:
                if r.status != 206:
                    raise OSError("server stopped honouring range requests")
                data = r.read()
        buf[:len(data)] = data
        self.pos += len(data)
        return len(data)


def read_ipa(url):
    """Return (Info.plist, size in bytes, upload date) for an IPA."""
    remote = RemoteFile(url)
    with zipfile.ZipFile(io.BufferedReader(remote, 1 << 17)) as z:
        name = next(n for n in z.namelist()
                    if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", n))
        raw = z.read(name)
        if not raw.startswith(b"bplist"):
            # Apple accepts "--" inside XML comments, Python's parser doesn't.
            raw = re.sub(rb"<!--.*?-->", b"", raw, flags=re.S)
        info = plistlib.loads(raw)
    date = parsedate_to_datetime(remote.modified) if remote.modified else None
    return info, remote.size, date


def pin(url):
    """Turn .../releases/latest/download/X.ipa into that release's fixed URL."""
    if "/releases/latest/download/" not in url:
        return url

    class Stop(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    try:
        urllib.request.build_opener(Stop).open(
            urllib.request.Request(url, headers=UA), timeout=60)
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            return e.headers["Location"]
        raise
    raise ValueError(f"expected a redirect from {url}")


def newest_asset(repo, pattern):
    """Find the newest release of a GitHub repo with an IPA matching pattern.

    For projects that put the version in the file name or only ship previews.
    """
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    with request(f"{api}/repos/{repo}/releases?per_page=30", **headers) as r:
        releases = json.load(r)
    for release in releases:  # newest first
        if release.get("draft"):
            continue
        for asset in release["assets"]:
            if re.fullmatch(pattern, asset["name"]):
                return {"downloadURL": asset["browser_download_url"],
                        "date": release["published_at"]}
    raise ValueError(f"no release of {repo} has a file matching {pattern}")


def clean_date(value):
    """SideStore only accepts ISO 8601 without fractional seconds."""
    if isinstance(value, str):
        value = re.sub(r"\.\d+", "", value.strip()).replace("Z", "+00:00")
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalise(app, overrides):
    """Turn an upstream listing into one that SideStore will accept."""
    app = {**app, **overrides}
    latest = (app.get("versions") or [{
        "downloadURL": app.get("downloadURL"),
        "date": app.get("versionDate"),
        "localizedDescription": app.get("versionDescription"),
    }])[0]

    repo = app.get("repo")
    if app.get("asset"):
        latest = newest_asset(repo, app["asset"])
    url = pin(latest["downloadURL"])
    if repo and not url.lower().startswith(
            f"https://github.com/{repo}/releases/download/".lower()):
        raise ValueError(f"download isn't from {repo}: {url}")
    info, size, uploaded = read_ipa(url)
    if info["CFBundleIdentifier"] != app["bundleIdentifier"]:
        raise ValueError(f"IPA is really {info['CFBundleIdentifier']}")

    version = {
        "version": str(info["CFBundleShortVersionString"]),
        "date": clean_date(latest.get("date") or uploaded),
        "downloadURL": url,
        "size": size,
    }
    # Some apps never change their version, so list the build number too.
    if info.get("CFBundleVersion"):
        version["buildVersion"] = str(info["CFBundleVersion"])
    if latest.get("localizedDescription"):
        version["localizedDescription"] = latest["localizedDescription"]
    min_os = info.get("MinimumOSVersion") or latest.get("minOSVersion")
    if min_os:
        version["minOSVersion"] = str(min_os)

    entry = {k: app[k] for k in ("name", "bundleIdentifier", "developerName",
                                 "localizedDescription", "iconURL")}
    for key in ("subtitle", "category"):
        if app.get(key):
            entry[key] = app[key]
    tint = str(app.get("tintColor") or "").lstrip("#")
    if re.fullmatch(r"[0-9A-Fa-f]{6}", tint):
        entry["tintColor"] = "#" + tint.upper()

    shots = app.get("screenshots")
    if isinstance(shots, dict):
        shots = shots.get("iphone")  # iPad ones without sizes are rejected
    shots = shots or app.get("screenshotURLs")
    if shots:
        entry["screenshots"] = shots

    upstream = app.get("appPermissions") or {}
    entitlements = upstream.get("entitlements")
    entry["appPermissions"] = {
        "entitlements": [e if isinstance(e, str) else e["name"]
                         for e in entitlements]
        if isinstance(entitlements, list) else [],
        "privacy": {k: str(v) for k, v in sorted(info.items())
                    if re.fullmatch(r"NS\w+UsageDescription", k)},
    }
    entry["versions"] = [version]
    return entry


def main():
    config = json.loads((ROOT / "config.json").read_text())
    previous = {}
    if OUT.exists():
        previous = {a["bundleIdentifier"]: a
                    for a in json.loads(OUT.read_text())["apps"]}

    feeds, apps, problems = {}, [], []
    for item in config["apps"]:
        item = dict(item)
        feed_url = item.pop("from", None)
        bundle_id = item["bundleIdentifier"]
        try:
            base = {}
            if feed_url:
                if feed_url not in feeds:
                    try:
                        with request(feed_url) as r:
                            feeds[feed_url] = json.load(r)
                    except Exception as e:
                        feeds[feed_url] = e
                feed = feeds[feed_url]
                if isinstance(feed, Exception):
                    raise feed
                base = next(a for a in feed["apps"]
                            if a["bundleIdentifier"] == bundle_id)
            entry = normalise(base, item)
            print(f"ok    {entry['name']} {entry['versions'][0]['version']}")
        except Exception as e:
            entry = previous.get(bundle_id)
            state = "kept" if entry else "MISS"
            print(f"{state}  {bundle_id}: {type(e).__name__}: {e}")
            problems.append(bundle_id)
        if entry:
            apps.append(entry)

    if not apps:
        sys.exit("No apps could be built, leaving apps.json alone.")

    source = dict(config["source"])
    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo:
        branch = os.environ.get("GITHUB_REF_NAME", "main")
        source["sourceURL"] = (
            f"https://raw.githubusercontent.com/{repo}/{branch}/apps.json")
    source["apps"] = apps
    source["news"] = []
    OUT.write_text(json.dumps(source, indent=2, ensure_ascii=False) + "\n")
    print(f"\n{len(apps)} apps written, {len(problems)} not refreshed")


if __name__ == "__main__":
    main()
