"""Install the built wheel and sdist into clean environments and import every bricksmith module.

Usage: ``python scripts/verify_dist.py [--dist DIR] [--require-kernel]``. Without ``--dist`` the distributions
are built into a temporary directory. ``--require-kernel`` fails when the wheel or the sdist lacks the JVM feature
kernel JAR (CI builds it first with ``scripts/build_kernel.py``). Each artifact is installed alone, so heavy
integrations (Databricks SDK, Connect, bundles, MLflow, scikit-learn) are absent; every module must still import.
The source archive is built into a wheel first, and no bricksmith artifact is stored in the uv cache: uv keys a
local archive by its path, so each run from a new temporary directory would leave one more copy there.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

from bootstrap import ROOT

HEAVY = ("databricks", "pyspark", "mlflow", "sklearn")
KERNEL = "bricksmith/features/_jars/bricksmith-kernel.jar"
PROBE = """
import importlib, importlib.util, pkgutil, sys
import bricksmith
present = [m for m in {heavy!r} if importlib.util.find_spec(m) is not None]
if present:
    sys.exit("heavy integrations unexpectedly installed: " + ", ".join(present))
names = ["bricksmith"] + [m.name for m in pkgutil.walk_packages(bricksmith.__path__, "bricksmith.")]
for name in names:
    importlib.import_module(name)
loaded = [m for m in {heavy!r} if m in sys.modules]
if loaded:
    sys.exit("importing bricksmith loaded heavy modules: " + ", ".join(loaded))
for capability in ("dab", "registry", "mlops", "monitor"):
    importlib.import_module("bricksmith." + capability)
print(len(names), "modules imported")
"""


def run(*command: str | Path) -> None:
    """Run a command and fail loudly with its output."""
    result = subprocess.run([str(c) for c in command], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        sys.stderr.write(result.stdout + result.stderr)
        sys.exit(f"command failed: {' '.join(str(c) for c in command[:3])}")
    sys.stdout.write(result.stdout)


def venv_executable(env: Path, name: str) -> Path:
    """Return the path of ``name`` inside the virtual environment ``env`` on any platform."""
    if sys.platform == "win32":
        return env / "Scripts" / f"{name}.exe"
    return env / "bin" / name


def verify(artifact: Path, wheel: Path, workdir: Path) -> None:
    """Install ``wheel``, ``artifact`` or built from it, into a fresh environment and probe the imports with -I."""
    env = workdir / f"venv-{artifact.suffix.lstrip('.') or 'sdist'}"
    run("uv", "venv", "--quiet", "--python", f"{sys.version_info.major}.{sys.version_info.minor}", env)
    python = venv_executable(env, "python")
    # --no-cache keeps bricksmith out of the person's uv cache; it has no base dependencies to download again.
    run("uv", "pip", "install", "--quiet", "--no-cache", "--python", python, wheel)
    sys.stdout.write(f"{artifact.name}: ")
    run(python, "-I", "-c", PROBE.format(heavy=HEAVY))
    run(venv_executable(env, "bricksmith"), "context", "show")


def require_kernel(wheel: Path, sdist: Path) -> None:
    """Fail unless the wheel and the sdist both package the JVM feature kernel JAR."""
    with zipfile.ZipFile(wheel) as archive:
        in_wheel = KERNEL in archive.namelist()
    with tarfile.open(sdist) as archive:
        in_sdist = any(name.endswith(f"/src/{KERNEL}") for name in archive.getnames())
    missing = [a.name for a, present in ((wheel, in_wheel), (sdist, in_sdist)) if not present]
    if missing:
        sys.exit(f"{', '.join(missing)} do not package {KERNEL} (run scripts/build_kernel.py before building)")
    sys.stdout.write(f"{wheel.name} and {sdist.name}: package {KERNEL}\n")


def main() -> int:
    """Build (unless ``--dist`` is given) and verify the wheel and the source archive."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, help="directory that already holds one wheel and one sdist")
    parser.add_argument("--require-kernel", action="store_true", help="fail when the wheel lacks the kernel JAR")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        dist = args.dist or work / "dist"
        if args.dist is None:
            run("uv", "build", "--quiet", "--out-dir", dist, ROOT)
        wheels, sdists = sorted(dist.glob("*.whl")), sorted(dist.glob("*.tar.gz"))
        if len(wheels) != 1 or len(sdists) != 1:
            sys.exit(f"expected one wheel and one sdist in {dist}, found {len(wheels)} and {len(sdists)}")
        if args.require_kernel:
            require_kernel(wheels[0], sdists[0])
        # `uv build` takes the build backend from the shared cache and stores nothing of bricksmith there.
        run("uv", "build", "--quiet", "--wheel", "--out-dir", work / "from-sdist", sdists[0])
        (from_sdist,) = (work / "from-sdist").glob("*.whl")
        verify(wheels[0], wheels[0], work)
        verify(sdists[0], from_sdist, work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
