# Parity: a Maya / Blender → USD → Unreal pipeline where the viewport matches the game

Most DCC-to-engine pipelines move **geometry** and hope the look survives. Parity moves **meaning**:

- **Appearance.** One shading library is compiled into the Maya viewport shader, Blender's viewport (a "Parity" render engine), the Unreal material and a reference renderer, so a material looks the same in Maya and Blender as in-game. Automated GPU tests check this.
- **Game data.** Collision, Nanite, LOD groups, tags, physics, Blueprints and spawn points are authored in Maya or Blender, carried as typed USD attributes, and become real Unreal data on import.
- **Two DCCs, one contract.** Maya and Blender share a single publish step, so the same scene authored in either gives Unreal *identical* data. `parity match` proves it on any two files, and files move Maya ↔ Blender in both directions.
- **Any other DCC.** `parity ingest` brings in USD written by any exporter (any units, up axis or layout; MaterialX, UsdPreviewSurface or MDL OmniPBR materials; any exporter's light conventions), or FBX, glTF, OBJ, Alembic, STL and PLY through Blender, and lands it on the same data a native Parity export gives Unreal. Separate roughness/metallic maps are packed into the ORM texture Unreal's masters read. After import, Unreal checks the level against the file.
- **Cinematics.** The shot camera, lens, focus pulls and frame range bake into a Level Sequence. A layered shot structure (layout / anim / lighting) keeps departments from overwriting each other.
- **Validation.** 39 rules catch what usually breaks between a DCC and Unreal *before* import. They run with the same code in Maya, Blender, Unreal and CI, and many can fix the problem automatically and non-destructively.

![Material library rendered by the reference renderer](docs/images/material_library.png)

*Physically based (top) and stylized (bottom) materials, all from the same shading model.*

---

## How the pieces fit

```
                    shaders/src/parity_brdf.hlsli      ← the one shading model
                     │ build_shaders.py
     ┌───────────────┬───────────────┼──────────────────────────┬─────────────────────────┐
     ▼               ▼               ▼                          ▼                         ▼
 Maya VP2.0     Blender viewport  Unreal Custom node        WebGL2 test harness     parity/shading/brdf.py
 (OGSFX/GLSL)   (GLSL, any GPU    (HLSL, M_Parity_Stylized)  (GLSL ES, headless)      (NumPy reference)
     │           backend)                                       └── compared with ΔE2000 in CI ──┘
     │               │
 Maya: material,  Blender: material, game data panel, Parity sun, camera
 game_* attrs,       │  parity_blender.export (native USD export)
 rig, camera         │
     │  parity_maya.export (mayaUSD)
     └───────┬───────┘
             ▼  parity.publish: ONE post-process for every DCC
                rebase to project units/axes · contract · canonical game data · shot · rig
             ▼  (validate · `parity match maya.usda blender.usda` → identical for Unreal)
 USD shot ── sh010.usda ─┬─ lighting.usda   UsdLux sun + hemisphere rig (parity:*)
                         ├─ anim.usda       camera, animation (UsdGeom, UsdSkel)
                         └─ layout.usda     references to assets, game:* data
     │  parity validate (CLI / CI / both DCCs)
     ▼
 Unreal: parity_unreal.import_shot
     USD Importer → meshes/actors · Parity contract → textures + Material Instances
     game:* → collision/Nanite/LOD/tags/physics/Blueprints/spawns
     rig → MPC + directional light + sky light + exposure · camera → Level Sequence
```

### The material contract
A Parity material is a `UsdShade.Material` with **two** networks:

| Output | Network | Who reads it |
|---|---|---|
| `outputs:parity:surface` | `ParityContract` shader (`info:id = ParityMaterial_v1`) holding the exact shading parameters | Maya, Blender, Unreal, reference renderer: the 1:1 path |
| `outputs:surface` | `UsdPreviewSurface` + `UsdUVTexture` network, using texture `scale`/`bias` so the scalars still multiply the maps | usdview, Houdini, any other USD tool: best effort |

Parameter names are identical everywhere: USD input, Maya shader uniform, Blender material property (`mat.parity.baseColor`), Unreal material parameter. So moving a material between packages is a copy, not a translation. Blender materials that aren't Parity materials still export: their Principled BSDF is converted (its conventions line up with Unreal's: Specular IOR Level 0.5 at IOR 1.5 is F0 = 0.04 = 0.08 × 0.5).

