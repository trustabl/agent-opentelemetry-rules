"""Shared OpenLIT table definition for the chdb runners.

The DDL lives in openlit_schema.sql (OpenLIT assets/clickhouse-init.sh at commit
463a1c1b3cd72a94fab4155efe0f28d90d87fe95). Runners do `from openlit_schema import DDL`.
"""
from pathlib import Path

OPENLIT_COMMIT = "463a1c1b3cd72a94fab4155efe0f28d90d87fe95"
CHDB_VERSION = "4.5.1"  # pinned in requirements.txt too
DDL = (Path(__file__).resolve().parent / "openlit_schema.sql").read_text()
