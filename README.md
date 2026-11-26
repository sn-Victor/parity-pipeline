# Parity: a Maya → USD → Unreal pipeline where the viewport matches the game

Most DCC-to-engine pipelines move **geometry** and hope the look survives. Parity moves **meaning**:

- **Appearance.** One shading library is compiled into the Maya viewport shader, the Unreal material and a reference renderer, so a material looks the same in Maya as in-game. Automated GPU tests check this.
- **Game data.** Collision, Nanite, LOD groups, tags, physics, Blueprints and spawn points are authored in Maya, carried as typed USD attributes, and become real Unreal data on import.
- **Cinematics.** The shot camera, lens, focus pulls and frame range bake into a Level Sequence. A layered shot structure (layout / anim / lighting) keeps departments from overwriting each other.
- **Validation.** 37 rules catch what usually breaks between Maya and Unreal *before* import. They run with the same code in Maya, in Unreal and in CI, and many can fix the problem automatically and non-destructively.

![Material library rendered by the reference renderer](docs/images/material_library.png)

*Physically based (top) and stylized (bottom) materials, all from the same shading model.*

---

## How the pieces fit

```
                    shaders/src/parity_brdf.hlsli      ← the one shading model
                     │ build_shaders.py
     ┌───────────────┼──────────────────────────┬─────────────────────────┐
     ▼               ▼                          ▼                         ▼
 Maya VP2.0      Unreal Custom node        WebGL2 test harness     parity/shading/brdf.py
 (OGSFX/GLSL)    (HLSL, M_Parity_Stylized)  (GLSL ES, headless)      (NumPy reference)
     │                                          └──── compared pixel-for-pixel in CI ───┘
     │
 Maya: artist authors material + game_* attrs + rig + camera
     │  parity_maya.export  (mayaUSD + post-process + validate)
     ▼
 USD shot ── sh010.usda ─┬─ lighting.usda   UsdLux sun + hemisphere rig (parity:*)
                         ├─ anim.usda       camera, animation (UsdGeom, UsdSkel)
                         └─ layout.usda     references to assets, game:* data
     │  parity validate (CLI / CI / both DCCs)
     ▼
 Unreal: parity_unreal.import_shot
     USD Importer → meshes/actors · Parity contract → textures + Material Instances
     game:* → collision/Nanite/LOD/tags/physics/Blueprints/spawns
     rig → MPC + directional light + exposure · camera → Level Sequence
```

### The material contract
A Parity material is a `UsdShade.Material` with **two** networks:

| Output | Network | Who reads it |
|---|---|---|
| `outputs:parity:surface` | `ParityContract` shader (`info:id = ParityMaterial_v1`) holding the exact shading parameters | Maya, Unreal, reference renderer: the 1:1 path |
| `outputs:surface` | `UsdPreviewSurface` + `UsdUVTexture` network, using texture `scale`/`bias` so the scalars still multiply the maps | usdview, Houdini, any other USD tool: best effort |

Parameter names are identical everywhere: USD input, Maya shader uniform, Unreal material parameter. So moving a material between packages is a copy, not a translation.

### Two shading models, two honesty levels
- **Stylized** (`M_Parity_Stylized`): Unreal runs the *generated HLSL* from the same library the Maya viewport runs as GLSL, lit from `MPC_ParityLighting`. This is exactly 1:1 apart from the engine tonemapper.
- **Lit** (`M_Parity_Lit`): a normal Default Lit material, so it gets the engine's shadows, GI and skylight like any game asset. The Maya viewport reimplements UE's Default Lit BRDF (GGX, Smith joint visibility, Schlick Fresnel, `F0 = 0.08·Specular`, Karis EnvBRDF). The remaining difference is the engine's lighting, and the look-dev tools **measure** it rather than pretend it's zero.

### Game data
| USD attribute | Becomes in Unreal |
|---|---|
| `game:collision` = box / sphere / capsule / convex / complex | simple collision or complex-as-simple on the static mesh |
| `game:nanite`, `game:lodGroup` | Nanite settings, LOD group |
| `game:tags` | actor tags (`Door.Locked`, `Interactable`…) |
| `game:simulatePhysics`, `game:mass` | physics on the root component, mass override |
| `game:blueprint` = `/Game/…/BP_Door` | the mesh actor is replaced by that Blueprint at the same transform |
| `game:bp:<Property>` | sets an Instance Editable Blueprint variable (`game:bp:OpenAngle = 95`) |
| `game:spawnPoint` = player / enemy / item / objective | `PlayerStart` or a tagged `TargetPoint` |

In Maya these are plain attributes (`game_collision`, `game_bp_OpenAngle`), edited in a **Parity › Game Data** panel.

---

## Proof that the shaders match

`tests/test_shader_parity.py` runs the **generated GLSL** (the text that goes into the Maya OGSFX and the Unreal Custom node) on a GPU pipeline (WebGL2 in headless Chromium). It compares the result to the NumPy reference with CIEDE2000:

![Reference | GPU shader | ΔE heatmap](docs/images/gpu_parity.png)

*Left: NumPy reference. Middle: generated GLSL on the GPU. Right: ΔE2000 heatmap, scaled so that 0.5 ΔE (well below what the eye can see) would show bright. It is black because the largest difference across all nine library materials is 1/255, i.e. rounding.*

