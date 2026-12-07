"""The publish package exports its public names without importing a heavy integration."""

from __future__ import annotations

import subprocess
import sys

import bricksmith.publish as publish_package


def test_the_package_exports_publication_rollback_and_the_retention_declaration() -> None:
    for name in ("publish", "rollback", "Publisher", "load_min_retention_days", "build_publish_plan"):
        assert name in publish_package.__all__
        assert hasattr(publish_package, name)


def test_importing_the_package_loads_no_spark() -> None:
    # A fresh interpreter: the shared test process has already imported Spark through other test modules.
    code = 'import sys, bricksmith.publish\nassert "pyspark" not in sys.modules, "pyspark imported eagerly"'
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
