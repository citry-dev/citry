"""Verify, stage, rebuild, and smoke-test citry-core release artifacts."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from email.parser import BytesParser
from itertools import product
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Final

import tomllib

try:
    from scripts import build_constraints, release_links
except ImportError:  # Run as `python scripts/<name>.py`, where scripts/ itself is on sys.path.
    import build_constraints  # type: ignore[no-redef]
    import release_links  # type: ignore[no-redef]

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from email.message import Message

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
PACKAGE_ROOT: Final = REPO_ROOT / "packages" / "py" / "citry_core"
SOURCE_ROOT: Final = PACKAGE_ROOT / "citry_core"
PYODIDE_CONFIG: Final = PACKAGE_ROOT / "pyodide-build.json"
SMOKE_SCRIPT: Final = REPO_ROOT / "scripts" / "smoke_citry_core.py"
# The patched third-party crates under third_party/rust, with the version
# each copy declares. An sdist must carry every file of each one.
PATCHED_CRATES: Final = {
    "vize_armature": "0.868.0+citry.1",
    "vize_atelier_core": "0.868.0+citry.1",
    "vize_atelier_dom": "0.868.0+citry.1",
    "vize_l1_to_l2": "0.868.0+citry.1",
    "vize_l4": "0.868.0+citry.1",
}
LICENSE_FILES: Final = {
    "LICENSE": PACKAGE_ROOT / "LICENSE",
    "LICENSE-vize": PACKAGE_ROOT / "LICENSE-vize",
    "LICENSE-html5gum": PACKAGE_ROOT / "LICENSE-html5gum",
}
MAX_WHEEL_BYTES: Final = 10 * 1024 * 1024
LINUX_PLATFORMS: Final = {
    "x86_64": "manylinux_2_17_x86_64.manylinux2014_x86_64",
    "i686": "manylinux_2_5_i686.manylinux1_i686",
    "aarch64": "manylinux_2_17_aarch64.manylinux2014_aarch64",
    "armv7l": "manylinux_2_17_armv7l.manylinux2014_armv7l",
    "s390x": "manylinux_2_17_s390x.manylinux2014_s390x",
    "ppc64le": "manylinux_2_17_ppc64le.manylinux2014_ppc64le",
}
MUSL_PLATFORMS: Final = {arch: f"musllinux_1_2_{arch}" for arch in ("x86_64", "i686", "aarch64", "armv7l")}
WINDOWS_PLATFORMS: Final = ("win32", "win_amd64")
MACOS_PLATFORMS: Final = ("macosx_10_12_x86_64", "macosx_11_0_arm64")
# auditwheel repairs every musllinux wheel with the target's libgcc_s. Keep the
# path, size, and bytes closed so a new repair payload requires explicit review.
MUSLLINUX_LIBGCC: Final = {
    "musllinux_1_2_aarch64": (
        "citry_core.libs/libgcc_s-0bf60adc.so.1",
        529_921,
        "f33db50df5fb0591ee20b789e7f26cb4593e3a36a3dcd45c668d5af03a3f5a87",
    ),
    "musllinux_1_2_armv7l": (
        "citry_core.libs/libgcc_s-262c4f60.so.1",
        2_811_941,
        "7c0d5fafbfccfec6665524bcc9a6a67ede45cda65daeafdb4f140e3eed343851",
    ),
    "musllinux_1_2_i686": (
        "citry_core.libs/libgcc_s-8c2f5de4.so.1",
        553_865,
        "b24c00f90e49a77da0f3318250f563ae8bd933c908821df63722a8721b45c7b5",
    ),
    "musllinux_1_2_x86_64": (
        "citry_core.libs/libgcc_s-f685abf1.so.1",
        538_513,
        "91a43de5877248a317d14faa35490ef474a1b33a83e235b52fb1eabf7108108e",
    ),
}


class DistributionVerificationError(RuntimeError):
    """A release artifact is missing, unexpected, malformed, or cannot run."""


def _loads_toml(payload: str) -> dict[str, Any]:
    """Parse TOML for the inventory/sdist gates."""
    return tomllib.loads(payload)


def sha256_bytes(payload: bytes) -> str:
    """Return a URL-safe RECORD digest without padding."""
    return base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=").decode("ascii")


def hex_sha256(payload: bytes) -> str:
    """Return a lowercase hexadecimal SHA-256 digest."""
    return hashlib.sha256(payload).hexdigest()


def hex_sha256_file(path: Path) -> str:
    """Return a lowercase hexadecimal SHA-256 digest without loading the file at once."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def patched_crate_inventory() -> dict[str, str]:
    """Return the complete patched third-party source inventory required in an sdist."""
    return {
        path.relative_to(REPO_ROOT).as_posix(): hex_sha256_file(path)
        for crate in PATCHED_CRATES
        for path in sorted((REPO_ROOT / "third_party" / "rust" / crate).rglob("*"))
        if path.is_file()
    }


