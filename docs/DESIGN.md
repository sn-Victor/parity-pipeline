# Design notes

Why the pipeline is built the way it is, and what it deliberately doesn't do.

## 1. Constrain the shading model rather than translate shader graphs
Maya shading networks and Unreal material graphs don't map onto each other, and every general translator fails on the long tail. Parity uses a *small, fixed* shading model with an explicit parameter contract instead. Artists get one master material per shading model, which is how most game studios already work (master materials plus instances), so the constraint matches production practice.

The cost is that arbitrary Maya shading networks don't come across. The `unrealMaster` contract input is the escape hatch: it points an instance at any other parent material while keeping the rest of the pipeline.

## 2. One source of truth for the math, verified on the GPU
The shading library is written once, in the subset of syntax HLSL and GLSL share, and generated for every target. A hand-kept NumPy port renders the golden images. Two implementations of the same math can drift, so CI renders the generated GLSL on a GPU pipeline (WebGL2 via headless Chromium) and compares it against NumPy with CIEDE2000. Change one without the other and the build fails.

Why WebGL? It is a real shader compiler and rasteriser that runs headless in CI with no GPU or licence, and it executes the same library text the DCCs get.

## 3. Be honest about where 1:1 is possible
- **Stylized:** exact. The same code runs in both apps, lit by the same rig values.
- **Lit:** Unreal does the lighting (shadows, GI, skylight, reflections). The viewport reimplements Default Lit's BRDF with analytic ambient. The surface response matches; the light arriving at the surface cannot without running the engine. The look-dev capture turns that residual into a measured number (ΔE2000) instead of a vague "close enough".
- **Tonemapping:** the viewport uses an ACES fit as a stand-in for Unreal's filmic curve, with exposure shared through the rig. Matching Unreal's curve exactly, or sharing one OCIO config across both apps, is the next step.

## 4. USD conventions over custom formats
Everything that has a USD schema uses it: UsdGeom, UsdShade, UsdSkel, UsdLux, layer metadata, layer offsets and references. Custom data lives in namespaced attributes (`parity:`, `game:`) that any USD tool preserves. The contract sits on its own render-context output (`outputs:parity:surface`), the same mechanism MaterialX and MDL use, so it coexists with the standard preview network.

## 5. Validation is the product
Most pipeline pain is files that are wrong in small ways: missing units, 30 fps on a 24 fps show, subdivision flags that wipe out hard edges, sRGB normal maps, mirrored transforms, typos in custom attributes. Rules run identically in the Maya exporter, in Unreal before import, and in CI. A failing file is caught at the cheapest point, by the person who can fix it, with a message that says what will go wrong in the engine (not only what's wrong with the file).

Autofixes go into an override layer by default. A tool should never silently rewrite an artist's file.

## 6. Pure-Python geometry maths
Axis, unit, rotator and lens conversion live in `parity.convert` with no NumPy. Both Maya's and Unreal's interpreters can import it, and it is unit-tested against hundreds of random rotations. Unreal-side code then only calls engine APIs with numbers that are already correct, which keeps the untestable surface small.

## 7. Shots are layered by department
`sh010.usda` sublayers `lighting`, `anim` and `layout` (strongest first). Each department exports its own layer and nobody overwrites anyone else. Assets animate from frame 1, and a shot retimes them with `Sdf.LayerOffset` rather than re-baking. The validator caught exactly this mistake (an asset's samples outside the shot range) while the sample data was being built.

## Next steps
- Run and harden the Maya and Unreal packages inside the applications (see the README's testing table).
- A C++ `FUsdSchemaTranslator` for `game:*`, so Unreal's live USD Stage actor applies game data without a post-import pass.
- Live sync: watch the USD layers and re-run the importer incrementally on save.
- Round trip: write in-engine layout changes back to an override layer.
- One OCIO config for both apps, replacing the ACES-fit stand-in.
- MaterialX output alongside the preview network.
