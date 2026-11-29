"""Run static packaging checks against an exported ROMarr candidate."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import jinja2
import yaml


MAX_MANIFEST_BYTES = 2 * 1024 * 1024
TARGET_NAME = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
MANIFEST_TYPES = {".json", ".rb", ".xml", ".yaml", ".yml"}


def read_manifest(path):
    with path.open("rb") as stream:
        contents = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(contents) > MAX_MANIFEST_BYTES:
        raise ValueError("Manifest exceeds size limit")
    return contents


def check_manifest(path, truenas_template=False):
    contents = read_manifest(path)
    if truenas_template:
        jinja2.Environment(extensions=["jinja2.ext.do"]).parse(contents.decode("utf-8"))
    elif path.suffix in {".yaml", ".yml"}:
        documents = list(yaml.safe_load_all(contents))
        if not documents or any(not isinstance(doc, (dict, list)) or not doc for doc in documents):
            raise ValueError("Expected nonempty YAML mapping or sequence")
        if path.name in {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}:
            if len(documents) != 1 or not isinstance(documents[0], dict) or not documents[0].get("services"):
                raise ValueError("Compose manifest has no services")
    elif path.suffix == ".json":
        if not isinstance(json.loads(contents), (dict, list)):
            raise ValueError("Expected JSON mapping or sequence")
    elif path.suffix == ".xml":
        document = contents.decode("utf-8")
        if "<!DOCTYPE" in document or "<!ENTITY" in document:
            raise ValueError("XML document types and entities are unsupported")
        ET.fromstring(document)
    else:
        subprocess.run(
            ["ruby", "--disable-gems", "-c", "-"], input=contents, check=True,
            capture_output=True, timeout=20, env={"PATH": os.defpath, "LANG": "C"},
        )


def check_target(source, target):
    if not TARGET_NAME.fullmatch(target):
        raise ValueError("Invalid packaging target name")
    packaging = source / "packaging"
    root = packaging / target
    if packaging.is_symlink() or root.is_symlink() or not root.is_dir():
        raise ValueError(f"Missing or symlinked packaging target: {target}")
    count = 0
    for directory, directories, files in os.walk(root, followlinks=False):
        folder = Path(directory)
        if any((folder / name).is_symlink() for name in directories):
            raise ValueError(f"Symlinked packaging directory: {target}")
        for name in sorted(files):
            path = folder / name
            if path.suffix not in MANIFEST_TYPES:
                continue
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Packaging manifest is not a regular file: {target}")
            relative = path.relative_to(root)
            truenas_template = (
                target == "truenas" and relative.parts[0] == "ix-dev"
                and "templates" in relative.parts[:-1] and path.suffix in {".yaml", ".yml"}
            )
            try:
                check_manifest(path, truenas_template)
            except (ValueError, OSError, subprocess.SubprocessError, yaml.YAMLError,
                    ET.ParseError, jinja2.TemplateError) as error:
                raise ValueError(f"{str(path.relative_to(source))!r}: {type(error).__name__}") from error
            count += 1
    if count == 0:
        raise ValueError(f"{target}: no supported manifests found")
    return count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("targets", nargs="+")
    args = parser.parse_args()
    try:
        if args.source.is_symlink() or not args.source.is_dir():
            raise ValueError("Source must be a regular candidate directory")
        if len(args.targets) != len(set(args.targets)):
            raise ValueError("Duplicate packaging target")
        for target in args.targets:
            print(f"PASS: {target}: {check_target(args.source, target)} manifests")
    except (ValueError, OSError) as error:
        print(f"Packaging manifest validation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
