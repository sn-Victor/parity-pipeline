"""Build the Parity master materials and lighting collection from code.

  M_Parity_Lit        Default Lit. Engine lighting, so it behaves like any game
                      material; the Maya viewport reimplements UE's Default Lit BRDF.
  M_Parity_Stylized   Unlit + Custom node running the *same generated HLSL* the Maya
                      viewport runs as GLSL, lit from MPC_ParityLighting: exact 1:1.
  MPC_ParityLighting  SunDirection, SunColor, SunIntensity, SkyColor, GroundColor, Exposure.
  PP_ParityTonemap    post process replacing Unreal's tonemapper with the viewports'
                      Parity_Tonemap (the same generated HLSL), at the rig's Exposure.

Parameter names are the USD contract names, so a Material Instance is filled
by copying the contract (parity_unreal.materials).
"""
from __future__ import annotations

import unreal

from parity.config import ProjectConfig

from . import CUSTOM_NODE_HLSL, CUSTOM_TONEMAP_HLSL
from .compat import MEL, EAL, get_or_create, log, set_props
from .textures import default_textures

MPC_VECTORS = {"SunDirection": (0.45, -0.5, 0.75), "SunColor": (1.0, 0.96, 0.9),
               "SkyColor": (0.35, 0.45, 0.65), "GroundColor": (0.15, 0.13, 0.12)}
MPC_SCALARS = {"SunIntensity": 3.2, "Exposure": -1.0}

SCALARS = {"metallic": 0.0, "roughness": 0.5, "specular": 0.5, "emissiveIntensity": 1.0,
           "rampSteps": 2.0, "rampSoftness": 0.08, "rimStrength": 0.0, "opacity": 1.0}
VECTORS = {"baseColor": (0.5, 0.5, 0.5), "emissiveColor": (0.0, 0.0, 0.0),
           "shadowTint": (0.35, 0.33, 0.45), "rimColor": (1.0, 1.0, 1.0), "uvTiling": (1.0, 1.0, 0.0)}


class _Graph:
    """Tiny helper to lay out and wire material expressions."""

    def __init__(self, material):
        self.m = material
        self.y = 0

    def node(self, cls, x=-600, **props):
        expr = MEL.create_material_expression(self.m, cls, x, self.y)
        self.y += 140
        set_props(expr, **props)
        return expr

    def scalar(self, name, x=-900):
        return self.node(unreal.MaterialExpressionScalarParameter, x, parameter_name=name,
                         default_value=SCALARS[name])

    def vector(self, name, x=-900):
        r, g, b = VECTORS[name]
        return self.node(unreal.MaterialExpressionVectorParameter, x, parameter_name=name,
                         default_value=unreal.LinearColor(r, g, b, 1.0))

    def texture(self, name, default, sampler, uv, x=-900):
        t = self.node(unreal.MaterialExpressionTextureSampleParameter2D, x, parameter_name=name,
                      texture=default, sampler_type=sampler)
        MEL.connect_material_expressions(uv, "", t, "UVs")
        return t

    def mul(self, a, a_out, b, b_out, x=-400):
        m = self.node(unreal.MaterialExpressionMultiply, x)
        MEL.connect_material_expressions(a, a_out, m, "A")
        MEL.connect_material_expressions(b, b_out, m, "B")
        return m

    def connect(self, expr, out, prop):
        MEL.connect_material_property(expr, out, prop)


def _inputs(g: _Graph):
    """The contract inputs shared by both masters."""
    tex = default_textures()
    tiling = g.vector("uvTiling", x=-1500)
    mask = g.node(unreal.MaterialExpressionComponentMask, -1300, r=True, g=True, b=False, a=False)
    MEL.connect_material_expressions(tiling, "", mask, "")
    coords = g.node(unreal.MaterialExpressionTextureCoordinate, -1500)
    uv = g.mul(coords, "", mask, "", x=-1150)

    base_tex = g.texture("baseColorTexture", tex["white_srgb"], unreal.MaterialSamplerType.SAMPLERTYPE_COLOR, uv)
    orm_tex = g.texture("ormTexture", tex["white_linear"], unreal.MaterialSamplerType.SAMPLERTYPE_MASKS, uv)
    nrm_tex = g.texture("normalTexture", tex["flat_normal"], unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL, uv)
    emi_tex = g.texture("emissiveTexture", tex["white_srgb"], unreal.MaterialSamplerType.SAMPLERTYPE_COLOR, uv)

    base = g.mul(g.vector("baseColor"), "", base_tex, "RGB")
    rough = g.mul(g.scalar("roughness"), "", orm_tex, "G")
    metal = g.mul(g.scalar("metallic"), "", orm_tex, "B")
    emissive = g.mul(g.mul(g.vector("emissiveColor"), "", g.scalar("emissiveIntensity"), ""), "", emi_tex, "RGB")
    # the contract: opacity multiplies the base colour texture's alpha (cut-outs, glass)
    opacity = g.mul(g.scalar("opacity"), "", base_tex, "A")
    return dict(base=base, rough=rough, metal=metal, ao=(orm_tex, "R"), normal=nrm_tex,
                specular=g.scalar("specular"), emissive=emissive, opacity=opacity)


