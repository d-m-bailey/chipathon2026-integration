# Compatibility entry point for KLayout batch invocation.
from pathlib import Path
import runpy

runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "src/chipathon2026_integration/klayout_gds_inspect.py"),
    init_globals=globals(),
)
