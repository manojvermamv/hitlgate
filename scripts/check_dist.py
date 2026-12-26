"""Smoke-test the release files with pip and uv outside the source tree."""

import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

DIST = Path(__file__).resolve().parents[1] / "dist"


def check(artifact: Path, installer: str) -> str:
    print(f"Checking {artifact.name} with {installer}", flush=True)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HITL_", "TELEGRAM_", "PYTHONPATH", "VIRTUAL_ENV"))}

        def run(*args):
            return subprocess.check_output(args, cwd=root, env=env, text=True).strip()

        target = root / "env"
        venv.EnvBuilder(with_pip=installer == "pip").create(target)
        windows = os.name == "nt"
        scripts = target / ("Scripts" if windows else "bin")
        python = scripts / ("python.exe" if windows else "python")
        cli = scripts / ("hitl.exe" if windows else "hitl")
        if installer == "pip":
            run(python, "-m", "pip", "install", artifact)
            run(python, "-m", "pip", "check")
        else:
            run("uv", "pip", "install", "--python", python, artifact)
            run("uv", "pip", "check", "--python", python)
        version = run(python, "-I", "-c",
                      "from importlib.metadata import version; print(version('hitlgate'))")
        expected = f"hitl {version}"
        if run(cli, "--version") != expected or run(python, "-m", "hitlgate", "--version") != expected:
            sys.exit("CLI and package versions differ")
        run(cli, "setup", "--help")
        run(cli, "doctor", "--mode", "local")
        run(cli, "pending")
        return version


if __name__ == "__main__":
    wheels = list(DIST.glob("*.whl"))
    sources = list(DIST.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sources) != 1:
        sys.exit("Build exactly one wheel and one source archive in dist/ first.")
    versions = {check(file, installer) for installer in ("pip", "uv") for file in wheels + sources}
    if len(versions) != 1:
        sys.exit("Release versions differ")
    version = versions.pop()
    tag = os.environ.get("RELEASE_TAG")
    if tag and tag != f"v{version}":
        sys.exit(f"Release tag {tag} does not match installed version {version}")
    print(f"All installs passed for hitlgate {version}")
