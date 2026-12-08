"""Project configuration (parity.toml), shared by every tool in the pipeline."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass
class ProjectConfig:
    fps: float = 24.0
    meters_per_unit: float = 0.01          # centimetres, the Maya and Unreal default
    up_axis: str = "Y"                     # Maya default; Unreal's importer converts to Z-up
    prim_name_regex: str = r"^[A-Za-z][A-Za-z0-9_]*$"
    max_name_length: int = 64
    max_triangles_per_mesh: int = 200_000
    max_joints: int = 256
    max_influences: int = 8
    albedo_min: float = 0.012              # linear; ~sRGB 30
    albedo_max: float = 0.87               # linear; ~sRGB 240
    texture_roots: list[str] = field(default_factory=list)
    # the camera sensor width for formats that store only a field of view (glTF):
    # the lens is rebuilt on this sensor, so a camera made on it comes back exactly
    sensor_width_mm: float = 36.0
    # Unreal side
    content_root: str = "/Game/Parity"
    master_lit: str = "/Game/Parity/Materials/M_Parity_Lit"
    master_stylized: str = "/Game/Parity/Materials/M_Parity_Stylized"
    lighting_mpc: str = "/Game/Parity/Materials/MPC_ParityLighting"
    # "parity": the rig's post-process volume replaces Unreal's tonemapper with the
    # one the DCC viewports use (PP_ParityTonemap), so the game's final image is
    # theirs. "engine": keep Unreal's filmic tonemapper (a mean dE2000 of 3.5-15
    # from the viewports on the material library, measured in Unreal 5.8).
    unreal_tonemapper: str = "parity"
    tonemap_material: str = "/Game/Parity/Materials/PP_ParityTonemap"

    def __post_init__(self):
        if self.unreal_tonemapper not in ("parity", "engine"):
            raise ValueError(f"unreal_tonemapper must be 'parity' or 'engine', not {self.unreal_tonemapper!r}")

    @classmethod
    def load(cls, path: str | Path | None = None) -> ProjectConfig:
        """Load parity.toml. With no path, search the working directory upward."""
        if path is None:
            path = find_config()
            if path is None:
                return cls()
        data = load_toml(Path(path).read_text())
        flat: dict = {}
        for section in data.values():
            if isinstance(section, dict):
                flat.update(section)
        known = {f.name for f in fields(cls)}
        unknown = set(flat) - known
        if unknown:
            raise ValueError(f"{path}: unknown parity.toml keys: {', '.join(sorted(unknown))}")
        return cls(**flat)


def find_config(start: str | Path | None = None) -> Path | None:
    # Maya, Blender and Unreal callers pass os.path strings
    here = Path(start or Path.cwd()).resolve()
    for d in (here, *here.parents):
        candidate = d / "parity.toml"
        if candidate.is_file():
            return candidate
    return None


def load_toml(text: str) -> dict:
    """tomllib on Python 3.11+; otherwise a small parser for the subset parity.toml
    uses (Maya 2024 ships Python 3.10, Unreal 5.3 ships 3.9)."""
    try:
        import tomllib
        return tomllib.loads(text)
    except ImportError:
        return parse_toml_subset(text)


def parse_toml_subset(text: str) -> dict:
    """Sections, and key = value with strings, numbers, booleans and lists."""
    data: dict = {}
    section = data
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = data.setdefault(line[1:-1].strip(), {})
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if " #" in value and not value.startswith(('"', "'")):
            value = value.split(" #", 1)[0].strip()
        value = {"true": "True", "false": "False"}.get(value, value)
        section[key.strip()] = ast.literal_eval(value)
    return data