All targets are also compiled in CI with glslang: desktop GLSL 4.1 (Maya core profile), GLSL ES 3.0 and HLSL.

For the DCCs themselves there are look-dev captures. They render the same material-ball scene in Maya (`parity_maya.lookdev.check_material`) or Unreal (`parity_unreal.lookdev.capture_material`), and `parity compare … --mask-ball` reports ΔE2000, SSIM and PSNR with a heatmap.

## Validation

```
$ parity validate shots/sq01/sh020/sh020.usda --fix --fix-layer sh020_fixes.usda
```

![Validation report](docs/images/validation_report.png)

37 rules in 9 groups: stage (units, axis, fps, range, composition) · naming · geometry (UVs, normals vs. subdivision, budgets, topology) · transforms (mirroring, non-uniform scale on gameplay actors) · materials (contract, ranges, missing textures, colour spaces, PBR plausibility) · game data (unknown attributes with typo suggestions, values, types) · cameras (shot camera, lens, clipping, sub-frame keys, range) · skeletons (joint budget, skin weights, animation targets) · lighting.

`--fix-layer` writes the fixes into a new layer that sublayers the original, so **the artist's file is never touched**. `parity rules` lists every rule.

## CLI

```bash
pip install -e ".[dev]"
parity sample demo                                        # assets, textures, a layered shot and a broken shot
parity validate demo/shots/sq01/sh010/sh010.usda          # exit 1 on errors: use as a CI or publish gate
parity inspect  demo/shots/sq01/sh010/sh010.usda          # prim tree with materials and game data
parity diff     old.usda new.usda                         # semantic diff: keys, values, bindings, prims
parity bake-shot demo/shots/sq01/sh010/sh010.usda -o cam.json   # per-frame Unreal Cine Camera data
parity reference demo/shots/sq01/sh010/sh010.usda -o ref  # golden material balls + contact sheet
parity compare ref/MI_Crate.png capture.png --mask-ball --heatmap diff.png
parity gpu-check                                          # generated GLSL vs reference on the GPU
python shaders/build_shaders.py --check                   # regenerate + compile every shader target
pytest
```

## Maya setup
1. Maya 2023+ with the `mayaUsdPlugin` and `glslShader` plugins.
2. Put `maya/parity.mod` on `MAYA_MODULE_PATH` (it adds `maya/` and the repo root to `PYTHONPATH`), and append `maya/userSetup.py` to yours. A **Parity** menu appears.
3. **Create Lighting Rig**, then **Create Parity Material on Selection**. Work in Viewport 2.0 with colour management set to Raw for these shaders (they output display-ready sRGB).
4. Tag objects in **Game Data…** and use **Export Selection to USD…**, which runs the validator and writes `<file>.parity.html`.
5. Look-dev checks need `mayapy -m pip install numpy pillow`.

## Unreal setup (UE 5.1+)
1. Enable the **USD Importer** and **Python Editor Script Plugin** plugins.
2. Add `<repo>/unreal/Python` to *Project Settings › Python › Additional Paths*. On startup `init_unreal.py` adds **Tools › Parity**.
3. Run **Build Master Materials** once. Then:
   ```python
   import parity_unreal
   parity_unreal.import_shot(r"D:/proj/shots/sq01/sh010/sh010.usda")
   ```

## What is tested here, and what isn't
| Part | Status |
|---|---|
| Core library, validator, diff, camera/axis conversion, lighting, materials, config, CLI | 98 automated tests, run in CI |
| Shader library: GLSL, GLSL ES and HLSL compile; GPU output == reference | automated, in CI |
| Maya and Unreal packages | import-checked against stubbed `maya`/`unreal` modules; the pure logic in them (name mapping, prim paths, PNG writer) is unit-tested. **They have not yet been run inside Maya or Unreal.** Expect small API fixes per version; `compat.py` and the mayaUSD flag fallback exist for exactly this. |

Each Unreal-side transform comes from `parity.convert`. It reproduces the axis convention of Unreal's own USD importer and is tested against hundreds of random rotations. A spawned Blueprint or camera therefore lines up with geometry the engine imported itself.

## Layout
```
parity/            core (pure Python + pxr; NumPy only for shading/reference)
  schema.py        the contract: material inputs, game attributes, shot and rig attributes
  materials.py     author/read Parity materials (+ UsdPreviewSurface fallback)
  gamedata.py      game:* read/write/checks
  convert.py       USD → Unreal axes, units, rotators (no NumPy: runs in Maya/Unreal)
  cameras.py       shot info, camera bake, Euler unwrapping
  lighting.py      shared lighting rig as UsdLux
  validate/        rule engine + 37 rules, text/JSON/HTML reports, autofix
  diff.py          semantic stage diff
  shading/         NumPy BRDF port, reference renderer, ΔE2000/SSIM compare, WebGL harness
  sample.py        production-shaped sample data
shaders/           shared shading library + generator for every target
maya/parity_maya/  shader, rig, gamedata, export, lookdev, ui
unreal/Python/     parity_unreal: masters, materials, textures, gameplay, lighting, cinematics, importer, lookdev
docs/DESIGN.md     decisions and trade-offs
```
