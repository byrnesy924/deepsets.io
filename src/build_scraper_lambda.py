"""Build the scraper Lambdas' package: build/scraper-lambda.zip (scraper design, stage 4).

    uv run python -m src.build_scraper_lambda
    terraform -chdir=infra/pipeline plan "-out=pipeline.tfplan"    # picks up the zip by its hash

One zip for the three handlers in ``src/scrapers/aws_lambda.py`` (plan, fetch, commit):
- the 1001tracklists scraper code (no ryser.id / Brizm / track parser), ``src/storage.py`` and
  ``src/utils/data_loading.py``, plus ``src/scrapers/_build_info.json`` (the git commit, since
  a Lambda has no git) for the run manifests;
- the ``scraper`` dependency group (pandas, pyarrow, requests, BeautifulSoup) at the locked
  versions, for Linux arm64, CPython 3.13, binary wheels only;
- trimmed to fit Lambda's 250 MB unzipped limit: test suites, C/C++ headers and Cython
  sources, and pyarrow's Flight RPC (never imported) are left out (~255 MB -> ~195 MB).

boto3 is not packaged: the Lambda runtime provides it. Like the chat build, the zip is
reproducible (sorted files, fixed timestamps), so Terraform sees no change until code changes.
"""

import fnmatch
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from src.build_chat_lambda import FIXED_TIME, add  # noqa: F401  (FIXED_TIME used by add)
from src.silver import git_revision

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "build" / "scraper-lambda.zip"
PYTHON_VERSION = "3.13"  # must match runtime = "python3.13" in infra/pipeline/scraper.tf
PLATFORM = "aarch64-manylinux_2_28"  # architectures = ["arm64"]; AL2023 has glibc 2.34
LAMBDA_LIMIT_MB = 250
CODE = [
    "src/__init__.py",
    "src/storage.py",
    "src/utils/__init__.py",
    "src/utils/data_loading.py",
    "src/scrapers/__init__.py",
    "src/scrapers/aws_lambda.py",
    "src/scrapers/bronze_store.py",
    "src/scrapers/cli.py",
    "src/scrapers/http.py",
    "src/scrapers/models.py",
    "src/scrapers/platforms.py",
    "src/scrapers/quality.py",
    "src/scrapers/recheck.py",
    "src/scrapers/sites/__init__.py",
    "src/scrapers/sites/onethousandone.py",
]
BUILD_INFO = "src/scrapers/_build_info.json"
# Paths inside the installed dependencies that are never imported at run time.
TRIM = [
    "*/tests/*",
    "pyarrow/include/*",
    "pyarrow/src/*",
    "*.pyx",
    "*.pxd",
    "*.pxi",
    "*.h",
    "*.hpp",
    "*.cc",
    "pyarrow/*flight*",
    "*/__pycache__/*",
]


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True, cwd=ROOT).stdout


def install_dependencies(target: Path) -> None:
    requirements = target.parent / "requirements.txt"
    requirements.write_text(
        run(
            "uv",
            "export",
            "--only-group",
            "scraper",
            "--no-hashes",
            "--no-emit-project",
            "--format",
            "requirements-txt",
        ),  # fmt: skip
        encoding="utf-8",
    )
    run(
        "uv", "pip", "install", "--quiet",
        "--target", str(target),
        "--python-platform", PLATFORM,
        "--python-version", PYTHON_VERSION,
        "--only-binary", ":all:",
        "-r", str(requirements),
    )  # fmt: skip


def trimmed(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in TRIM)


def build() -> tuple[Path, int]:
    """Write the zip; returns its path and the unzipped size in bytes."""
    with tempfile.TemporaryDirectory() as tmp:
        deps = Path(tmp) / "deps"
        install_dependencies(deps)
        files: dict[str, bytes] = {}
        for path in sorted(deps.rglob("*")):
            name = path.relative_to(deps).as_posix()
            if path.is_file() and not trimmed(name):
                files[name] = path.read_bytes()
        for name in CODE:
            files[name] = (ROOT / name).read_bytes()
        revision = git_revision()
        if revision.get("gitDirty"):
            print("warning: src/ has uncommitted changes; the manifests will say gitDirty")
        files[BUILD_INFO] = json.dumps(revision, sort_keys=True).encode()

        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        tmp_zip = OUTPUT.with_suffix(".tmp")
        with zipfile.ZipFile(tmp_zip, "w") as archive:
            for name in sorted(files):
                add(archive, name, files[name])
        shutil.move(tmp_zip, OUTPUT)
    return OUTPUT, sum(len(data) for data in files.values())


def main() -> int:
    path, unzipped = build()
    size_mb, unzipped_mb = path.stat().st_size / 1e6, unzipped / 1e6
    print(f"{path.relative_to(ROOT)}: {size_mb:.1f} MB zipped, {unzipped_mb:.0f} MB unzipped")
    if unzipped_mb >= LAMBDA_LIMIT_MB:
        print(f"ERROR: over Lambda's {LAMBDA_LIMIT_MB} MB unzipped limit")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