def _connect_opacity(g: _Graph, i: dict) -> None:
    """Used by masked and translucent instances (their blend mode override);
    opaque ones ignore it."""
    g.connect(i["opacity"], "", unreal.MaterialProperty.MP_OPACITY)
    g.connect(i["opacity"], "", unreal.MaterialProperty.MP_OPACITY_MASK)


def build_lit(folder: str, force=False):
    mat, created = get_or_create("M_Parity_Lit", folder, unreal.Material, unreal.MaterialFactoryNew())
    if not created and not force:
        return mat
    MEL.delete_all_material_expressions(mat)
    g = _Graph(mat)
    i = _inputs(g)
    P = unreal.MaterialProperty
    g.connect(i["base"], "", P.MP_BASE_COLOR)
    g.connect(i["metal"], "", P.MP_METALLIC)
    g.connect(i["rough"], "", P.MP_ROUGHNESS)
    g.connect(i["specular"], "", P.MP_SPECULAR)
    g.connect(i["ao"][0], i["ao"][1], P.MP_AMBIENT_OCCLUSION)
    g.connect(i["normal"], "RGB", P.MP_NORMAL)
    g.connect(i["emissive"], "", P.MP_EMISSIVE_COLOR)
    _connect_opacity(g, i)
    MEL.recompile_material(mat)
    EAL.save_loaded_asset(mat)
    log(f"built {mat.get_path_name()}")
    return mat


def _custom_code(path: str = CUSTOM_NODE_HLSL) -> str:
    with open(path) as f:
        return "".join(line for line in f if not line.startswith("// GENERATED"))


def build_mpc(path: str):
    folder, name = path.rsplit("/", 1)
    mpc, _ = get_or_create(name, folder, unreal.MaterialParameterCollection,
                           unreal.MaterialParameterCollectionFactoryNew())
    vectors = []
    for pname, value in MPC_VECTORS.items():
        p = unreal.CollectionVectorParameter()
        set_props(p, parameter_name=pname, default_value=unreal.LinearColor(*value, 1.0))
        vectors.append(p)
    scalars = []
    for pname, value in MPC_SCALARS.items():
        p = unreal.CollectionScalarParameter()
        set_props(p, parameter_name=pname, default_value=value)
        scalars.append(p)
    set_props(mpc, vector_parameters=vectors, scalar_parameters=scalars)
    EAL.save_loaded_asset(mpc)
    return mpc


