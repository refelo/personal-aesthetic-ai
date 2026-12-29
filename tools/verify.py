"""Verify a source checkout or refresh hashes of already reviewed files."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
import tomllib
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "RELEASE_MANIFEST.json"
CATALOG = "skills/index.json"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def local(name):
    path = PurePosixPath(name)
    check(
        not path.is_absolute()
        and ".." not in path.parts
        and ":" not in name
        and "\\" not in name
        and name == path.as_posix(),
        "Invalid package path",
    )
    current = ROOT
    for part in path.parts:
        current /= part
        info = current.lstat()
        check(
            not stat.S_ISLNK(info.st_mode)
            and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
            "Unexpected link",
        )
    check(current.is_file() and info.st_nlink == 1, "Expected a regular file")
    return current


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracked", action="store_true", help="Compare to the Git index")
    parser.add_argument("--refresh", action="store_true", help="Update only the listed files")
    args = parser.parse_args()
    manifest = json.loads(local(MANIFEST).read_bytes())
    files = manifest["files"]
    check(
        MANIFEST not in files and len(files) == len(set(x.casefold() for x in files)),
        "Manifest cannot include itself or duplicate paths",
    )
    if args.tracked:
        raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        tracked = {name.decode() for name in raw.split(b"\0") if name}
        check(tracked == set(files) | {MANIFEST}, "Git index and reviewed paths differ")
    data = {name: local(name).read_bytes() for name in files}
    version = tomllib.loads(data["pyproject.toml"].decode())["project"]["version"]
    check(
        f'__version__ = "{version}"' in data["personal_aesthetic_ai/__init__.py"].decode(),
        "Package and Python versions differ",
    )
    skills, links = [], 0
    for name, raw in sorted(data.items()):
        if not name.endswith(".md"):
            continue
        text = raw.decode()
        if name.startswith("skills/") and name.endswith("/SKILL.md"):
            key = PurePosixPath(name).parent.name
            check(
                re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", key)
                and text.startswith(f"---\nname: {key}\ndescription: ")
                and "\nlicense: MIT\n---\n" in text,
                f"Invalid Skill: {name}",
            )
            skills.append(
                {
                    "name": key,
                    "version": hashlib.sha256(raw).hexdigest()[:16],
                    "files": ["SKILL.md"],
                }
            )
        for dest in re.findall(r"\]\(([^)\n]+)\)", text):
            url = urlsplit(dest)
            if url.scheme or not url.path:
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(url.path)))
            check(target in files or target == MANIFEST, f"Broken link {name} -> {dest}")
            links += 1
    check(skills and "personal-aesthetic-ai" in {s["name"] for s in skills}, "Missing main Skill")
    catalog = encode({"skills": skills})
    if args.refresh:
        local(CATALOG).write_bytes(catalog)
        data[CATALOG] = catalog
    check(catalog == data[CATALOG], "Skill catalog out of date")
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in sorted(data.items())}
    if args.refresh:
        manifest.update(version=version, files=hashes)
        local(MANIFEST).write_bytes(encode(manifest))
    else:
        check(manifest["version"] == version, "Manifest version mismatch")
        check(
            hashes == files,
            "Files with mismatched checksums: "
            + ", ".join(k for k in files if files[k] != hashes[k]),
        )
    print(f"Verified v{version}: {len(files)} files, {len(skills)} Skills, {links} local links.")


if __name__ == "__main__":
    main()
