"""The Parity data contract: the attributes that ride along in USD.

Three namespaces, each owned by one part of the pipeline:

  parity:*        material contract, shot metadata, lighting rig
  game:*          gameplay data that becomes real Unreal data on import
  game:bp:*       free-form Blueprint property overrides (game:bp:MaxHealth = 250)

Everything else in the file is plain USD (UsdGeom, UsdShade, UsdSkel, UsdLux),
so any USD tool (usdview, Houdini, Omniverse...) can still open it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from pxr import Sdf

SCHEMA_VERSION = 1

# ----------------------------------------------------------------------------
# Material contract
# ----------------------------------------------------------------------------
PARITY_RENDER_CONTEXT = "parity"            # Material outputs:parity:surface
PARITY_SHADER_ID = "ParityMaterial_v1"      # info:id of the contract shader

SHADING_MODELS = ("lit", "stylized")
OPACITY_MODES = ("opaque", "masked", "translucent")
NORMAL_CONVENTIONS = ("opengl", "directx")


@dataclass(frozen=True)
class MaterialInput:
    name: str
    type: Any                      # Sdf.ValueTypeName
    default: Any
    lo: float | None = None        # inclusive valid range (scalars / colour channels)
    hi: float | None = None
    color_space: str | None = None  # textures only: "sRGB" or "raw"
    doc: str = ""


MATERIAL_INPUTS: tuple[MaterialInput, ...] = (
    MaterialInput("shadingModel", Sdf.ValueTypeNames.Token, "lit", doc="lit | stylized"),
    MaterialInput("baseColor", Sdf.ValueTypeNames.Color3f, (0.5, 0.5, 0.5), 0.0, 1.0, doc="linear"),
    MaterialInput("baseColorTexture", Sdf.ValueTypeNames.Asset, "", color_space="sRGB"),
    MaterialInput("metallic", Sdf.ValueTypeNames.Float, 0.0, 0.0, 1.0),
    MaterialInput("roughness", Sdf.ValueTypeNames.Float, 0.5, 0.0, 1.0),
    MaterialInput("specular", Sdf.ValueTypeNames.Float, 0.5, 0.0, 1.0, doc="UE Specular; F0 = 0.08*specular"),
    MaterialInput("ormTexture", Sdf.ValueTypeNames.Asset, "", color_space="raw",
                  doc="R=ambient occlusion, G=roughness, B=metallic (multiplies the scalars)"),
    MaterialInput("normalTexture", Sdf.ValueTypeNames.Asset, "", color_space="raw"),
    MaterialInput("normalConvention", Sdf.ValueTypeNames.Token, "opengl", doc="opengl (Maya) | directx (UE)"),
    MaterialInput("emissiveColor", Sdf.ValueTypeNames.Color3f, (0.0, 0.0, 0.0), 0.0, 1.0),
    MaterialInput("emissiveIntensity", Sdf.ValueTypeNames.Float, 1.0, 0.0, 1000.0),
    MaterialInput("emissiveTexture", Sdf.ValueTypeNames.Asset, "", color_space="sRGB"),
    MaterialInput("opacity", Sdf.ValueTypeNames.Float, 1.0, 0.0, 1.0,
                  doc="multiplies the base colour texture's alpha (masked / translucent modes)"),
    MaterialInput("opacityMode", Sdf.ValueTypeNames.Token, "opaque", doc="opaque | masked | translucent"),
    MaterialInput("opacityMaskClip", Sdf.ValueTypeNames.Float, 0.333, 0.0, 1.0),
    MaterialInput("uvTiling", Sdf.ValueTypeNames.Float2, (1.0, 1.0), 0.001, 1000.0),
    MaterialInput("rampSteps", Sdf.ValueTypeNames.Float, 2.0, 1.0, 16.0),
    MaterialInput("rampSoftness", Sdf.ValueTypeNames.Float, 0.08, 0.0, 0.5),
    MaterialInput("shadowTint", Sdf.ValueTypeNames.Color3f, (0.35, 0.33, 0.45), 0.0, 1.0),
    MaterialInput("rimStrength", Sdf.ValueTypeNames.Float, 0.0, 0.0, 10.0),
    MaterialInput("rimColor", Sdf.ValueTypeNames.Color3f, (1.0, 1.0, 1.0), 0.0, 1.0),
    MaterialInput("unrealMaster", Sdf.ValueTypeNames.String, "",
                  doc="optional override of the Unreal parent material for this instance"),
)
MATERIAL_INPUTS_BY_NAME = {i.name: i for i in MATERIAL_INPUTS}
# the texture slots, in contract order (the order DCC shaders bind their samplers)
TEXTURE_INPUTS = tuple(i.name for i in MATERIAL_INPUTS if i.type == Sdf.ValueTypeNames.Asset)
TOKEN_CHOICES = {
    "shadingModel": SHADING_MODELS,
    "opacityMode": OPACITY_MODES,
    "normalConvention": NORMAL_CONVENTIONS,
}

# ----------------------------------------------------------------------------
# Gameplay data
# ----------------------------------------------------------------------------
GAME_NS = "game"
GAME_BP_NS = "game:bp"

COLLISION_TYPES = ("none", "box", "sphere", "capsule", "convex", "complex")
SPAWN_TYPES = ("none", "player", "enemy", "item", "objective")
# Unreal's built-in static mesh LOD groups
LOD_GROUPS = ("None", "LevelArchitecture", "SmallProp", "LargeProp", "Deco",
              "Vista", "Foliage", "HighDetail")


def _ue_object_path(value: str) -> str | None:
    if not value.startswith(("/Game/", "/Script/", "/Engine/")):
        return "must be an Unreal object path starting with /Game/, /Engine/ or /Script/ (e.g. /Game/BP/BP_Door)"
    if " " in value:
        return "must not contain spaces"
    return None


def _choice(choices: tuple[str, ...]) -> Callable[[Any], str | None]:
    def check(value):
        return None if value in choices else f"must be one of {', '.join(choices)}"
    return check


def _positive(value) -> str | None:
    return None if value > 0 else "must be > 0"


def _tags(value) -> str | None:
    for tag in value:
        if not tag or any(c.isspace() for c in tag):
            return f"gameplay tag {tag!r} must be non-empty with no spaces (e.g. Door.Locked)"
    return None


@dataclass(frozen=True)
class GameAttr:
    name: str                      # full attribute name, e.g. game:collision
    type: Any
    default: Any
    check: Callable[[Any], str | None] | None = None
    doc: str = ""
    applies_to: str = "any"        # "any" | "mesh" (needs a mesh asset) | "xform"


GAME_ATTRS: tuple[GameAttr, ...] = (
    GameAttr("game:blueprint", Sdf.ValueTypeNames.String, "", _ue_object_path,
             "Spawn this Blueprint class at the prim's transform instead of a plain mesh actor"),
    GameAttr("game:collision", Sdf.ValueTypeNames.Token, "none", _choice(COLLISION_TYPES),
             "Simple collision to generate on the static mesh", "mesh"),
    GameAttr("game:nanite", Sdf.ValueTypeNames.Bool, False, None, "Enable Nanite on the static mesh", "mesh"),
    GameAttr("game:lodGroup", Sdf.ValueTypeNames.Token, "None", _choice(LOD_GROUPS),
             "Unreal static mesh LOD group", "mesh"),
    GameAttr("game:castShadow", Sdf.ValueTypeNames.Bool, True, None, "Actor casts dynamic shadows"),
    GameAttr("game:simulatePhysics", Sdf.ValueTypeNames.Bool, False, None, "Simulate physics on spawn"),
    GameAttr("game:mass", Sdf.ValueTypeNames.Float, 0.0, _positive, "Mass override in kg (0 = auto)"),
    GameAttr("game:tags", Sdf.ValueTypeNames.StringArray, [], _tags,
             "Actor tags / gameplay tags, e.g. ['Interactable', 'Door.Locked']"),
    GameAttr("game:spawnPoint", Sdf.ValueTypeNames.Token, "none", _choice(SPAWN_TYPES),
             "Marks an empty transform as a spawn location", "xform"),
)
GAME_ATTRS_BY_NAME = {a.name: a for a in GAME_ATTRS}
# token attributes and their allowed values (menus in the DCC panels)
GAME_TOKEN_CHOICES = {"game:collision": COLLISION_TYPES, "game:lodGroup": LOD_GROUPS,
                      "game:spawnPoint": SPAWN_TYPES}

# ----------------------------------------------------------------------------
# Shots and lighting rig
# ----------------------------------------------------------------------------
SHOT_CAMERA_ATTR = "parity:shotCamera"   # bool on the Camera prim used for the cut
SHOT_LAYER_KEY = "parity"                # customLayerData dictionary key
PROVENANCE_KEY = "paritySource"          # customLayerData: the DCC a Parity export came from
# customLayerData["parity"] = {"shot": "sh010", "sequence": "sq01",
#                              "schemaVersion": 1, "camera": "/World/Cameras/shotCam"}

SUN_ATTR = "parity:sun"                  # bool on the UsdLux.DistantLight that is the sun
SKY_COLOR_ATTR = "parity:skyColor"       # color3f on a DomeLight (hemisphere ambient)
GROUND_COLOR_ATTR = "parity:groundColor"
EXPOSURE_ATTR = "parity:exposure"        # float EV on the DomeLight (viewport/lookdev)


@dataclass
class LightingRig:
    """The lighting every Parity renderer shares (viewport, lookdev, reference)."""
    sun_direction: tuple[float, float, float] = (0.4, 0.8, 0.45)   # towards the light, world space
    sun_color: tuple[float, float, float] = (1.0, 0.96, 0.9)
    sun_intensity: float = 3.0
    sky_color: tuple[float, float, float] = (0.35, 0.45, 0.65)
    ground_color: tuple[float, float, float] = (0.15, 0.13, 0.12)
    exposure: float = -1.0              # EV; the ACES fit expects ~-0.7 EV of pre-exposure
    sun_angle: float = 0.53             # degrees: the sun disk's diameter (UsdLux angle, Unreal LightSourceAngle)
    extra: dict = field(default_factory=dict)
