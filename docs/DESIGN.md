# Design notes

Why the pipeline is built the way it is, and what it deliberately doesn't do.

## 1. Constrain the shading model rather than translate shader graphs
Maya shading networks and Unreal material graphs don't map onto each other, and every general translator fails on the long tail. Parity uses a *small, fixed* shading model with an explicit parameter contract instead. Artists get one master material per shading model, which is how most game studios already work (master materials plus instances), so the constraint matches production practice.

The cost is that arbitrary Maya shading networks don't come across. The `unrealMaster` contract input is the escape hatch: it points an instance at any other parent material while keeping the rest of the pipeline.

## 2. One source of truth for the math, verified on the GPU
The shading library is written once, in the subset of syntax HLSL and GLSL share, and generated for every target. A hand-kept NumPy port renders the golden images. Two implementations of the same math can drift, so CI renders the generated GLSL on a GPU pipeline (WebGL2 via headless Chromium) and compares it against NumPy with CIEDE2000. Change one without the other and the build fails.

Why WebGL? It is a real shader compiler and rasteriser that runs headless in CI with no GPU or licence, and it executes the same library text the DCCs get.

The same rule covers the glue around the library. Blender's gpu module declares a shader's interface (uniform buffers, vertex inputs, varyings, samplers) from Python, which invites a hand-kept copy. Instead the generator writes the interface into the generated file next to the code. The add-on builds its `GPUShaderCreateInfo` and packs its uniform buffers from that file, and the glslang check in CI compiles exactly those declarations.

## 3. Be honest about where 1:1 is possible
- **Stylized:** exact. The same code runs in both apps, lit by the same rig values.
- **Lit:** Unreal does the lighting (shadows, GI, skylight, reflections). The viewport reimplements Default Lit's BRDF with analytic ambient. The surface response matches; the light arriving at the surface cannot without running the engine. The look-dev capture turns that residual into a measured number (ΔE2000) instead of a vague "close enough". In Unreal 5.8, under a sky light carrying the rig's hemisphere, dielectrics land within a mean of 0.5, chrome 0.9 and gold 2.2. Metals were 4.7 to 7.7 off until the viewport's reflections kept the hemisphere's horizon sharp and blurred it with the GGX lobe, as the engine's prefiltered cubemap does (diffuse light still uses the cosine-convolved hemisphere, which is exact for it).
- **Display transform:** the viewports apply Unreal's own, measured: exposure from the rig, then a 33³ LUT read back from a Play-In-Editor frame of every LUT cell (`parity display-lut`). Unreal's filmic tonemapper isn't per-channel (bright saturated colours bleed toward white), so measuring it beats fitting a curve, and nothing of the engine's source is copied. The LUT predicts game frames to a mean ΔE2000 of 0.13–0.16. The ACES fit it replaced was 5–6 from the game on real shots. Ground truth is a game frame, not a scene capture: captures skip manual exposure and their 8-bit final colour lacks the sRGB encode, which `parity_unreal.capture` corrects and which was validated against PIE.

## 4. USD conventions over custom formats
Everything that has a USD schema uses it: UsdGeom, UsdShade, UsdSkel, UsdLux, layer metadata, layer offsets and references. Custom data lives in namespaced attributes (`parity:`, `game:`) that any USD tool preserves. The contract sits on its own render-context output (`outputs:parity:surface`), the same mechanism MaterialX and MDL use, so it coexists with the standard preview network.

