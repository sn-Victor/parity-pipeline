// =============================================================================
// Parity shading library: the single source of truth for how a material looks.
//
// This file is written in the subset of syntax shared by HLSL and GLSL. The
// build step (shaders/build_shaders.py) turns it into:
//   * the Maya Viewport 2.0 shader (OGSFX / GLSL), with a GLSL type prelude
//   * the Unreal material Custom node body (HLSL), wrapped in a struct
//   * the WebGL2 harness used by the automated parity test
// and parity/shading/brdf.py is a line-by-line NumPy port of it, which renders
// the golden reference images.
//
// Rules for editing this file (they keep it compiling in both languages):
//   * no 'f' suffix on literals, no 'static', no 'mul', no out/inout params
//   * vector constructors always get every component: float3(x, x, x)
//   * every function name starts with Parity_ and all constants are PARITY_*
//   * after changing the math here, change parity/shading/brdf.py the same
//     way; tests/test_shader_parity.py will fail until the two agree
//
// Lit model = Unreal Engine "Default Lit" (Lambert diffuse, GGX distribution,
// Smith joint visibility approximation, Schlick Fresnel, F0 = 0.08*Specular)
// plus Karis' analytic EnvBRDF for ambient specular.
// =============================================================================

#define PARITY_PI 3.14159265358979
#define PARITY_MIN_ROUGHNESS 0.02

float3 Parity_SRGBToLinear(float3 c)
{
    float3 lo = c / 12.92;
    float3 hi = pow((c + float3(0.055, 0.055, 0.055)) / 1.055, float3(2.4, 2.4, 2.4));
    return lerp(lo, hi, step(float3(0.04045, 0.04045, 0.04045), c));
}

float3 Parity_LinearToSRGB(float3 c)
{
    c = max(c, float3(0.0, 0.0, 0.0));
    float3 lo = c * 12.92;
    float3 hi = 1.055 * pow(c, float3(0.41666667, 0.41666667, 0.41666667)) - float3(0.055, 0.055, 0.055);
    return lerp(lo, hi, step(float3(0.0031308, 0.0031308, 0.0031308), c));
}

// Hemispherical ambient: ground colour below the horizon, sky colour above.
float3 Parity_Hemi(float3 dir, float3 up, float3 skyColor, float3 groundColor)
{
    float t = saturate(dot(dir, up) * 0.5 + 0.5);
    return lerp(groundColor, skyColor, t);
}

// The same hemisphere seen in a reflection: a sharp horizon blurred by the
// GGX lobe, as Unreal's sky light reflects its prefiltered cubemap. The
// split-sum prefilter of a sky-over-ground environment is a smooth step in
// the reflection's elevation; w, its half-width, fits the numerically
// prefiltered lobe (r 0.3 -> 0.375, 0.5 -> 0.75, 1.0 -> 1.32). Parity_Hemi
// (the cosine-convolved hemisphere) is right for diffuse light only.
float3 Parity_HemiSpecular(float3 dir, float3 up, float3 skyColor, float3 groundColor, float roughness)
{
    float a = roughness * roughness;
    float w = max(1.75 * a / (a + 0.33), 0.01);
    float t = smoothstep(-w, w, dot(dir, up));
    return lerp(groundColor, skyColor, t);
}

// Karis, "Physically Based Shading on Mobile" (Unreal Engine EnvBRDFApprox).
float3 Parity_EnvBRDFApprox(float3 specColor, float roughness, float NoV)
{
    float4 c0 = float4(-1.0, -0.0275, -0.572, 0.022);
    float4 c1 = float4(1.0, 0.0425, 1.04, -0.04);
    float4 r = roughness * c0 + c1;
    float a004 = min(r.x * r.x, exp2(-9.28 * NoV)) * r.x + r.y;
    float2 AB = float2(-1.04, 1.04) * a004 + r.zw;
    AB.y = AB.y * saturate(50.0 * specColor.g);
    return specColor * AB.x + float3(AB.y, AB.y, AB.y);
}

float Parity_D_GGX(float a2, float NoH)
{
    float d = (NoH * a2 - NoH) * NoH + 1.0;
    return a2 / (PARITY_PI * d * d);
}

float Parity_Vis_SmithJointApprox(float a, float NoV, float NoL)
{
    float visV = NoL * (NoV * (1.0 - a) + a);
    float visL = NoV * (NoL * (1.0 - a) + a);
    return 0.5 / (visV + visL);
}

float3 Parity_F_Schlick(float3 specColor, float VoH)
{
    float fc = pow(1.0 - VoH, 5.0);
    return saturate(50.0 * specColor.g) * fc + (1.0 - fc) * specColor;
}

