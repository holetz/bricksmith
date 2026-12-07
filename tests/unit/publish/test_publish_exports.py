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
    # A fresh interpreter: another test of this process may already have imported pyspark.
    out = subprocess.run(
        [sys.executable, "-c", "import sys, bricksmith.publish; print('pyspark' in sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "False"