## 5. Validation is the product
Most pipeline pain is files that are wrong in small ways: missing units, 30 fps on a 24 fps show, subdivision flags that wipe out hard edges, sRGB normal maps, mirrored transforms, typos in custom attributes. Rules run identically in the Maya exporter, in Unreal before import, and in CI. A failing file is caught at the cheapest point, by the person who can fix it, with a message that says what will go wrong in the engine (not only what's wrong with the file).

Autofixes go into an override layer by default. A tool should never silently rewrite an artist's file.

## 6. Pure-Python geometry maths
Axis, unit, rotator and lens conversion live in `parity.convert` with no NumPy. Both Maya's and Unreal's interpreters can import it, and it is unit-tested against hundreds of random rotations. Unreal-side code then only calls engine APIs with numbers that are already correct, which keeps the untestable surface small.

## 7. Shots are layered by department
`sh010.usda` sublayers `lighting`, `anim` and `layout` (strongest first). Each department exports its own layer and nobody overwrites anyone else. Assets animate from frame 1, and a shot retimes them with `Sdf.LayerOffset` rather than re-baking. The validator caught exactly this mistake (an asset's samples outside the shot range) while the sample data was being built.

## 8. One publish step for every DCC
A second DCC doubles the places where the contract can drift. If Maya and Blender each authored materials, game data and shot metadata themselves, "identical in Unreal" would depend on two implementations agreeing forever. So the authoring lives once, in `parity.publish.post_process`. A DCC package does three things: run its own USD exporter for geometry, skeletons and animation; remove what that exporter adds that isn't scene data (Blender's material scope, its copy of the sun); and describe what the artist authored as plain data (`PublishSpec`: materials, bindings, game data, camera, and the rig with the up axis of the world it was read in). Exporter workarounds stay in the package that needs them, so the spec describes the scene and nothing else. Everything with an opinion about the contract is shared code.

The same reasoning gives game data a canonical form. Maya's panel writes every field it shows, while a Blender property group always has every field. Dropping schema defaults (`gamedata.canonical`) means "unset" and "default" are the same thing on the way to Unreal, and two panels that look different produce the same attributes.

## 9. Bake unit and axis changes, never wrap them
Blender is Z-up in metres; the project (like Maya and Unreal's importer defaults) is Y-up in centimetres. The tempting fix, and the one Blender's own exporter uses, is a correction transform on the root prims: `rotate(-90) scale(100)`. It renders correctly, so it looks done. But Unreal then makes static meshes in the original units and puts the scale on the actors. Collision, physics mass, Nanite fallback sizes and the scale of spawned Blueprints are all wrong, and a Blender asset referenced from a Maya layout is 100× too small, because USD references don't convert units.

`parity.rebase` conjugates every transform by the change of basis and moves the scale into the data itself: points, normals, extents, camera lens values in scene units, light sizes, skeleton bind/rest transforms and animation. Cameras and lights keep their local frame (they look down -Z in every convention), so their transforms are pre-multiplied by the axis rotation instead. Exporters can then work in their native convention and still hand over data identical to a native Maya file. The validator gets a real fix for S002/S003 out of it (before, metadata-only changes were refused because they wouldn't rescale anything), and X003 flags files that still carry a root correction.

## 10. Define 1:1 as "what Unreal receives", and test that
Comparing USD files directly can't tell you whether two exports are equivalent. Different exporters legitimately write different op orders, precisions, attribute sets and units. The question that matters is whether Unreal ends up with the same actors, meshes, materials, game data, lights and camera. `parity.manifest` answers it by computing the import result in Unreal's units with the same `parity.convert` code the Unreal package uses. `parity match` compares two manifests with tolerances suited to each quantity (0.05 cm, 0.05° compared as orientations so gimbal-equivalent Rotators match, relative 1e-3 elsewhere).

It is also what makes the Blender side testable without Unreal or Maya. The in-Blender tests compare a Blender export against the same scene written by hand in Maya's conventions, and Maya-authored assets against their Blender round trip.

## 11. Normalise at the door, for every other DCC
A studio can't give every tool a Parity package, so the contract is also enforced on the way in. `parity.ingest` turns what other exporters commonly write into what the Parity exporters write. It merges transform-and-shape pairs into one prim, bakes root conversion wrappers, dissolves exporter-generated roots, fixes prim names and rebases units. It also reads the material's network into the contract with its textures (MaterialX, UsdPreviewSurface or MDL OmniPBR) and maps Maya-style `game_*` properties. Formats USD can't read go through Blender's importers and the Parity exporter, so they reach the same code. Each step is checked the same way as the exporters: the same scene in another tool's form must produce the same manifest as the native file.

When the data exists but in another shape, ingest reshapes it instead of giving up. Occlusion, roughness and metallic in separate maps (or other channels, inverted, sRGB-flagged) are packed into the ORM texture the contract and Unreal's masters read, by one function shared by ingest and the Blender add-on (`parity.images.pack_channels`, which only needs a reader: Pillow in Python, Blender's loader inside Blender). A glTF camera's lens is rebuilt on the project's sensor, which is exact for cameras made on it. The network readers walk node graphs through the nodes that only pick channels, convert types, multiply by constants or invert. Anything else (a procedural node, a lobe the contract has no slot for) is reported as a note, not approximated silently.

On the engine side, the importer finishes by reading the level back and diffing it against the manifest, which turns "the file is right" into "the level is right".

## 12. One meaning for a light's numbers
UsdLux leaves exporters room: whether `normalize` divides by an area in stage units, what a distant light's intensity measures, and private conventions (Blender writes a sun's Strength / 4 "to match Karma", at half its angle). Unreal's importer reads one meaning, so the pipeline fixes that one. A distant light's intensity × 2^exposure is illuminance: Unreal's lux, the rig's sun intensity and the value typed in Blender or Maya. An area-type light's is radiance, so Unreal's power is radiance × π × area. Both exporters' shared publish step and ingest fold `normalize` into the intensity with the area in square metres, which makes the value independent of the reader and of the file's units (a rebase changes the area's numbers, not the light). The manifest records lights in this form, so a normalized light and its folded equivalent compare equal, and exporter conventions are undone where they are known and checked.

## Next steps
- Run the in-app checks (`parity checks`, `maya/tests/run_maya_checks.py`, `unreal/tests/run_unreal_checks.py`) on a machine with Maya and Unreal, ideally as a self-hosted CI runner, so both packages get the automated coverage the Blender add-on has. Both packages have been run inside Maya 2027 and Unreal Engine 5.8, by hand; the check scripts haven't run there yet.
- Tune the level check (`parity_unreal.verify`) against more scenes from the USD importer.
- Check the OmniPBR reading against files Omniverse writes (it follows OmniPBR.mdl's parameters and defaults, without an Omniverse install here), and Blender's light conventions before 4.5.
- Extend the level check to lights, with Unreal's own unit conversion (lumens, candelas) for each light type.
- A C++ `FUsdSchemaTranslator` for `game:*`, so Unreal's live USD Stage actor applies game data without a post-import pass.
- Live sync: watch the USD layers and re-run the importer incrementally on save.
- Round trip: write in-engine layout changes back to an override layer.
- Ship the display LUT as an OCIO config too, for apps outside Parity's shaders (Maya's render view, Nuke).
- MaterialX output alongside the preview network.
