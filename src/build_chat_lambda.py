"""Build the chat Lambda's deployment package: build/chat-lambda.zip (backend build plan 4.6).

    uv run python -m src.build_chat_lambda
    terraform -chdir=infra/chat plan "-out=chat.tfplan"      # picks up the new zip by its hash

What goes in (and nothing else):
- the chat code: src/chat/*.py, src/graph_contract.py and src/storage.py (no tests, no
  pipeline code);
- the `chat` dependency group (FastAPI, uvicorn, ...), installed for the Lambda's platform:
  Linux on arm64 (Graviton, ~20% cheaper than x86), CPython 3.13, binary wheels only;
- run.sh, the handler the Lambda Web Adapter starts (it must be executable inside the zip).

boto3 is not packaged: the Lambda Python runtime already provides it (run.sh puts the runtime's
own directory on PYTHONPATH so the app can import it).

The zip is reproducible: files in sorted order with a fixed timestamp, so the same code gives a
byte-identical zip, the same hash, and Terraform plans "no changes" until something changes.
"""

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "build" / "chat-lambda.zip"
PYTHON_VERSION = "3.13"  # must match the Lambda runtime in infra/chat (python3.13)
# Must match architectures = ["arm64"]. glibc 2.28: the python3.13 runtime is Amazon Linux 2023
# (glibc 2.34), and pyarrow ships no older (manylinux2014) arm64 wheels.
PLATFORM = "aarch64-manylinux_2_28"
CODE = ["src/chat/*.py", "src/graph_contract.py", "src/storage.py"]
FIXED_TIME = (1980, 1, 1, 0, 0, 0)  # the earliest a zip can store

RUN_SH = """\
#!/bin/bash
# Started by the Lambda Web Adapter (handler = run.sh). Code and dependencies are in
# $LAMBDA_TASK_ROOT; boto3 comes from the runtime ($LAMBDA_RUNTIME_DIR).
export PYTHONPATH="$LAMBDA_TASK_ROOT:$LAMBDA_RUNTIME_DIR:$PYTHONPATH"
exec python -m uvicorn --factory src.chat.app:create_default_app \\
  --host 127.0.0.1 --port "${AWS_LWA_PORT:-8080}" --no-access-log
"""


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True, cwd=ROOT).stdout


def install_dependencies(target: Path) -> None:
    requirements = target.parent / "requirements.txt"
    requirements.write_text(
        run(
            "uv",
            "export",
            "--only-group",
            "chat",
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


def add(archive: zipfile.ZipFile, name: str, data: bytes, mode: int = 0o644) -> None:
    info = zipfile.ZipInfo(name, FIXED_TIME)
    info.external_attr = (0o100000 | mode) << 16  # a regular file with these Unix permissions
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, data)


def build() -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        deps = Path(tmp) / "deps"
        install_dependencies(deps)
        files: dict[str, bytes] = {}
        for path in sorted(deps.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                files[path.relative_to(deps).as_posix()] = path.read_bytes()
        for pattern in CODE:
            for path in sorted(ROOT.glob(pattern)):
                files[path.relative_to(ROOT).as_posix()] = path.read_bytes()

        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        tmp_zip = OUTPUT.with_suffix(".tmp")
        with zipfile.ZipFile(tmp_zip, "w") as archive:
            add(archive, "run.sh", RUN_SH.encode(), mode=0o755)
            for name in sorted(files):
                add(archive, name, files[name])
        shutil.move(tmp_zip, OUTPUT)
    return OUTPUT


def main() -> int:
    path = build()
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    code = [n for n in names if n.startswith("src/")]
    print(f"{path.relative_to(ROOT)}: {path.stat().st_size / 1e6:.1f} MB, {len(names)} files")
    print("code:", ", ".join(code))
    return 0


if __name__ == "__main__":
    sys.exit(main())