// N, V, L, up: normalized world-space vectors. V and L point away from the
// surface (towards the camera / towards the light).
float3 Parity_ShadeLit(float3 N, float3 V, float3 L, float3 up,
                       float3 lightColor, float3 skyColor, float3 groundColor,
                       float3 baseColor, float metallic, float roughness,
                       float specular, float ao, float3 emissive)
{
    roughness = max(roughness, PARITY_MIN_ROUGHNESS);
    float3 diffuseColor = baseColor * (1.0 - metallic);
    float3 specColor = lerp(float3(0.08, 0.08, 0.08) * specular, baseColor, metallic);

    float3 H = normalize(V + L);
    float NoL = saturate(dot(N, L));
    float NoV = max(dot(N, V), 1e-4);
    float NoH = saturate(dot(N, H));
    float VoH = saturate(dot(V, H));

    float a = roughness * roughness;
    float a2 = a * a;
    float3 specBRDF = Parity_D_GGX(a2, NoH) * Parity_Vis_SmithJointApprox(a, NoV, NoL)
                    * Parity_F_Schlick(specColor, VoH);
    float3 direct = (diffuseColor * (1.0 / PARITY_PI) + specBRDF) * lightColor * NoL;

    float3 R = reflect(-V, N);
    float3 specDir = normalize(lerp(R, N, a));
    float3 ambientDiffuse = Parity_Hemi(N, up, skyColor, groundColor) * diffuseColor;
    float3 ambientSpec = Parity_HemiSpecular(specDir, up, skyColor, groundColor, roughness)
                       * Parity_EnvBRDFApprox(specColor, roughness, NoV);

    return direct + (ambientDiffuse + ambientSpec) * ao + emissive;
}

// Banded ("toon") lighting with continuous band edges, so it never aliases.
float Parity_Band(float t, float steps, float softness)
{
    float s = max(steps, 1.0);
    float k = clamp(softness, 0.001, 0.499);
    float x = t * s;
    return saturate((floor(x) + smoothstep(0.5 - k, 0.5 + k, frac(x))) / s);
}

float3 Parity_ShadeStylized(float3 N, float3 V, float3 L, float3 up,
                            float3 lightColor, float3 skyColor, float3 groundColor,
                            float3 baseColor, float metallic, float roughness,
                            float specular, float ao, float3 emissive,
                            float rampSteps, float rampSoftness, float3 shadowTint,
                            float rimStrength, float3 rimColor)
{
    roughness = max(roughness, PARITY_MIN_ROUGHNESS);
    float3 specColor = lerp(float3(0.08, 0.08, 0.08) * specular, baseColor, metallic);
    float NoLw = dot(N, L);
    float NoV = saturate(dot(N, V));
    float3 H = normalize(V + L);
    float NoH = saturate(dot(N, H));

    float band = Parity_Band(NoLw * 0.5 + 0.5, rampSteps, rampSoftness);
    float3 lit = lerp(shadowTint, float3(1.0, 1.0, 1.0), band);
    float3 diffuse = baseColor * (1.0 - 0.5 * metallic)
                   * (lightColor * lit * (1.0 / PARITY_PI) + Parity_Hemi(N, up, skyColor, groundColor) * ao);

    float a = roughness * roughness;
    float specPower = 2.0 / max(a * a, 1e-4) - 2.0;
    float highlight = pow(NoH, min(specPower, 2048.0)) * step(0.0, NoLw);
    float k = clamp(rampSoftness, 0.001, 0.499);
    float3 spec = smoothstep(0.5 - k, 0.5 + k, highlight) * specColor * lightColor * (1.0 / PARITY_PI) * 4.0;

    float rim = pow(1.0 - NoV, 3.0) * rimStrength;
    return diffuse + spec + rimColor * rim + emissive;
}

// One entry point used by every implementation. shadingModel: 0 = lit, 1 = stylized.
float3 Parity_Shade(float shadingModel,
                    float3 N, float3 V, float3 L, float3 up,
                    float3 lightColor, float3 skyColor, float3 groundColor,
                    float3 baseColor, float metallic, float roughness,
                    float specular, float ao, float3 emissive,
                    float rampSteps, float rampSoftness, float3 shadowTint,
                    float rimStrength, float3 rimColor)
{
    if (shadingModel > 0.5)
    {
        return Parity_ShadeStylized(N, V, L, up, lightColor, skyColor, groundColor,
                                    baseColor, metallic, roughness, specular, ao, emissive,
                                    rampSteps, rampSoftness, shadowTint, rimStrength, rimColor);
    }
    return Parity_ShadeLit(N, V, L, up, lightColor, skyColor, groundColor,
                           baseColor, metallic, roughness, specular, ao, emissive);
}

// The display transform (exposure, tone curve, sRGB encode) isn't here: the
// GLSL targets sample Unreal's measured display LUT (Parity_Display, generated
// by build_shaders.py), and Unreal applies its own.
