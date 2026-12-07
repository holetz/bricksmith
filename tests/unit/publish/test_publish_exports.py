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
    """Checked in a fresh interpreter: ``sys.modules`` of this process holds whatever earlier tests imported."""
    code = "import sys, bricksmith.publish; sys.exit(1 if 'pyspark' in sys.modules else 0)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
