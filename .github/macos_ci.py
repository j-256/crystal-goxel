# SPDX-License-Identifier: GPL-3.0-or-later
"""Select the macOS job from the event and the Git objects in the CI checkout."""
import ast
import json
import os
from pathlib import Path
import re
import subprocess

import yaml


WORKFLOW = ".github/workflows/ci.yml"
LOCKFILE = "bridge/packages.lock.json"
BUILD_SCRIPTS = {"SConstruct", "scripts/crystal-release.py"}
SHARED_FILES = {WORKFLOW, LOCKFILE, *BUILD_SCRIPTS}
SHARED_SUFFIXES = (".csproj", ".c", ".cpp", ".h", ".hpp", ".inl")


def dedicated(path):
    return (path.startswith(("osx/", "macos/", "src/macos/"))
            or path.endswith((".m", ".mm", ".swift"))
            or (path.startswith(("scripts/", "src/", "tests/", ".github/workflows/"))
                and re.search(r"(?:^|[-_/])macos(?:[-_./]|$)", path) is not None))


def apple_lines(source):
    # Include nested directives and stop at the matching alternative branch
    depth = 0
    include = False
    for line in source.splitlines():
        directive = re.match(r"\s*#\s*(if|ifdef|ifndef|elif|else|endif)\b", line)
        if directive:
            kind = directive[1]
            if depth == 1 and kind in ("elif", "else"):
                include = not include if kind == "else" else "__APPLE__" in line
            elif depth and kind in ("if", "ifdef", "ifndef"):
                depth += 1
            elif depth and kind == "endif":
                depth -= 1
            elif not depth and "__APPLE__" in line:
                depth = 1
                include = kind != "ifndef" and "!" not in line
        if (depth and include) or "__APPLE__" in line:
            yield line


def mac_parts(path, source):
    if path == WORKFLOW:
        job = yaml.load(source, Loader=yaml.BaseLoader)["jobs"]["macos_arm64"]
        return {key: value for key, value in job.items() if key not in ("if", "needs")}
    if path in BUILD_SCRIPTS:
        parts = []
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.If, ast.IfExp)):
                if any(isinstance(value, ast.Constant) and value.value in ("darwin", "macos-arm64")
                       for value in ast.walk(node.test)):
                    parts.append(ast.dump(node))
            elif isinstance(node, ast.Dict):
                parts.extend(ast.dump(v) for k, v in zip(node.keys, node.values)
                             if isinstance(k, ast.Constant) and k.value == "macos-arm64")
        return parts
    if path == LOCKFILE:
        return {k: v for k, v in json.loads(source)["dependencies"].items() if "/osx-" in k}
    if path.endswith(".csproj"):
        return re.findall(r"osx-[\w-]+", source)
    return list(apple_lines(source))


def git(*args):
    return subprocess.check_output(["git", *args])


def changed(base, head, pull=False):
    if pull:
        base = git("merge-base", base, head).decode().strip()
    elif base == "0" * 40:
        base = git("hash-object", "-t", "tree", os.devnull).decode().strip()
    # Both sides of renames matter, including moves out of a Mac directory
    records = git("diff", "--raw", "-z", "--no-abbrev", "--no-renames", base, head, "--").split(b"\0")
    for entry, name in zip(records[:-1:2], records[1::2], strict=True):
        path = os.fsdecode(name)
        if dedicated(path):
            return True
        if path not in SHARED_FILES and not path.endswith(SHARED_SUFFIXES):
            continue
        old, new = entry.split()[2:4]
        before, after = (mac_parts(path, git("cat-file", "blob", oid).decode("utf-8", "replace"))
                         if oid.strip(b"0") else None for oid in (old, new))
        if before != after and (before or after):
            return True
    return False


def required(event, payload):
    if event == "workflow_dispatch":
        return payload["inputs"].get("build_macos") == "true"
    if event == "pull_request":
        pr = payload["pull_request"]
        return changed(pr["base"]["sha"], pr["head"]["sha"], pull=True)
    if event == "push":
        return payload["ref"].startswith("refs/tags/crystal-v") or changed(payload["before"], payload["after"])
    raise ValueError(f"Unexpected event {event}")


if __name__ == "__main__":
    build = required(os.environ["GITHUB_EVENT_NAME"], json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes()))
    print(f"macos={str(build).lower()}")