### Two shading models, two honesty levels
- **Stylized** (`M_Parity_Stylized`): Unreal runs the *generated HLSL* from the same library the Maya viewport runs as GLSL, lit from `MPC_ParityLighting`. Rendered in Unreal 5.8, its shading matches the reference to a mean ΔE2000 of 0.2 at most (see [Proof that the shaders match](#proof-that-the-shaders-match)), and 0.4–0.6 in Unreal's game frame.
- **Lit** (`M_Parity_Lit`): a normal Default Lit material, so it gets the engine's shadows, GI and skylight like any game asset. The Maya viewport reimplements UE's Default Lit BRDF (GGX, Smith joint visibility, Schlick Fresnel, `F0 = 0.08·Specular`, Karis EnvBRDF). Reflections of the rig's hemisphere keep its horizon sharp and blur it with the GGX lobe, as Unreal's prefiltered sky light does (the split-sum prefilter of a sky-over-ground environment, fitted to the numerically prefiltered lobe). The remaining difference is the engine's lighting, and the look-dev tools **measure** it rather than pretend it's zero: in Unreal 5.8, dielectrics match to a mean ΔE2000 of 0.5, chrome to 0.9 and gold to 2.2.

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

In Maya these are plain attributes (`game_collision`, `game_bp_OpenAngle`), edited in a **Parity › Game Data** panel. In Blender they are object properties with the same fields (Object properties › **Parity Game Data**, or the **Parity** sidebar tab), with typed Blueprint overrides (float / int / bool / string / vector). Both DCCs write game data in one canonical form, with schema defaults dropped (`parity.gamedata.canonical`), so the same tagging produces the same USD whichever panel it came from.

---

## Proof that Blender and Maya hand Unreal the same data

"1:1" is defined by a **manifest**: what Unreal will receive, in Unreal's own units and axes. That covers every actor's transform (cm, Rotator, scale), mesh size in cm, triangle count and material slots, game data, resolved material parameters and their master, every light (intensity in the form Unreal reads it, colour, size in cm, cone, sun angle), the lighting rig, and the baked Cine Camera. Two exports give Unreal the same data exactly when their manifests match, whatever DCC, exporter, up axis or units produced them:

```
$ parity match exports/crate_maya.usda exports/crate_blender.usda
MATCH: ... give Unreal the same actors, materials, game data, lighting and camera
```

Two things make this hold by construction rather than by luck:

- **One publish step.** `parity.publish.post_process` authors the contract, game data, shot metadata and rig for *every* DCC. The Maya and Blender exporters only tidy up after their own USD exporter and translate their scene into a `PublishSpec`.
- **Baking, not wrapping.** Blender works Z-up in metres. Its own USD exporter "converts" by putting `rotate(-90) scale(100)` on the root prims, which looks right in a viewer. But Unreal then imports meshes 100× too small on actors scaled by 100, which breaks collision, physics mass and Blueprint spawn scale. `parity.rebase` bakes the change into points, normals, transforms, cameras, lights and skeletons instead, so a Blender export is indistinguishable from a Maya one. The validator flags the wrapped form (X003), and the S002/S003 autofixes use the same rebase.

`blender/tests/run_blender_tests.py` runs inside Blender (4.5 LTS and 5.3, headless) and checks:

| Check | Result |
|---|---|
| A Blender scene (hierarchy, multi-material mesh, game data, Blueprint overrides, spawn point, animated camera with DOF, rig) exports to the **same manifest as the same scene built by hand Maya-style** (Y-up, cm, TRS ops; not via `rebase`) | match |
| The sample's Maya-authored assets (crate, door, lamp) imported into Blender and exported again | match, for every asset |
| Blender → USD → Blender → USD | lossless, shot camera included |
| The viewport shader on Blender's GPU vs the NumPy reference, 9 library materials | worst max ΔE2000 1.23 (OpenGL and Vulkan) |
| F12 render through Blender's colour management | mean ΔE2000 0.28 |
| The interactive viewport (Rendered shading, Parity engine, screenshot), `run_viewport_test.py` | mean ΔE2000 0.33 (4.5) / 0.40 (5.3) |

## Models from any other DCC: `parity ingest`

```
$ parity ingest houdini_crate.usdz -o assets/crate.usda      # any USD
$ parity ingest max_export.fbx -o assets/crate.usda          # FBX, glTF/GLB, OBJ, Alembic, STL, PLY: through Blender
```

Files the Parity packages didn't write are brought to the contract at the door, so Unreal receives the same data as from a native export:

1. **Structure.** An Xform holding only an untransformed shape (how most exporters write an object) becomes one prim, so Unreal makes one actor and the game data sits on the mesh itself. An exporter's generated root group is dissolved, and prim names Unreal can't use are fixed.
2. **Units and axes.** A root `rotate(-90) scale(100)` wrapper is baked into the data (also the validator's X003 fix), then the file's units and up axis are baked into the project's.
3. **Materials.** Whatever network the material has becomes the contract *with its textures*:
   - **MaterialX** (Houdini/Karma, Maya LookdevX, Blender's MaterialX export): `open_pbr_surface`, `standard_surface`, `gltf_pbr` and `UsdPreviewSurface` nodes, through node graphs, channel extracts, type conversions, constant multipliers, `invert` (gloss maps), `place2d`/`tiledimage` tiling and normal maps.
   - **UsdPreviewSurface** (3ds Max, Cinema 4D, the stock Blender/Maya exporters).
   - **MDL OmniPBR** (Omniverse), including its texture influences and ORM mode.

   Occlusion, roughness and metallic in separate maps, in other channels, inverted (smoothness) or flagged sRGB are **packed into one ORM texture** next to the output (`textures/T_Crate_ORM.png`, named after the maps), so Unreal gets the maps instead of a slider value. A glTF metal/roughness texture is used as it is when its red channel is white, and repacked when not (the contract reads red as occlusion).
4. **Lights.** Every light is read the way Unreal's USD importer reads UsdLux: a distant light's intensity is illuminance (the directional light's lux, the rig's sun intensity), an area light's is radiance. `normalize` is folded into the intensity with the area in square metres, so it no longer depends on whether the reader applies it or on the file's units. Blender's exporter conventions are undone (it writes a sun's Strength / 4 at half its angle; checked for 4.5 and 5.3). With no sun flagged, the brightest distant light becomes the rig's sun.
5. **Game data.** Maya-style `game_collision` / `game_bp_Health` attributes (what parity_maya writes, and what survives FBX and USD `userProperties:`) become `game:*` data.

The result is stamped as Parity's (`paritySource` in the layer data, as the exporters do), so ingesting it again changes nothing and no tool applies an exporter's conventions to it twice.

Through Blender (FBX, glTF, OBJ...), maps feeding data inputs are read as data even when the importer guesses sRGB (Blender's OBJ importer does), and a sun gets the project's disk size, since none of these formats store one. A glTF camera keeps only its field of view and aspect ratio, so its lens is rebuilt on the project's sensor width (`sensor_width_mm` in `parity.toml`, 36 mm by default): a camera made on that sensor comes back with its own focal length, and every camera with its own field of view.

Checked here:

| Source | Result for Unreal |
|---|---|
| The same scene written as Blender (Z-up m), Houdini (Y-up m), 3ds Max (Z-up inches), Maya (Y-up cm) and Z-up cm USD | identical to the scene authored natively in the project convention |
| Blender's own USD exporter (wrapper root, Xform + shape pairs, `_materials` scope), run in Blender | identical, the lighting rig's sun included (the sky and exposure are Parity data a stock export can't carry) |
| Blender's own USD exporter with point, spot, area lights and a second sun | every light identical to the Parity export (intensity, colour, size, cone, angle) |
| Blender's USD exporter with MaterialX instead of UsdPreviewSurface | identical; roughness/metallic packed into the same ORM texture |
| Separate roughness/metallic maps through FBX, OBJ and glTF, run in Blender | identical to the Parity export, the same ORM pixels (OBJ: materials, since it has no transforms) |
| FBX with Maya-style game attributes, through `parity ingest`, run in Blender | identical (`parity match` passes) |
| glTF / GLB, run in Blender | identical, the camera's lens included |

What still can't come across is reported as a note rather than dropped silently: shading the contract has no slot for (clear coat, sheen, transmission, subsurface, anisotropy, displacement, a tinted specular colour), MaterialX nodes other than the ones above (procedural noise, for instance), MDL materials other than OmniPBR, UV offsets and rotations, different tiling per texture, and lights from Blender versions before 4.5, whose exporter conventions aren't checked.

**In Unreal**, `import_shot` ends by reading the level back (actor transforms, tags, static mesh size and materials, collision, physics, skinned meshes' materials, and each Material Instance's parent, parameters, textures and blend mode) and comparing it with the file's manifest at `parity match` tolerances. Every difference is logged, and `parity_unreal.verify_level(path)` runs the check on demand. After updating, rebuild the masters once (`parity_unreal.build_masters(force=True)`): they now wire opacity, which masked and translucent materials need.

---

## Proof that the shaders match

`tests/test_shader_parity.py` runs the **generated GLSL** (the text that goes into the Maya OGSFX and the Unreal Custom node) on a GPU pipeline (WebGL2 in headless Chromium). It compares the result to the NumPy reference with CIEDE2000:

![Reference | GPU shader | ΔE heatmap](docs/images/gpu_parity.png)

*Left: NumPy reference. Middle: generated GLSL on the GPU. Right: ΔE2000 heatmap, scaled so that 0.5 ΔE (well below what the eye can see) would show bright. It is black because the largest difference across all nine library materials is 1/255, i.e. rounding.*

All targets are also compiled in CI with glslang: desktop GLSL 4.1 (Maya core profile), GLSL ES 3.0, HLSL, and the Blender shader as GLSL 4.3 with the interface Blender's `GPUShaderCreateInfo` declares.

For the DCCs themselves there are look-dev captures. They render the same material-ball scene in Maya (`parity_maya.lookdev.check_material`) or Blender (`parity_blender.lookdev.check_material`, or **Look-dev Check** in the sidebar), and `parity compare … --mask-ball` reports ΔE2000, SSIM and PSNR with a heatmap.

### In Unreal

`parity checks DIR --run` ends by rendering the material library on the look-dev ball inside Unreal (`unreal/tests/run_unreal_lookdev.py`, `parity_unreal.lookdev`) and comparing each image with the reference renderer:

![Reference | Unreal 5.8 | ΔE heatmap](docs/images/unreal_lookdev.png)

*Top: NumPy reference. Middle: Unreal 5.8.4. Bottom: ΔE2000, same scale as above (yellow is 5 or more). From the left: gold, chrome, blue plastic, rubber, clay, emissive (lit master), then three stylized materials.*

The scene is the reference's own: a high-resolution ball filling an orthographic capture, with the rig's sun as a directional light and the rig's hemisphere as a sky light. The sky light's cubemap is SkyColor above the horizon and GroundColor below, and that environment has exactly the irradiance of the shared model's `hemi(N)` term (`tests/test_hdr.py` integrates it). An imported shot gets the same sky light (`Parity_Sky`, next to the rig's `Parity_Sun`), so a Lit material's shadow side gets the viewport's ambient in the level too. Unreal's linear scene colour is read back and taken through the reference's exposure and display transform, so the comparison measures the shading alone; Unreal's game frame is captured too (see [The display transform](#the-display-transform-unreals-measured)).

| Material | Unreal shading vs reference, ΔE2000 mean / p99 | Unreal's game frame vs reference, mean | Gate |
|---|---|---|---|
| toon_red, toon_3band, toon_metal (stylized master) | 0.10–0.22 / 0.49–0.79 | 0.36–0.64 | must pass |
| plastic_blue, rubber, clay, emissive (lit master) | 0.06–0.48 / 0.58–1.84 | 0.26–0.74 | must pass |
| gold, chrome (lit master, metals) | 2.2, 0.87 / 4.0, 5.2 | 2.4, 0.84 | measured: chrome's p99 is its sun highlight; gold's EnvBRDF approximation is the rest |

### The display transform: Unreal's, measured

What the game shows is the scene colour times 2^EV through Unreal's tone curve, gamut handling and sRGB encode. The viewports (Maya, Blender, WebGL) and the reference apply that same transform: a 33³ LUT measured from a Play-In-Editor frame (`parity display-lut --run`: one unlit plane showing every LUT cell, read back from the game's own renderer). Unreal's filmic tonemapper isn't a per-channel curve (pure red at 4.0 comes out (255, 92, 17)), so it is measured rather than fitted or copied. On a separate 256-patch chart it predicts Unreal's game frames to a mean ΔE2000 of 0.13–0.16 (p99 0.85) at EV 0, −1 and −3, and on the helmet shot below to 1.9 (antialiased edges). A project with its own post-process can measure its own LUT the same way.

Measuring it found two things wrong with how Unreal frames were captured, now fixed in `parity_unreal.capture`. A scene capture ignores manual exposure (its eye adaptation is off), so it now applies the rig's EV as the scene-colour tint, which it does honour. And its 8-bit final colour holds linear display values without the sRGB encode: saved as a PNG it was far too dark and saturated. The capture now reads the tone-curved colour into a float target and encodes it, which matches PIE frames to 0.12–0.14 on the chart. Before, the viewports used an ACES fit and the "final frame" was that broken capture, which made the gap look like 3.5–15 ΔE2000; the real gap between the ACES fit and the game was 5–6.

## Review a shot: Maya next to Unreal

```
parity review shots/sq01/sh010/sh010.usda -o review/sh010
```

renders the shot through its camera in headless Maya (Viewport 2.0 with the Parity shader, `parity_maya.playblast`) and in Unreal (the shot imported with `import_shot`, its Level Sequence stepped frame by frame in Sequencer and captured through the camera, `parity_unreal.playblast`), then writes a review video, a frame per shot frame, and `review.json` with every frame's ΔE2000:

![Review frame: Maya, Unreal shading, Unreal final frame, ΔE](docs/images/review_frame.png)

*Frame 1074 of the sample shot, door opening. Top: Maya's viewport and Unreal's shading through the same display transform. Bottom: Unreal's game frame and the ΔE map. The strip is every frame's mean ΔE.*

On the sample shot (96 frames, a camera move with a lens change, a door opening, textured and stylized materials, the shared rig) Maya and Unreal are a mean ΔE2000 of 1.9 apart, worst frame 2.8, and Maya and Unreal's game frame 1.9. What is left is Unreal's sun shadows, which the viewport shader doesn't draw, and silhouette edges.

A Blender shot gives the same comparison: the Khronos DamagedHelmet (textured, mostly metal, emissive), imported into Blender, given Parity materials, game data and an orbiting camera, exported, imported into Unreal and rendered there is a mean ΔE2000 of 2.4 from Blender's viewport over 48 frames (2.6 to the game frame). The rest is thin emissive lines and edges, which Unreal's mipmapped textures soften.

The first review of that shot was 7.8 ΔE and found five bugs, all fixed:
- an imported shot lit the level twice: Unreal's USD importer made lights of the rig's sun and dome next to Parity's own `Parity_Sun` and `Parity_Sky`, and the importer's sky light, which Unreal used, had no ambient (the check cases now count the lights that reach the level);
- the shot's Level Sequence had only the camera, so the door never opened when it played (it now plays Unreal's imported animation as a subsequence);
- Maya imported a rotation keyed 0 to −95° as 0 to 265° (the same pose), so the door swung the long way round (the importer unwraps rotation keys);
- on the OpenGL core profile, the one Maya runs `.ogsfx` shaders on, creating any Parity material failed;
- the sample door's hinge was an untyped prim with transform ops, which nothing reads (the new validation rule X004 catches it, and the level check now reads complex collision correctly).

`--frames FIRST-LAST`, `--size WxH`, `--unreal-project DIR` (reuse a project's compiled shaders) and `--no-render` (rebuild the review from the frames there) narrow the run. The video needs ffmpeg: `pip install imageio-ffmpeg`, or one on `PATH`.

## An edit to a master sequence: `parity edit`

```
parity edit edit/sq01_cut.edl --shots shots -o edit/out --run
```

reads an edit with OpenTimelineIO (`.otio`, or a CMX 3600 `.edl` through its adapter: `pip install -e ".[editorial]"`) into a cut list: each clip's shot file (its media reference, or the clip name found as `<name>.usda` under `--shots`), the frames of the shot it uses in the shot's own numbering (EDL source timecode 00:00:41:17 at 24 fps is frame 1001) and its place in the edit. A cut that names no shot, or uses frames outside its shot, is reported before anything is built. With `--run`, Unreal imports the first shot whole (set, materials, game data, rig, animation), gives every shot its camera sequence, and builds a master Level Sequence with a Cinematic Shot Track: a section per cut at its record position, playing its shot from its first source frame. Then it checks and renders it:

![Three cuts of the sample edit, rendered by Unreal](docs/images/edit_frames.png)

*The sample's three-cut edit in Unreal 5.8: a wide on sh010, the reverse on sh030, back to sh010 as the door opens. Every frame carries its record timecode, cut, shot and source frame, over the cut strip.*

- The master's sections read back as the cut list (shot, record range, first source frame).
- Stepping the master in Sequencer puts each cut's camera where its shot's own camera bake has it at the matching source frame, at the first, middle and last frame of every cut. On the sample: 9 checks, 0.00 cm off. With the source offset left out, cut 3's camera is 2 to 3 m off and the check fails.
- The edit is rendered frame by frame through the camera of the cut each frame is in, into `edit.mp4`.

Shots in one edit share their set, as angles on a scene do, so later shots bring their cameras rather than a second copy of the set; their own object animation isn't imported yet.

## Validation

```
$ parity validate shots/sq01/sh020/sh020.usda --fix --fix-layer sh020_fixes.usda
```

![Validation report](docs/images/validation_report.png)

39 rules in 9 groups: stage (units, axis, fps, range, composition) · naming · geometry (UVs, normals vs. subdivision, budgets, topology) · transforms (mirroring, non-uniform scale on gameplay actors, unit conversion left as a root scale, transform ops on a prim nothing reads them on) · materials (contract, ranges, missing textures, colour spaces, PBR plausibility) · game data (unknown attributes with typo suggestions, values, types) · cameras (shot camera, lens, clipping, sub-frame keys, range) · skeletons (joint budget, skin weights, animation targets) · lighting.

`--fix-layer` writes the fixes into a new layer that sublayers the original, so **the artist's file is never touched**. That includes the units/axis fix: a Z-up metre file gets rebased in the override layer, and `parity match original.usda fixes.usda` confirms Unreal sees the same scene. `parity rules` lists every rule.

## CLI

```bash
pip install -e ".[dev]"
parity sample demo                                        # assets, textures, two shots on one set, an edit, a broken shot
parity validate demo/shots/sq01/sh010/sh010.usda          # exit 1 on errors: use as a CI or publish gate
parity inspect  demo/shots/sq01/sh010/sh010.usda          # prim tree with materials and game data
parity diff     old.usda new.usda                         # semantic diff: keys, values, bindings, prims
parity manifest demo/assets/door.usda                     # what Unreal will receive (JSON, Unreal units)
parity match    door_maya.usda door_blender.usda          # exit 1 unless Unreal would get identical data
parity rebase   blender_raw.usda -o fixed.usda            # bake a new up axis / units into a copy
parity ingest   model.usdz -o assets/model.usda           # any DCC's model -> the contract (FBX/glTF/... via Blender)
parity bake-shot demo/shots/sq01/sh010/sh010.usda -o cam.json   # per-frame Unreal Cine Camera data
parity reference demo/shots/sq01/sh010/sh010.usda -o ref  # golden material balls + contact sheet
parity compare ref/MI_Crate.png capture.png --mask-ball --heatmap diff.png
parity gpu-check                                          # generated GLSL vs reference on the GPU
parity review demo/shots/sq01/sh010/sh010.usda -o review  # Maya next to Unreal, frame by frame, as a video
parity edit demo/edit/sq01_cut.edl --shots demo/shots -o cut --run   # an edit -> a master sequence in Unreal
python shaders/build_shaders.py --check                   # regenerate + compile every shader target
pytest
```

## Maya setup (2023+; tested on Maya 2027 with mayaUSD 0.38)
1. Maya 2023+ with the `mayaUsdPlugin` and `glslShader` plugins.
2. Put `maya/parity.mod` on `MAYA_MODULE_PATH` (it adds `maya/` and the repo root to `PYTHONPATH`), and append `maya/userSetup.py` to yours. A **Parity** menu appears.
3. **Create Lighting Rig**, then **Create Parity Material on Selection**. Work in Viewport 2.0 on the **OpenGL - Core Profile** rendering engine (*Preferences › Display*; Maya runs `.ogsfx` shaders only there, not on DirectX 11), with colour management set to Raw for these shaders (they output display-ready sRGB). The in-Maya tests run both on that profile and headless (`tests/test_maya.py`).
4. Tag objects in **Game Data…** (a Qt panel, `parity_maya.qt_panel`: a field per game attribute of the contract, each checked as you type with the validator's own check, Blueprint overrides in a table, and a **Validate** tab that exports the selection and lists its issues) and use **Export Selection to USD…**, which runs the validator and writes `<file>.parity.html`.

   ![The Game Data panel in Maya](docs/images/maya_game_data_panel.png)
5. **Import Parity USD…** brings in files from Blender (or anywhere) with their materials, game data, rig and shot.
6. Exporting Maya's own materials packs their occlusion/roughness/metallic maps into one ORM texture, which needs Pillow in Maya's Python: `mayapy -m pip install --user pillow`. Maya 2027 ships NumPy; older versions also need `numpy` (look-dev checks need both).

## Blender setup (4.2+; tested on 4.5 LTS and 5.3)
1. *Preferences › File Paths › Script Directories*: add `<repo>/blender`, restart, and enable **Parity** under Add-ons. Blender ships `pxr` and NumPy, so there's nothing to install.
2. **Parity** sidebar tab (N) › **Create Lighting Rig**. It adds the Parity sun and sets the view transform to *Standard*, Blender's equivalent of Maya's Raw colour management for the shader. Set *Render Engine* to **Parity** and use Rendered shading: the viewport now runs the shader Unreal runs.
3. Materials: tick **Parity** in the material tab (or **Convert Principled BSDF** to keep an existing material's values and textures). An EEVEE/Cycles preview is kept in step automatically.
4. Tag objects in **Parity Game Data** (object tab or sidebar), set the shot and camera in **Shot and Export**, then **Export**, or *File › Export › Parity USD*. The file is validated and `<file>.parity.html` is written.
5. *File › Import › Parity USD* brings in Maya files (or any Parity USD) with materials, game data, rig and shot camera, at real size with clean transforms.

Scripting mirrors the Maya package:
```python
from parity_blender import export, gamedata, materials, rig
mat = materials.create_material("MI_Crate", [obj], baseColor=(0.5, 0.35, 0.2), roughness=0.7)
gamedata.set_game_data(obj, collision="box", tags=["Breakable"], bp_Health=50)
rig.create_rig()
export.export_usd("//shots/sh010/anim.usda", selection=False, shot="sh010", sequence="sq01")
```

## Unreal setup (UE 5.1+; tested on UE 5.8.4)
1. Enable the **USD Importer** and **Python Editor Script Plugin** plugins.
2. Add `<repo>/unreal/Python` to *Project Settings › Python › Additional Paths*. On startup `init_unreal.py` adds **Tools › Parity**.
3. Run **Build Master Materials** once. Then:
   ```python
   import parity_unreal
   parity_unreal.import_shot(r"D:/proj/shots/sq01/sh010/sh010.usda")
   ```

### The ParityTools editor plugin (C++)

`unreal/Plugins/ParityTools` is an editor plugin in C++ and Slate. It adds **Tools › Parity › Shot Validation**, a dockable panel that runs the Parity validator on a shot (the same rules every Parity tool runs, through the Python plugin) and lists the issues by severity, rule, prim and message, auto-fixable ones marked; **Check Level** compares the current level with the shot's manifest, and double-clicking a row selects the actor the prim became.

![The Shot Validation panel on the sample's broken shot](docs/images/unreal_validation_panel.png)

*The panel on the sample's broken shot, drawn by the plugin itself (`RenderValidationPanel`) in a headless Unreal 5.8.4.*

Build it against an installed engine (Visual Studio 2022 17.14 or 2026 with the C++ game workload), then copy the result into a project's `Plugins` folder:

```
RunUAT.bat BuildPlugin -Plugin=<repo>/unreal/Plugins/ParityTools/ParityTools.uplugin -Package=D:/Build/ParityTools -TargetPlatforms=Win64 -Rocket
```

`unreal.ParityToolsLibrary` exposes it to Python and Blueprints: `validate_shot(usd)` and `check_level(usd)` return the report as JSON, `open_validation_panel(usd)` opens the tab, and `render_validation_panel(usd, png)` draws the panel off-screen to a PNG. `unreal/tests/run_unreal_plugin.py` exercises all four inside Unreal; on 5.8.4 it validates the broken shot (11 errors, 11 warnings over 21 rules), imports the clean one and finds the level matching it.

## Checking inside Maya and Unreal

`parity checks DIR` writes the cases the in-app checks run: a model in each of the forms ingest reshapes (Blender's MaterialX export, separate and inverted maps, OmniPBR, Blender's light conventions), brought in by `parity ingest`, each with the manifest Unreal should get from it. The folder can be copied to the machine that has the applications.

```
parity checks D:/parity_checks

mayapy maya/tests/run_maya_checks.py --checks D:/parity_checks
UnrealEditor-Cmd.exe Game.uproject -ExecutePythonScript="<repo>/unreal/tests/run_unreal_checks.py --checks D:/parity_checks --quit" -unattended -nosplash
```

On the machine that has the applications, `parity checks D:/parity_checks --run` does all of that.
- It finds the newest installed `mayapy` and `UnrealEditor-Cmd`; `--maya` / `--unreal` take explicit paths.
- It writes a throwaway Unreal project with the USD Importer and Python plugins into `D:/parity_checks/_unreal_project`, runs both scripts and prints one line per case.
- The project's derived-data cache stays inside it. A first run compiles Unreal's shaders, so put the folder on a drive with a few GB free.
- Unreal then renders the material library on the look-dev ball and the images are compared with the reference renderer ([In Unreal](#in-unreal)). That script needs the editor to keep running frames, so it starts with `-ExecCmds="py ..."`, not `-ExecutePythonScript`, which closes the editor two frames after the script returns.
- `--only CASE` and `--skip maya|unreal|lookdev` narrow the run. Each application's output goes to `maya.log` / `unreal.log` / `unreal_lookdev.log` in the folder, and the look-dev images to `lookdev/`.

- **Maya** imports each case with `parity_maya`, exports it again and compares what Unreal would get from Maya's file with the case (lights, textures and rig included). Also from the Script Editor: `run_maya_checks.run(r"D:/parity_checks")`.
- **Unreal** imports each case into its own level with `import_shot` and runs the level check, then checks what that doesn't cover yet: the ORM texture's settings and binding, the rig sun's intensity and angle, and the rig's sky light (its cubemap is the rig's sky over its ground). It also records every light Unreal's USD importer made next to the file's values (reported, not failed: the level check doesn't model Unreal's light units yet). From the editor: `py "<repo>/unreal/tests/run_unreal_checks.py" --checks "D:/parity_checks"`.

Each writes `maya_results.json` / `unreal_results.json` into the checks folder, with every difference. Blender runs the same cases in its test suite (`check_cases_round_trip_through_blender`).

## What is tested here, and what isn't
| Part | Status |
|---|---|
| Core library, validator, rebase, publish, ingest (MaterialX, MDL, ORM packing, light units), manifest/match, diff, camera/axis conversion, lighting, materials, config, check cases and the in-app runner, CLI | 299 automated tests, run in CI |
| Shader library: GLSL, GLSL ES, HLSL and Blender GLSL compile; GPU output == reference | automated, in CI |
| Blender add-on | **run inside Blender** 4.5 LTS and 5.3: export, import, round trips, Principled conversion, FBX / glTF / OBJ / stock-USD / MaterialX ingest, ORM packing from separate maps, stock-export lights, Parity lights through Blender and back, the `parity checks` cases, the EEVEE preview updating in place, aiming a parented sun, viewport shader on OpenGL and Vulkan, F12 render, interactive viewport (see the proof tables). The headless part runs in CI against both versions (`tests/test_blender.py`, `PARITY_BLENDER=...`); the GPU and viewport checks need a GPU, so they run locally. |
| Maya package | **run inside Maya 2027** (mayaUSD 0.38), headless through `mayapy`. The four `parity checks` cases survive the round trip through Maya (4 of 4). `maya/tests/run_maya_tests.py` (run by `tests/test_maya.py` whenever Maya is installed) exports scenes built the way a Maya artist builds them and checks what Unreal gets: standardSurface, aiStandardSurface, openPBRSurface, lambert and blinn, with textures, roughness packed into ORM, per-face assignments, normal maps through bump2d or aiNormalMap, colours converted from Maya's ACEScg rendering space, and area-light size in both directions. CI can't install Maya, so there the package is import-checked against a stubbed `maya` module. |
| Unreal package | **run inside Unreal Engine 5.8.4**, headless through `UnrealEditor-Cmd`. The four `parity checks` cases import with `import_shot` and pass the level check (4 of 4): actors and transforms, Parity's material instances on the meshes, the ORM texture's settings, the rig's sun and sky light, and every light's intensity, size and cone matching the file. The 41 Khronos glTF sample models, ingested through Blender 5.3, import and pass the same check (41 of 41), skinned, animated, instanced and multi-material ones included. The only differences left are Unreal dropping zero-area triangles when it builds a mesh (196 in MetalRoughSpheresNoTextures, 6 in DirectionalLight), which draw nothing. The material library renders on the look-dev ball and matches the reference renderer (7 of 9 must pass and do; the 2 metals are measured, see [In Unreal](#in-unreal)). CI can't install Unreal, so there the package is import-checked against a stubbed `unreal` module, and `tests/test_no_numpy.py` runs everything the Unreal side calls in `parity` with NumPy unavailable, as it is in Unreal's Python. |

Each Unreal-side transform comes from `parity.convert`. It reproduces the axis convention of Unreal's own USD importer and is tested against hundreds of random rotations. A spawned Blueprint or camera therefore lines up with geometry the engine imported itself.

## Layout
```
parity/            core (pure Python + pxr; NumPy for rebase and shading only)
  schema.py        the contract: material inputs, game attributes, shot and rig attributes
  materials.py     author/read Parity materials; read MaterialX, UsdPreviewSurface, OmniPBR; pack ORM
  gamedata.py      game:* read/write/checks
  convert.py       USD → Unreal axes, units, rotators (no NumPy: runs in Maya/Unreal)
  rebase.py        bake an up-axis / unit change into a stage (points, xforms, cameras, lights, skels)
  publish.py       the post-process every DCC exporter shares (PublishSpec → Parity layer)
  ingest.py        any DCC's USD (or FBX/glTF/... via Blender) → the contract: `parity ingest`
  checks.py        the cases the in-app checks run: `parity checks`
  review.py        Maya next to Unreal, frame by frame, as a video: `parity review`
  editorial.py     an edit (OTIO, EDL) -> the cut list a master sequence is built from: `parity edit`
  apps.py          finds Maya and Unreal and runs those checks in them: `parity checks --run`
  manifest.py      what Unreal will receive; diffing two manifests is `parity match`
  cameras.py       shot info, camera bake, Euler unwrapping
  lighting.py      shared lighting rig as UsdLux; light values as Unreal reads them
  validate/        rule engine + 39 rules, text/JSON/HTML reports, autofix
  diff.py          semantic stage diff
  shading/         NumPy BRDF port, reference renderer, ΔE2000/SSIM compare, WebGL harness
  images.py        texture pixels: read (Pillow, or Blender's loader), pack channels, write PNG
  png.py           dependency-free PNG writer, 8/16-bit (Blender's and Unreal's Python have no Pillow)
  hdr.py           dependency-free float images: PFM, Radiance HDR (Unreal's look-dev capture and sky)
  sample.py        production-shaped sample data
shaders/           shared shading library + generator for every target
maya/parity_maya/  shader, rig, gamedata, export, importer, surfaces (Maya's own shaders), lights, lookdev, playblast, qt_panel, ui
maya/tests/        run_maya_checks.py: the check cases inside Maya (mayapy or the Script Editor);
                   run_maya_tests.py: Maya-built scenes to Unreal (tests/test_maya.py);
                   run_maya_playblast.py: a shot through its camera, for `parity review`
blender/addons/parity_blender/
                   props, materials, gamedata, rig, gpu, engine, export, importer, convert, lookdev, ui
blender/tests/     in-Blender test runner + interactive viewport check
unreal/Python/     parity_unreal: masters, materials, textures, gameplay, matching, lighting, cinematics, importer, verify, lookdev, playblast, panel, editorial
unreal/Plugins/    ParityTools: C++/Slate editor plugin, the Shot Validation panel
unreal/tests/      run_unreal_checks.py: the check cases inside Unreal (editor or UnrealEditor-Cmd);
                   run_unreal_lookdev.py: the material library on the look-dev ball;
                   run_unreal_playblast.py: a shot's Level Sequence frame by frame, for `parity review`;
                   run_unreal_plugin.py: the ParityTools plugin's library and panel;
                   run_unreal_edit.py: an edit's master sequence, checked and rendered
docs/DESIGN.md     decisions and trade-offs
```