def package_version() -> str:
    """Read the release version from the package metadata."""
    content = (PACKAGE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version: Any = tomllib.loads(content)["project"].get("version")
    if not isinstance(version, str) or not version:
        raise DistributionVerificationError("citry-core has no project version")
    return version


def expected_release_filenames(version: str) -> set[str]:
    """Return the closed artifact set for the support matrix."""
    wheels: set[str] = set()
    for platform in (*LINUX_PLATFORMS.values(), *MUSL_PLATFORMS.values()):
        wheels.add(f"citry_core-{version}-cp311-abi3-{platform}.whl")
        wheels.add(f"citry_core-{version}-cp314-cp314t-{platform}.whl")
        wheels.add(f"citry_core-{version}-cp315-cp315t-{platform}.whl")
        wheels.add(f"citry_core-{version}-pp311-pypy311_pp73-{platform}.whl")
    for platform in (*WINDOWS_PLATFORMS, *MACOS_PLATFORMS):
        wheels.add(f"citry_core-{version}-cp311-abi3-{platform}.whl")
    config: Any = json.loads(PYODIDE_CONFIG.read_text(encoding="utf-8"))
    wheels.add(f"citry_core-{version}-{config['python_tag']}-{config['abi_tag']}-{config['platform_tag']}.whl")
    wheels.add(f"citry_core-{version}.tar.gz")
    return wheels


def _artifact_identity(name: str) -> str:
    """
    Return the key that every spelling of one release file name shares.

    A wheel name joins several tags of one kind with dots, such as
    `manylinux_2_17_x86_64.manylinux2014_x86_64`, and the wheel specification
    does not fix their order. A new maturin release can change the order it
    writes. The key sorts each group of tags, so a wheel counts as the expected
    file whichever order its builder chose. A group with a tag removed, added,
    or repeated gets a different key. Any other name, such as the sdist, is its
    own key.
    """
    if not name.endswith(".whl"):
        return name
    parts = name.removesuffix(".whl").split("-")
    # A wheel name is `{distribution}-{version}[-{build}]-{python}-{abi}-{platform}`.
    if len(parts) not in {5, 6}:
        return name
    *leading, python, abi, platform = parts
    tag_sets = (".".join(sorted(tags.split("."))) for tags in (python, abi, platform))
    return "-".join([*leading, *tag_sets]) + ".whl"


def _names_by_identity(names: Iterable[str]) -> dict[str, str]:
    """Map each file name's identity to the name, and refuse two spellings of one wheel."""
    result: dict[str, str] = {}
    for name in sorted(names):
        identity = _artifact_identity(name)
        # Two files that differ only in tag order are the same wheel twice, and the inventory
        # could not tell which of the two to release.
        if identity in result:
            raise DistributionVerificationError(
                f"artifacts {result[identity]!r} and {name!r} differ only in the order of their tags"
            )
        result[identity] = name
    return result


def _inventory_difference(expected: Iterable[str], actual: Iterable[str]) -> tuple[list[str], list[str]]:
    """Return the `(missing, unexpected)` file names, ignoring the order of dot-joined wheel tags."""
    expected_names = _names_by_identity(expected)
    actual_names = _names_by_identity(actual)
    missing = sorted(expected_names[key] for key in expected_names.keys() - actual_names.keys())
    unexpected = sorted(actual_names[key] for key in actual_names.keys() - expected_names.keys())
    return missing, unexpected


def source_inventory() -> dict[str, str]:
    """Hash the platform-independent Python payload that every wheel must carry."""
    result: dict[str, str] = {}
    for path in sorted(SOURCE_ROOT.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.suffix not in {".py", ".pyi"} and path.name != "py.typed":
            continue
        relative = path.relative_to(PACKAGE_ROOT).as_posix()
        result[relative] = hex_sha256(path.read_bytes())
    return result


def _safe_archive_name(name: str, *, artifact: Path) -> PurePosixPath:
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "\\" in name:
        raise DistributionVerificationError(f"{artifact.name} contains unsafe member {name!r}")
    return path


def _parse_metadata(payload: bytes, *, artifact: Path) -> Message:
    # PyPI shows this metadata (the README as the description, plus the
    # project URLs) for the release forever, so during a release every
    # repository link in it must name the release tag, not main.
    unpinned = release_links.unpinned_links(payload, PACKAGE_ROOT)
    if unpinned:
        raise DistributionVerificationError(
            f"{artifact.name} metadata links to {unpinned[0]}, not the release tag; "
            "`scripts/release_links.py pin <package dir>` rewrites blob/, tree/, and raw/ links before the build; "
            "change any other link by hand"
        )
    try:
        return BytesParser().parsebytes(payload)
    except Exception as error:
        raise DistributionVerificationError(f"cannot parse metadata in {artifact.name}: {error}") from error


def _require_metadata(metadata: Message, *, artifact: Path, version: str) -> None:
    if metadata.get("Name", "").lower().replace("_", "-") != "citry-core":
        raise DistributionVerificationError(f"{artifact.name} has unexpected Name metadata")
    if metadata.get("Version") != version:
        raise DistributionVerificationError(f"{artifact.name} has unexpected Version metadata")
    if metadata.get("Requires-Python") != ">=3.11, <4.0":
        raise DistributionVerificationError(f"{artifact.name} has unexpected Requires-Python metadata")
    if metadata.get("Requires-Dist") is not None:
        raise DistributionVerificationError(f"{artifact.name} unexpectedly declares a runtime dependency")
    if set(metadata.get_all("License-File", [])) != set(LICENSE_FILES):
        raise DistributionVerificationError(f"{artifact.name} has unexpected License-File metadata")


def _wheel_filename_parts(path: Path) -> tuple[str, str, str]:
    try:
        _distribution, _version, python, abi, platform = path.name.removesuffix(".whl").split("-", 4)
    except ValueError as error:
        raise DistributionVerificationError(f"cannot parse wheel filename {path.name}") from error
    return python, abi, platform


def _wheel_filename_tags(path: Path) -> set[str]:
    python, abi, platform = _wheel_filename_parts(path)
    return {"-".join(parts) for parts in product(python.split("."), abi.split("."), platform.split("."))}


def verify_wheel(path: Path, *, version: str) -> dict[str, Any]:
    """Validate one wheel's metadata, RECORD, tags, and package contents."""
    if path.stat().st_size > MAX_WHEEL_BYTES:
        raise DistributionVerificationError(
            f"{path.name} is {path.stat().st_size} bytes; the release cap is {MAX_WHEEL_BYTES} bytes"
        )
    try:
        with zipfile.ZipFile(path) as archive:
            bad_member = archive.testzip()
            if bad_member is not None:
                raise DistributionVerificationError(f"{path.name} has a corrupt member {bad_member!r}")
            entries = [entry for entry in archive.infolist() if not entry.is_dir()]
            names = [entry.filename for entry in entries]
            for name in names:
                _safe_archive_name(name, artifact=path)
            if len(names) != len(set(names)):
                raise DistributionVerificationError(f"{path.name} contains duplicate member names")
            metadata_names = [name for name in names if name.endswith(".dist-info/METADATA")]
            wheel_names = [name for name in names if name.endswith(".dist-info/WHEEL")]
            record_names = [name for name in names if name.endswith(".dist-info/RECORD")]
            if not (len(metadata_names) == len(wheel_names) == len(record_names) == 1):
                raise DistributionVerificationError(f"{path.name} must contain one METADATA, WHEEL, and RECORD")
            dist_info = f"citry_core-{version}.dist-info/"
            expected_control_files = {
                f"{dist_info}METADATA",
                f"{dist_info}WHEEL",
                f"{dist_info}RECORD",
            }
            if {*metadata_names, *wheel_names, *record_names} != expected_control_files:
                raise DistributionVerificationError(
                    f"{path.name} must use the canonical {dist_info!r} metadata directory"
                )
            metadata = _parse_metadata(archive.read(metadata_names[0]), artifact=path)
            _require_metadata(metadata, artifact=path, version=version)

            wheel_metadata = _parse_metadata(archive.read(wheel_names[0]), artifact=path)
            filename_tags = _wheel_filename_tags(path)
            wheel_tags = set(wheel_metadata.get_all("Tag", []))  # type: ignore[attr-defined]
            if not wheel_tags or not wheel_tags.issubset(filename_tags):
                raise DistributionVerificationError(
                    f"{path.name} WHEEL tags {sorted(wheel_tags)!r} disagree with its filename"
                )
            if wheel_metadata.get("Root-Is-Purelib") != "false":
                raise DistributionVerificationError(f"{path.name} must be a platform wheel")

            actual_payload = {
                name: hex_sha256(archive.read(name))
                for name in names
                if name.startswith("citry_core/") and name.endswith((".py", ".pyi", "/py.typed"))
            }
            expected_payload = source_inventory()
            if actual_payload != expected_payload:
                changed = sorted(set(actual_payload) ^ set(expected_payload))
                changed.extend(
                    name
                    for name in sorted(set(actual_payload) & set(expected_payload))
                    if actual_payload[name] != expected_payload[name]
                )
                raise DistributionVerificationError(
                    f"{path.name} Python payload differs from checkout at {', '.join(changed[:20])}"
                )
            extensions = [
                name for name in names if name.startswith("citry_core/_rust.") and name.endswith((".so", ".pyd"))
            ]
            if len(extensions) != 1:
                raise DistributionVerificationError(
                    f"{path.name} must contain exactly one native extension; found {extensions!r}"
                )
            package_members = {name for name in names if name.startswith("citry_core/")}
            unexpected_package_members = sorted(package_members - set(expected_payload) - set(extensions))
            if unexpected_package_members:
                raise DistributionVerificationError(
                    f"{path.name} contains unexpected package files: {', '.join(unexpected_package_members[:20])}"
                )
            python_tag, abi_tag, platform_tag = _wheel_filename_parts(path)
            if platform_tag == "pyemscripten_2026_0_wasm32":
                expected_extension = "citry_core/_rust.cpython-314-wasm32-emscripten.so"
                extension_matches = extensions[0] == expected_extension
            elif abi_tag == "abi3":
                expected_extension = (
                    "citry_core/_rust.pyd" if platform_tag.startswith("win") else "citry_core/_rust.abi3.so"
                )
                extension_matches = extensions[0] == expected_extension
            elif platform_tag.startswith("win"):
                extension_matches = f"/_rust.{python_tag}-" in f"/{extensions[0]}"
            elif python_tag.startswith("cp"):
                extension_matches = f"cpython-{python_tag.removeprefix('cp')}" in extensions[0]
            else:
                extension_matches = "pypy311" in extensions[0]
            if not extension_matches:
                raise DistributionVerificationError(
                    f"{path.name} extension {extensions[0]!r} does not match interpreter tag {python_tag!r}"
                )
            expected_bundled_libraries: set[str] = set()
            expected_library = MUSLLINUX_LIBGCC.get(platform_tag)
            if expected_library is not None:
                library_name, library_size, library_sha256 = expected_library
                library_payload = archive.read(library_name) if library_name in names else b""
                if len(library_payload) != library_size or hex_sha256(library_payload) != library_sha256:
                    raise DistributionVerificationError(
                        f"{path.name} does not contain the reviewed {library_name} repair payload"
                    )
                if not library_payload.startswith(b"\x7fELF"):
                    raise DistributionVerificationError(f"{path.name} bundled libgcc_s is not an ELF binary")
                expected_bundled_libraries.add(library_name)
            if any("__pycache__" in name or name.endswith((".pyc", ".pyo")) for name in names):
                raise DistributionVerificationError(f"{path.name} contains Python cache artifacts")
            expected_licenses = {
                f"{dist_info}licenses/{name}": source.read_bytes() for name, source in LICENSE_FILES.items()
            }
            actual_licenses = {name: archive.read(name) for name in names if name.startswith(f"{dist_info}licenses/")}
            if actual_licenses != expected_licenses:
                raise DistributionVerificationError(f"{path.name} does not contain the checked license inventory")
            expected_members = (
                package_members
                | expected_bundled_libraries
                | {
                    f"{dist_info}METADATA",
                    f"{dist_info}WHEEL",
                    f"{dist_info}RECORD",
                    *expected_licenses,
                    f"{dist_info}sboms/citry_core_py.cyclonedx.json",
                }
            )
            unexpected_members = sorted(set(names) - expected_members)
            missing_members = sorted(expected_members - set(names))
            if unexpected_members or missing_members:
                raise DistributionVerificationError(
                    f"{path.name} member inventory mismatch; missing={missing_members!r}; "
                    f"unexpected={unexpected_members!r}"
                )

            rows = list(csv.reader(io.StringIO(archive.read(record_names[0]).decode("utf-8"))))
            if len(rows) != len(names) or {row[0] for row in rows} != set(names):
                raise DistributionVerificationError(f"{path.name} RECORD does not cover every member exactly once")
            for name, digest, size in rows:
                if name == record_names[0]:
                    if digest or size:
                        raise DistributionVerificationError(f"{path.name} RECORD must leave its own hash empty")
                    continue
                payload = archive.read(name)
                if digest != f"sha256={sha256_bytes(payload)}" or size != str(len(payload)):
                    raise DistributionVerificationError(f"{path.name} RECORD entry for {name!r} is invalid")
    except zipfile.BadZipFile as error:
        raise DistributionVerificationError(f"{path.name} is not a valid wheel: {error}") from error
    payload = path.read_bytes()
    return {
        "name": path.name,
        "bytes": len(payload),
        "sha256": hex_sha256(payload),
        "extension": extensions[0],
        "tags": sorted(wheel_tags),
    }


def verify_sdist(path: Path, *, version: str) -> dict[str, Any]:
    """Validate one source distribution without extracting it."""
    try:
        with tarfile.open(path, "r:gz") as archive:
            members = archive.getmembers()
            names = [member.name for member in members]
            for name in names:
                _safe_archive_name(name, artifact=path)
            if len(names) != len(set(names)):
                raise DistributionVerificationError(f"{path.name} contains duplicate member names")
            if any(member.issym() or member.islnk() or member.isdev() for member in members):
                raise DistributionVerificationError(f"{path.name} contains links or device members")
            files: dict[str, bytes] = {}
            for member in members:
                if not member.isfile():
                    continue
                stream = archive.extractfile(member)
                if stream is None:
                    raise DistributionVerificationError(f"cannot read {member.name!r} from {path.name}")
                files[member.name] = stream.read()
    except tarfile.TarError as error:
        raise DistributionVerificationError(f"{path.name} is not a valid sdist: {error}") from error

    roots = {PurePosixPath(name).parts[0] for name in files}
    expected_root = f"citry_core-{version}"
    if roots != {expected_root}:
        raise DistributionVerificationError(f"{path.name} must have only the root {expected_root!r}")
    relative = {name.removeprefix(f"{expected_root}/"): payload for name, payload in files.items()}
    required = {
        "PKG-INFO",
        "README.md",
        "LICENSE",
        "LICENSE-vize",
        "LICENSE-html5gum",
        "pyproject.toml",
        "Cargo.toml",
        "Cargo.lock",
        "crates/citry_core_py/Cargo.toml",
        "crates/citry_i18n/Cargo.toml",
        "crates/citry_html_transform/Cargo.toml",
        "crates/citry_native_render/Cargo.toml",
        "crates/citry_template_formatter/Cargo.toml",
        "crates/citry_template_parser/Cargo.toml",
        "crates/citry_vue_compiler/Cargo.toml",
        "crates/python_safe_eval/Cargo.toml",
        "crates/python_safe_eval/src/parse.rs",
        "third_party/rust/ruff/crates/ruff_python_parser/Cargo.toml",
    }
    expected_patched_source = patched_crate_inventory()
    required.update(expected_patched_source)
    missing = sorted(required - relative.keys())
    if missing:
        raise DistributionVerificationError(f"{path.name} is missing required source files: {', '.join(missing)}")
    _require_metadata(_parse_metadata(relative["PKG-INFO"], artifact=path), artifact=path, version=version)
    if relative["LICENSE"] != (PACKAGE_ROOT / "LICENSE").read_bytes():
        raise DistributionVerificationError(f"{path.name} does not contain the checked MIT license")
    if relative["LICENSE-vize"] != LICENSE_FILES["LICENSE-vize"].read_bytes():
        raise DistributionVerificationError(f"{path.name} does not contain the checked Vize license")
    if relative["LICENSE-html5gum"] != LICENSE_FILES["LICENSE-html5gum"].read_bytes():
        raise DistributionVerificationError(f"{path.name} does not contain the checked html5gum license")
    actual_patched_source = {
        name: hex_sha256(payload)
        for name, payload in relative.items()
        if any(name.startswith(f"third_party/rust/{crate}/") for crate in PATCHED_CRATES)
    }
    if actual_patched_source != expected_patched_source:
        raise DistributionVerificationError(f"{path.name} patched third-party source differs from the checkout")
    expected_source = source_inventory()
    actual_source = {
        name: hex_sha256(payload)
        for name, payload in relative.items()
        if name.startswith("citry_core/") and name.endswith((".py", ".pyi", "/py.typed"))
    }
    if actual_source != expected_source:
        raise DistributionVerificationError(f"{path.name} Python payload differs from the checkout")
    for name, payload in relative.items():
        if name == "PKG-INFO":
            continue
        if name == "pyproject.toml":
            expected_manifest = _loads_toml(
                release_links.checkout_bytes(PACKAGE_ROOT, PACKAGE_ROOT / name).decode("utf-8")
            )
            expected_manifest["tool"]["maturin"]["manifest-path"] = "crates/citry_core_py/Cargo.toml"
            if _loads_toml(payload.decode("utf-8")) != expected_manifest:
                raise DistributionVerificationError(f"{path.name} contains an unexpected generated pyproject.toml")
            continue
        if name in LICENSE_FILES or name == "README.md" or name.startswith("citry_core/"):
            source_path = PACKAGE_ROOT / name
        else:
            source_path = REPO_ROOT / name
        if not source_path.is_file():
            raise DistributionVerificationError(f"{path.name} contains unchecked source member {name!r}")
        if name.endswith("Cargo.toml"):
            expected_manifest = _loads_toml(source_path.read_text(encoding="utf-8"))
            actual_manifest = _loads_toml(payload.decode("utf-8"))
            expected_package = expected_manifest.get("package", {})
            actual_package = actual_manifest.get("package", {})
            if (
                isinstance(expected_package, dict)
                and isinstance(actual_package, dict)
                and "readme" not in expected_package
                and actual_package.get("readme") == "README.md"
                and source_path.with_name("README.md").is_file()
            ):
                actual_package.pop("readme")
            if actual_manifest != expected_manifest:
                raise DistributionVerificationError(f"{path.name} contains changed Cargo metadata in {name}")
        elif payload != release_links.checkout_bytes(PACKAGE_ROOT, source_path):
            raise DistributionVerificationError(f"{path.name} contains changed source bytes in {name}")
    workspace = _loads_toml(relative["Cargo.toml"].decode("utf-8"))
    if workspace.get("workspace", {}).get("package", {}).get("rust-version") != "1.100":
        raise DistributionVerificationError(f"{path.name} does not declare the Rust 1.100 minimum")
    workspace_dependencies = workspace.get("workspace", {}).get("dependencies", {})
    patches = workspace.get("patch", {}).get("crates-io", {})
    for crate, patched_version in PATCHED_CRATES.items():
        crate_path = f"third_party/rust/{crate}"
        if workspace_dependencies.get(crate, {}).get("path") != crate_path:
            raise DistributionVerificationError(f"{path.name} does not package {crate} as a path dependency")
        if patches.get(crate, {}).get("path") != crate_path:
            raise DistributionVerificationError(f"{path.name} does not resolve the reviewed {crate} patch")
        manifest = _loads_toml(relative[f"{crate_path}/Cargo.toml"].decode("utf-8"))
        package = manifest.get("package", {})
        if package.get("name") != crate or package.get("version") != patched_version:
            raise DistributionVerificationError(f"{path.name} contains the wrong patched {crate} manifest")
    for crate in required:
        if not crate.startswith("crates/") or not crate.endswith("/Cargo.toml"):
            continue
        manifest = _loads_toml(relative[crate].decode("utf-8"))
        if manifest.get("package", {}).get("rust-version") != {"workspace": True}:
            raise DistributionVerificationError(f"{path.name} does not carry MSRV inheritance in {crate}")
    if any(
        part in {".git", "target", "__pycache__", ".pytest_cache", ".mypy_cache"}
        for name in relative
        for part in PurePosixPath(name).parts
    ):
        raise DistributionVerificationError(f"{path.name} contains repository or build artifacts")
    payload = path.read_bytes()
    return {"name": path.name, "bytes": len(payload), "sha256": hex_sha256(payload), "files": len(files)}


def stage_and_verify(raw_dir: Path, output_dir: Path) -> dict[str, Any]:
    """Reject collisions, verify the closed release set, and stage safe copies."""
    candidates = sorted(path for path in raw_dir.rglob("*") if path.is_file())
    by_name: dict[str, list[Path]] = {}
    for path in candidates:
        by_name.setdefault(path.name, []).append(path)
    duplicates = sorted(name for name, paths in by_name.items() if len(paths) != 1)
    if duplicates:
        raise DistributionVerificationError(f"duplicate artifact basenames: {', '.join(duplicates)}")
    version = package_version()
    missing, unexpected = _inventory_difference(expected_release_filenames(version), by_name)
    if missing or unexpected:
        raise DistributionVerificationError(
            f"release inventory mismatch; missing={missing!r}; unexpected={unexpected!r}"
        )
    if output_dir.exists() and any(output_dir.iterdir()):
        raise DistributionVerificationError(f"verified output directory is not empty: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    artifacts: list[dict[str, Any]] = []
    # Stage each file under the name its builder gave it, because the recorded hashes and the
    # upload to PyPI both name the file as built.
    for name in sorted(by_name):
        source = by_name[name][0]
        report = (
            verify_wheel(source, version=version) if name.endswith(".whl") else verify_sdist(source, version=version)
        )
        shutil.copy2(source, output_dir / name)
        artifacts.append(report)
    report = {"version": version, "artifacts": artifacts}
    (output_dir / "release-inventory.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return report


def verify_staged_bundle(bundle_dir: Path) -> dict[str, Any]:
    """Re-verify a flat qualification bundle against the current checkout."""
    if not bundle_dir.is_dir():
        raise DistributionVerificationError(f"qualification bundle is not a directory: {bundle_dir}")
    entries = sorted(bundle_dir.iterdir())
    if any(entry.is_symlink() or not entry.is_file() for entry in entries):
        raise DistributionVerificationError("qualification bundle must contain only regular files at its root")
    version = package_version()
    by_name = {entry.name: entry for entry in entries}
    missing, unexpected = _inventory_difference(
        {*expected_release_filenames(version), "release-inventory.json"}, by_name
    )
    if missing or unexpected:
        raise DistributionVerificationError(
            f"qualification bundle mismatch; missing={missing!r}; unexpected={unexpected!r}"
        )
    artifacts = []
    for name in sorted(by_name.keys() - {"release-inventory.json"}):
        path = by_name[name]
        report = verify_wheel(path, version=version) if name.endswith(".whl") else verify_sdist(path, version=version)
        artifacts.append(report)
    report = {"version": version, "artifacts": artifacts}
    try:
        recorded: Any = json.loads(by_name["release-inventory.json"].read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DistributionVerificationError(f"cannot read release-inventory.json: {error}") from error
    if recorded != report:
        raise DistributionVerificationError("release-inventory.json does not match the qualified artifact bytes")
    return report


def promote_qualification_archive(
    archive_path: Path,
    *,
    expected_digest: str,
    output_dir: Path,
) -> dict[str, Any]:
    """Verify GitHub's archive digest, extract it safely, and re-check every file."""
    match = re.fullmatch(r"sha256:([0-9a-f]{64})", expected_digest)
    if match is None:
        raise DistributionVerificationError(f"invalid qualification artifact digest: {expected_digest!r}")
    if hex_sha256_file(archive_path) != match.group(1):
        raise DistributionVerificationError("qualification archive SHA-256 does not match GitHub's artifact digest")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise DistributionVerificationError(f"promotion output directory is not empty: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive_path) as archive:
            bad_member = archive.testzip()
            if bad_member is not None:
                raise DistributionVerificationError(f"qualification archive has a corrupt member {bad_member!r}")
            entries = [entry for entry in archive.infolist() if not entry.is_dir()]
            names = [entry.filename for entry in entries]
            if len(names) != len(set(names)):
                raise DistributionVerificationError("qualification archive contains duplicate member names")
            for entry in entries:
                path = _safe_archive_name(entry.filename, artifact=archive_path)
                if len(path.parts) != 1:
                    raise DistributionVerificationError(
                        f"qualification archive member must be a root file: {entry.filename!r}"
                    )
                mode = entry.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise DistributionVerificationError(
                        f"qualification archive contains a symbolic link: {entry.filename!r}"
                    )
                (output_dir / entry.filename).write_bytes(archive.read(entry))
    except zipfile.BadZipFile as error:
        raise DistributionVerificationError(f"qualification artifact is not a valid zip archive: {error}") from error
    return verify_staged_bundle(output_dir)


def _run(command: Sequence[str], *, cwd: Path, env: Mapping[str, str] | None = None) -> str:
    completed = subprocess.run(command, cwd=cwd, env=env, text=True, capture_output=True, check=False)
    if completed.returncode:
        output = (completed.stdout + completed.stderr).strip()
        raise DistributionVerificationError(f"command failed ({' '.join(command)}):\n{output}")
    return completed.stdout


def smoke_wheel(wheel: Path, *, python: str = sys.executable) -> dict[str, str]:
    """Install and exercise one wheel in an isolated environment outside the checkout."""
    version = package_version()
    verify_wheel(wheel, version=version)
    with tempfile.TemporaryDirectory(prefix="citry-core-wheel-smoke-") as temporary:
        root = Path(temporary).resolve()
        venv = root / "venv"
        _run(["uv", "venv", str(venv), "--python", python], cwd=root)
        executable = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        _run(["uv", "pip", "install", "--python", str(executable), str(wheel.resolve())], cwd=root)
        env = dict(os.environ)
        for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
            env.pop(name, None)
        env["CITRY_CORE_EXPECTED_VERSION"] = version
        output = _run([str(executable), "-I", str(SMOKE_SCRIPT)], cwd=root, env=env)
        smoke: Any = json.loads(output)
        extension = Path(smoke["extension"]).resolve()
        if venv not in extension.parents:
            raise DistributionVerificationError(f"citry-core imported outside the smoke venv: {extension}")
        return {"wheel": wheel.name, "python": str(executable), "extension": str(extension)}


def smoke_sdist(sdist: Path, *, rust_toolchain: str) -> dict[str, Any]:
    """Rebuild the sdist with its declared MSRV and smoke the rebuilt wheel."""
    version = package_version()
    verify_sdist(sdist, version=version)
    with tempfile.TemporaryDirectory(prefix="citry-core-sdist-smoke-") as temporary:
        root = Path(temporary).resolve()
        output_dir = root / "dist"
        env = dict(os.environ)
        env["RUSTUP_TOOLCHAIN"] = rust_toolchain
        # --no-config hides the root build pins, so pass them as a hashed constraints file.
        constraints = build_constraints.export(root / "build-constraints.txt")
        _run(
            [
                "uv",
                "build",
                str(sdist.resolve()),
                "--wheel",
                "--out-dir",
                str(output_dir),
                "--no-config",
                "--no-build-logs",
                *build_constraints.constraint_args(constraints),
                "--config-setting",
                "maturin.build-args=--profile release-wheel",
            ],
            cwd=root,
            env=env,
        )
        wheels = sorted(output_dir.glob("*.whl"))
        if len(wheels) != 1:
            raise DistributionVerificationError(f"sdist rebuild produced {len(wheels)} wheels")
        return {
            "sdist": sdist.name,
            "rebuilt": verify_wheel(wheels[0], version=version),
            "smoke": smoke_wheel(wheels[0]),
        }


def _one(path_or_glob: str) -> Path:
    path = Path(path_or_glob)
    if path.is_file():
        return path.resolve()
    anchor = Path(path.anchor) if path.anchor else Path()
    matches = sorted(anchor.glob(str(path.relative_to(anchor))))
    if len(matches) != 1:
        raise DistributionVerificationError(f"expected one match for {path_or_glob!r}, found {len(matches)}")
    return matches[0].resolve()


def main(argv: Sequence[str] | None = None) -> int:
    """Run one distribution proof and print a machine-readable report."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    inventory = subparsers.add_parser("inventory")
    inventory.add_argument("--raw-dir", type=Path, required=True)
    inventory.add_argument("--output-dir", type=Path, required=True)
    wheel = subparsers.add_parser("smoke-wheel")
    wheel.add_argument("--wheel", required=True)
    wheel.add_argument("--python", default=sys.executable)
    check_wheel = subparsers.add_parser("check-wheel")
    check_wheel.add_argument("--wheel", required=True)
    bundle = subparsers.add_parser("check-bundle")
    bundle.add_argument("--bundle-dir", type=Path, required=True)
    promote = subparsers.add_parser("promote")
    promote.add_argument("--archive", type=Path, required=True)
    promote.add_argument("--artifact-digest", required=True)
    promote.add_argument("--output-dir", type=Path, required=True)
    sdist = subparsers.add_parser("smoke-sdist")
    sdist.add_argument("--sdist", required=True)
    sdist.add_argument("--rust-toolchain", default="1.100.0")
    args = parser.parse_args(argv)
    try:
        if args.command == "inventory":
            report = stage_and_verify(args.raw_dir.resolve(), args.output_dir.resolve())
        elif args.command == "smoke-wheel":
            report = smoke_wheel(_one(args.wheel), python=args.python)
        elif args.command == "check-wheel":
            report = verify_wheel(_one(args.wheel), version=package_version())
        elif args.command == "check-bundle":
            report = verify_staged_bundle(args.bundle_dir.resolve())
        elif args.command == "promote":
            report = promote_qualification_archive(
                args.archive.resolve(),
                expected_digest=args.artifact_digest,
                output_dir=args.output_dir.resolve(),
            )
        else:
            report = smoke_sdist(_one(args.sdist), rust_toolchain=args.rust_toolchain)
    # A malformed tag prefix or manifest version is reported like any other failure.
    except (DistributionVerificationError, release_links.ReleaseLinkError) as error:
        parser.exit(1, f"citry-core distribution verification failed: {error}\n")
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
