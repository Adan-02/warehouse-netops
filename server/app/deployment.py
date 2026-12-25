"""Do not repurpose a simulation volume or relabel its data after a mode change."""
import os
from pathlib import Path
import re

LOCAL = "local-demo"
IDENTITY = ".warehouse-origin"


def identity():
    scene = os.environ.get("WAREHOUSE_SCENE", "legacy")
    instance = os.environ.get("WAREHOUSE_INSTANCE", "")
    demo = os.environ.get("DEMO_MODE", "false").lower() in ("true", "1")
    if scene == LOCAL:
        if not demo or not re.fullmatch("[0-9a-f]{32}", instance):
            raise ValueError("Invalid local simulation identity")
    elif scene != "legacy" or instance:
        raise ValueError("Unrecognized warehouse instance")
    return {"scene": scene, "instance_id": instance or None, "demo_mode": demo}


def check_volume(path, target):
    """Only a new, empty service directory may receive a new local identity."""
    folder = Path(path).parent
    marker = folder / IDENTITY
    if marker.is_symlink():
        raise ValueError("Unexpected origin link")
    if target["scene"] != LOCAL:
        if marker.exists():
            raise ValueError("Simulation data cannot be opened by another deployment")
        return
    expected = LOCAL + ":" + target["instance_id"] + "\n"
    folder.mkdir(parents=True, exist_ok=True)
    if not marker.exists():
        if any(folder.iterdir()):
            raise ValueError("Unclassified volume may contain historical data")
        with marker.open("x", encoding="ascii", newline="\n") as out:
            out.write(expected)
            out.flush()
            os.fsync(out.fileno())
    if marker.read_text(encoding="ascii") != expected or Path(path).is_symlink():
        raise ValueError("Dashboard volume belongs to another instance")
