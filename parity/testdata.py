"""A material library that exercises every branch of the shading model.
Used by `parity gpu-check` and the shader parity tests."""

MATERIAL_LIBRARY: dict[str, dict] = {
    "gold": {"baseColor": (1.0, 0.77, 0.34), "metallic": 1.0, "roughness": 0.3},
    "chrome": {"baseColor": (0.55, 0.56, 0.55), "metallic": 1.0, "roughness": 0.05},
    "plastic_blue": {"baseColor": (0.08, 0.25, 0.75), "roughness": 0.4},
    "rubber": {"baseColor": (0.04, 0.04, 0.04), "roughness": 0.95, "specular": 0.3},
    "clay": {"baseColor": (0.6, 0.45, 0.35), "roughness": 1.0},
    "emissive": {"baseColor": (0.2, 0.2, 0.2), "emissiveColor": (1.0, 0.5, 0.1), "emissiveIntensity": 4.0},
    "toon_red": {"shadingModel": "stylized", "baseColor": (0.85, 0.2, 0.15), "roughness": 0.35,
                 "rampSteps": 2.0, "rampSoftness": 0.04, "rimStrength": 0.6},
    "toon_3band": {"shadingModel": "stylized", "baseColor": (0.3, 0.7, 0.4), "roughness": 0.6,
                   "rampSteps": 3.0, "rampSoftness": 0.15, "shadowTint": (0.2, 0.25, 0.5)},
    "toon_metal": {"shadingModel": "stylized", "baseColor": (0.9, 0.8, 0.5), "metallic": 1.0,
                   "roughness": 0.25, "rampSteps": 4.0, "rimStrength": 1.2, "rimColor": (1.0, 0.9, 0.6)},
}
