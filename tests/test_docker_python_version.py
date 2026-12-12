"""Verify suite-owned Dockerfiles use python:3.13-slim.

Member-repo Dockerfiles (OPP/OL/ORF) are owned by their own repos and are no
longer present in the suite workspace since suite#502 (PyPI-consumer mode).
Member-Dockerfile checks are retained as explicit skips so they are not
silently deleted; restore them when member source trees are checked back in.
"""
import re
from pathlib import Path

import pytest

SUITE_ROOT = Path(__file__).resolve().parent.parent

MEMBER_DOCKERFILE_SKIP = (
    "Member-repo Dockerfiles (OPP/OL/ORF) belong to their own repos and are "
    "not present in the suite workspace since suite#502 (PyPI-consumer mode). "
    "Restore when member source trees are checked back in."
)

# Suite-owned Dockerfile(s) that remain in this repo.
SUITE_DOCKERFILES = [
    SUITE_ROOT / "docker" / "Dockerfile.test",
]

# Former member-repo Dockerfiles (owned by member repos since suite#502).
MEMBER_DOCKERFILES = [
    SUITE_ROOT / "Omni_Pre_Processor" / "Dockerfile",
    SUITE_ROOT / "Omni_Localizer" / "Dockerfile",
    SUITE_ROOT / "Omni_Re_Formatter" / "Dockerfile",
]

PYTHON_3_13_PATTERN = re.compile(r"FROM python:3\.13-slim")


def test_all_dockerfiles_use_python_3_13():
    """Every suite-owned Dockerfile must use python:3.13-slim as its base image.

    Member-repo Dockerfiles are covered by test_member_dockerfiles_use_python_3_13
    (skipped while member source trees are absent, suite#502).
    """
    failures = []

    for df_path in SUITE_DOCKERFILES:
        if not df_path.exists():
            failures.append(f"MISSING: {df_path}")
            continue

        content = df_path.read_text(encoding="utf-8")
        lines = content.splitlines()

        for i, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.startswith("FROM "):
                if not PYTHON_3_13_PATTERN.match(stripped):
                    failures.append(
                        f"{df_path}:{i}: expected 'python:3.13-slim' but got '{stripped}'"
                    )

    assert not failures, "\n".join(failures)


@pytest.mark.skip(reason=MEMBER_DOCKERFILE_SKIP)
def test_member_dockerfiles_use_python_3_13():
    """Member-repo Dockerfiles must use python:3.13-slim (owned by member repos)."""
    failures = []
    for df_path in MEMBER_DOCKERFILES:
        if not df_path.exists():
            failures.append(f"MISSING: {df_path}")
            continue
        content = df_path.read_text(encoding="utf-8")
        for i, line in enumerate(content.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("FROM ") and not PYTHON_3_13_PATTERN.match(stripped):
                failures.append(f"{df_path}:{i}: expected 'python:3.13-slim' but got '{stripped}'")
    assert not failures, "\n".join(failures)


@pytest.mark.skip(reason=MEMBER_DOCKERFILE_SKIP)
def test_non_root_user_added():
    """OPP and ORF Dockerfiles must have adduser + USER before ENTRYPOINT."""
    dockerfiles_with_nonroot = [
        SUITE_ROOT / "Omni_Pre_Processor" / "Dockerfile",
        SUITE_ROOT / "Omni_Re_Formatter" / "Dockerfile",
    ]

    for df_path in dockerfiles_with_nonroot:
        assert df_path.exists(), f"MISSING: {df_path}"
        content = df_path.read_text(encoding="utf-8")

        assert "RUN adduser --disabled-password --gecos '' oppuser" in content, (
            f"{df_path}: missing adduser for oppuser"
        )
        assert "USER oppuser" in content, (
            f"{df_path}: missing USER oppuser"
        )


@pytest.mark.skip(reason=MEMBER_DOCKERFILE_SKIP)
def test_orf_has_weasyprint_deps():
    """ORF Dockerfile must include WeasyPrint system dependencies."""
    orf_dockerfile = SUITE_ROOT / "Omni_Re_Formatter" / "Dockerfile"
    assert orf_dockerfile.exists(), "MISSING: Omni_Re_Formatter/Dockerfile"
    content = orf_dockerfile.read_text(encoding="utf-8")

    weasyprint_packages = [
        "libpango-1.0-0",
        "libpangocairo-1.0-0",
        "libcairo2",
        "libgdk-pixbuf-2.0-0",
    ]

    for pkg in weasyprint_packages:
        assert pkg in content, (
            f"ORF Dockerfile missing WeasyPrint dep: {pkg}"
        )