def build_stylized(folder: str, mpc, force=False):
    mat, created = get_or_create("M_Parity_Stylized", folder, unreal.Material, unreal.MaterialFactoryNew())
    if not created and not force:
        return mat
    MEL.delete_all_material_expressions(mat)
    set_props(mat, shading_model=unreal.MaterialShadingModel.MSM_UNLIT)
    g = _Graph(mat)
    i = _inputs(g)

    def coll(name):
        param = g.node(unreal.MaterialExpressionCollectionParameter, -1050, collection=mpc, parameter_name=name)
        if name not in MPC_VECTORS:
            return param
        # A vector parameter is float4 with alpha 1: normalising SunDirection as it
        # is gives a light vector of length 0.71, which moves every band and highlight.
        rgb = g.node(unreal.MaterialExpressionComponentMask, -900, r=True, g=True, b=True, a=False)
        MEL.connect_material_expressions(param, "", rgb, "")
        return rgb

    to_world = g.node(unreal.MaterialExpressionTransform, -600,
                      transform_source_type=unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_TANGENT,
                      transform_type=unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
    MEL.connect_material_expressions(i["normal"], "RGB", to_world, "")
    n = g.node(unreal.MaterialExpressionNormalize, -450)
    MEL.connect_material_expressions(to_world, "", n, "")
    sun_dir = g.node(unreal.MaterialExpressionNormalize, -450)
    MEL.connect_material_expressions(coll("SunDirection"), "", sun_dir, "")
    light = g.mul(coll("SunColor"), "", coll("SunIntensity"), "")
    up = g.node(unreal.MaterialExpressionConstant3Vector, -600, constant=unreal.LinearColor(0, 0, 1, 1))
    model = g.node(unreal.MaterialExpressionConstant, -600, r=1.0)  # stylized

    custom = g.node(unreal.MaterialExpressionCustom, 0, code=_custom_code(),
                    output_type=unreal.CustomMaterialOutputType.CMOT_FLOAT3, description="Parity_Shade")
    names = ["N", "V", "L", "Up", "LightColor", "SkyColor", "GroundColor", "BaseColor", "Metallic",
             "Roughness", "Specular", "AO", "Emissive", "ShadingModel", "RampSteps", "RampSoftness",
             "ShadowTint", "RimStrength", "RimColor"]
    ins = []
    for name in names:
        ci = unreal.CustomInput()
        ci.set_editor_property("input_name", name)
        ins.append(ci)
    set_props(custom, inputs=ins)
    sources = {
        "N": (n, ""), "V": (g.node(unreal.MaterialExpressionCameraVectorWS, -600), ""),
        "L": (sun_dir, ""), "Up": (up, ""), "LightColor": (light, ""),
        "SkyColor": (coll("SkyColor"), ""), "GroundColor": (coll("GroundColor"), ""),
        "BaseColor": (i["base"], ""), "Metallic": (i["metal"], ""), "Roughness": (i["rough"], ""),
        "Specular": (i["specular"], ""), "AO": i["ao"], "Emissive": (i["emissive"], ""),
        "ShadingModel": (model, ""), "RampSteps": (g.scalar("rampSteps"), ""),
        "RampSoftness": (g.scalar("rampSoftness"), ""), "ShadowTint": (g.vector("shadowTint"), ""),
        "RimStrength": (g.scalar("rimStrength"), ""), "RimColor": (g.vector("rimColor"), ""),
    }
    for name, (expr, out) in sources.items():
        MEL.connect_material_expressions(expr, out, custom, name)
    g.connect(custom, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    _connect_opacity(g, i)
    MEL.recompile_material(mat)
    EAL.save_loaded_asset(mat)
    log(f"built {mat.get_path_name()}")
    return mat


def build_tonemap(path: str, mpc, force=False):
    """Post process in the replacing-the-tonemapper slot: the linear scene
    colour (pre-exposure divided out) through Parity_Tonemap at the rig's
    Exposure, written as the final display image."""
    folder, name = path.rsplit("/", 1)
    mat, created = get_or_create(name, folder, unreal.Material, unreal.MaterialFactoryNew())
    if not created and not force:
        return mat
    MEL.delete_all_material_expressions(mat)
    set_props(mat, material_domain=unreal.MaterialDomain.MD_POST_PROCESS,
              blendable_location=unreal.BlendableLocation.BL_REPLACING_TONEMAPPER)
    g = _Graph(mat)
    scene = g.node(unreal.MaterialExpressionSceneTexture, -900,
                   scene_texture_id=unreal.SceneTextureId.PPI_POST_PROCESS_INPUT0)
    rgb = g.node(unreal.MaterialExpressionComponentMask, -750, r=True, g=True, b=True, a=False)
    MEL.connect_material_expressions(scene, "Color", rgb, "")
    pre = g.node(unreal.MaterialExpressionViewProperty, -750, property=unreal.MaterialExposedViewProperty.MEVP_PRE_EXPOSURE)
    linear = g.node(unreal.MaterialExpressionDivide, -550)
    MEL.connect_material_expressions(rgb, "", linear, "A")
    MEL.connect_material_expressions(pre, "", linear, "B")
    exposure = g.node(unreal.MaterialExpressionCollectionParameter, -750, collection=mpc, parameter_name="Exposure")
    custom = g.node(unreal.MaterialExpressionCustom, -250, code=_custom_code(CUSTOM_TONEMAP_HLSL),
                    output_type=unreal.CustomMaterialOutputType.CMOT_FLOAT3, description="Parity_Tonemap")
    ins = []
    for input_name in ("HDR", "ExposureEV"):
        ci = unreal.CustomInput()
        ci.set_editor_property("input_name", input_name)
        ins.append(ci)
    set_props(custom, inputs=ins)
    MEL.connect_material_expressions(linear, "", custom, "HDR")
    MEL.connect_material_expressions(exposure, "", custom, "ExposureEV")
    g.connect(custom, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    MEL.recompile_material(mat)
    EAL.save_loaded_asset(mat)
    log(f"built {mat.get_path_name()}")
    return mat


def build_all(force: bool = False, config: ProjectConfig | None = None):
    cfg = config or ProjectConfig()
    folder = cfg.master_lit.rsplit("/", 1)[0]
    mpc = build_mpc(cfg.lighting_mpc)
    return {"lit": build_lit(folder, force), "stylized": build_stylized(folder, mpc, force), "mpc": mpc,
            "tonemap": build_tonemap(cfg.tonemap_material, mpc, force)}
