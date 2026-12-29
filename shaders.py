"""GLSL for the desktop cube. All output is premultiplied alpha, so a fragment
with more colour than alpha adds light on top of the desktop."""

COMMON = """#version 330 core
vec3 hue(float h) { return 0.5 + 0.5 * cos(6.28318 * (h + vec3(0.0, 0.67, 0.33))); }
// Light that also covers a little, so it still shows up on a white window.
vec4 light(vec3 c) { c = min(c, 1.0); return vec4(c, 0.75 * max(c.r, max(c.g, c.b))); }
float hash(vec3 p) {
    p = fract(p * 0.3183099 + 0.1); p *= 17.0;
    return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
}
float noise(vec3 x) {
    vec3 i = floor(x), f = fract(x); f = f * f * (3.0 - 2.0 * f);
    return mix(mix(mix(hash(i), hash(i + vec3(1,0,0)), f.x),
                   mix(hash(i + vec3(0,1,0)), hash(i + vec3(1,1,0)), f.x), f.y),
               mix(mix(hash(i + vec3(0,0,1)), hash(i + vec3(1,0,1)), f.x),
                   mix(hash(i + vec3(0,1,1)), hash(i + vec3(1,1,1)), f.x), f.y), f.z);
}
"""

# ---------------------------------------------------------------- cube faces
CUBE_VS = COMMON + """
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
uniform mat3 uRots[26];                                    // one entry per piece of the cube
uniform vec3 uOffsets[26], uCells[26];
uniform mat2 uSquash;
uniform vec2 uCenter, uScreen;
uniform float uHalf, uScale, uFocal;
out vec3 vP, vL, vW;
flat out vec3 vN, vOffset;
flat out mat3 vRot;
void main() {
    vRot = uRots[gl_InstanceID]; vOffset = uOffsets[gl_InstanceID];
    vP = aPos; vN = aNormal; vL = uCells[gl_InstanceID] + aPos * uScale;
    vW = vRot * aPos * uHalf * uScale + vOffset;
    float w = (uFocal - vW.z) / uFocal;
    vec2 p = uSquash * vW.xy / w;
    vec2 ndc = vec2(uCenter.x + p.x, uScreen.y - uCenter.y + p.y) / uScreen * 2.0 - 1.0;
    gl_Position = vec4(ndc * w, 0.0, w);
}
"""

CUBE_FS = COMMON + """
flat in mat3 vRot;
flat in vec3 vOffset;
uniform vec2 uCenter, uScreen;
uniform vec4 uRect;
uniform sampler2D uTex;
uniform float uHalf, uScale, uFocal, uTime, uHue, uHasTex, uFlash;
uniform int uStyle;
in vec3 vP, vL, vW;
flat in vec3 vN;
out vec4 frag;

// What is on the desktop behind this pixel (y-down screen pixels).
vec3 backdrop(vec2 px, float lod) {
    if (uHasTex < 0.5) {
        vec2 q = (px - uCenter) / uHalf;
        return mix(vec3(0.10, 0.12, 0.2), hue(uHue + q.x * 0.1), 0.35 + 0.25 * sin(q.y * 2.0 + q.x));
    }
    return textureLod(uTex, clamp((px - uRect.xy) / uRect.zw, 0.004, 0.996), lod).rgb;
}

// Trace a view ray through solid glass, bouncing inside until it escapes.
vec2 glassExit(vec3 rd, vec3 n, float ior, out float seam) {
    vec3 d = refract(rd, n, 1.0 / ior) + 1e-5, p = vP, o = d;
    seam = 0.0;
    for (int i = 0; i < 4; i++) {
        vec3 t = (sign(d) - p) / d;
        float tm = min(t.x, min(t.y, t.z));
        p += d * tm;
        vec3 nn = -sign(d) * step(t.xyz, t.yzx) * step(t.xyz, t.zxy);
        vec3 a = abs(p) * (1.0 - abs(nn));
        seam += smoothstep(0.955, 0.995, max(a.x, max(a.y, a.z))) * (i == 0 ? 1.0 : 0.35);
        o = refract(d, nn, ior);
        if (dot(o, o) > 0.0) break;
        d = reflect(d, nn) + 1e-5; o = d;
    }
    vec3 q = vRot * p * uHalf * uScale + vOffset;
    vec3 w = vRot * o;
    vec2 e = q.xy + w.xy / max(-w.z, 0.4) * uHalf * 0.8;
    return uCenter + vec2(e.x, -e.y);
}

void main() {
    vec3 N = normalize(vRot * vN);
    if (!gl_FrontFacing) N = -N;
    vec3 rdW = normalize(vW - vec3(0.0, 0.0, uFocal));
    vec3 rd = transpose(vRot) * rdW;
    vec3 L = normalize(vec3(-0.45, 0.75, 0.6));
    float ndl = max(dot(N, L), 0.0);
    float spec = pow(max(dot(reflect(rdW, N), L), 0.0), 40.0);
    float fres = pow(1.0 - max(dot(-rdW, N), 0.0), 3.0);
    vec3 an = 1.0 - abs(vN), ap = abs(vP) * an;
    float edge = 1.0 - max(ap.x, max(ap.y, ap.z));       // 0 on an edge, 1 mid-face
    vec2 uv = abs(vN.x) > 0.5 ? vP.yz : (abs(vN.y) > 0.5 ? vP.zx : vP.xy);
    vec2 px = vec2(gl_FragCoord.x, uScreen.y - gl_FragCoord.y);
    vec3 tint = hue(uHue + dot(vL, vec3(0.08, 0.11, 0.05)));
    vec3 c; float a = 1.0;

    if (uStyle == 0) {                                    // GLASS
        vec3 n = vN; float s0, s1, s2;
        c.r = backdrop(glassExit(rd, n, 1.15, s0), 0.0).r;
        c.g = backdrop(glassExit(rd, n, 1.19, s1), 0.0).g;
        c.b = backdrop(glassExit(rd, n, 1.23, s2), 0.0).b;
        c = c * mix(vec3(0.97), tint, 0.16) + vec3(s0, s1, s2) * 0.28 * (0.5 + tint);
        c += tint * fres * 0.7 + spec * 0.9 + 0.05 * ndl;
        c += tint * exp(-edge * 22.0) * 0.45;
    } else if (uStyle == 1) {                             // NEON
        vec2 g = abs(fract(uv * 3.0 + 0.5) - 0.5) / fwidth(uv * 3.0);
        float grid = 1.0 - min(min(g.x, g.y), 1.0);
        float pulse = pow(0.5 + 0.5 * sin(length(vL) * 7.0 - uTime * 5.0), 6.0);
        c = tint * (grid * (0.25 + 1.1 * pulse) + exp(-edge * 9.0) * 0.8 + 0.05);
        a = gl_FrontFacing ? 0.42 : 0.30;
        c *= gl_FrontFacing ? 1.0 : 0.5;
    } else if (uStyle == 2) {                             // PLASMA
        vec3 q = vL * 2.2; float t = uTime * 0.9;
        q += 0.7 * sin(q.yzx * 1.7 + t); q += 0.5 * sin(q.zxy * 2.6 - t * 1.3);
        float v = sin(q.x + q.y) + sin(q.y * 1.3 + q.z) + sin(q.z - q.x);
        c = hue(uHue + v * 0.16) * (0.55 + 0.45 * sin(v * 3.0 + t));
        c += hue(uHue + 0.12) * pow(1.0 - abs(sin(v * 2.0)), 6.0) * 0.8;
        c = c * (0.55 + 0.6 * ndl) + spec * 0.6 + tint * fres * 0.4;
    } else if (uStyle == 3) {                             // GALAXY: a window into space
        vec3 ro = vL; c = vec3(0.005, 0.004, 0.02);
        for (int i = 0; i < 11; i++) {
            vec3 p = ro + rd * (0.08 + float(i) * 0.22);
            float r = length(p), th = r * 3.2 - uTime * 0.35;
            p.xz = mat2(cos(th), -sin(th), sin(th), cos(th)) * p.xz;
            float d = noise(p * 2.6 + 4.0) * 0.65 + noise(p * 6.5) * 0.35;
            d = smoothstep(0.46, 0.85, d) * exp(-r * 0.7);
            c += hue(uHue + d * 0.35 + r * 0.22) * d * 0.29;
        }
        for (int i = 0; i < 6; i++) {
            float sc = 5.0 + float(i) * 2.0;
            vec3 p = (ro + rd * (0.3 + float(i) * 0.5)) * sc, id = floor(p);
            float h = hash(id + float(i) * 13.0);
            if (h > 0.86) {
                float d = length(cross(fract(p) - 0.5, rd));
                c += mix(vec3(1.0), hue(h * 37.0), 0.35) * smoothstep(0.17, 0.0, d)
                     * (0.65 + 0.35 * sin(uTime * 3.0 + h * 900.0));
            }
        }
        float core = length(cross(ro, rd));
        c += (hue(uHue + 0.1) + 0.5) * (0.018 / (core * core + 0.02));
        c += tint * (fres * 0.5 + exp(-edge * 26.0) * 0.5) + spec * 0.35;
    } else if (uStyle == 4) {                             // HOLOGRAM
        float glitch = step(0.965, hash(vec3(floor(px.y / 9.0), floor(uTime * 14.0), 1.0)));
        float scan = 0.55 + 0.45 * sin(px.y * 1.6 - uTime * 14.0);
        float sweep = exp(-20.0 * abs(fract(uTime * 0.35) * 2.6 - 1.3 - vW.y / uHalf));
        vec2 u = uv + glitch * 0.25;
        float glyph = step(0.55, hash(vec3(floor(u * 6.0), floor(uTime * 2.0) + dot(vN, vec3(3, 5, 7)))));
        vec2 cell = abs(fract(u * 6.0) - 0.5);
        glyph *= step(max(cell.x, cell.y), 0.27);
        c = mix(vec3(0.15, 0.85, 1.0), tint, 0.3)
            * (scan * 0.28 + glyph * 0.38 + exp(-edge * 11.0) * 0.8 + sweep * 0.9 + fres * 0.5 + glitch * 0.5);
        a = 0.26; c *= gl_FrontFacing ? 1.0 : 0.45;
    } else if (uStyle == 5) {                             // DISCO: every tile mirrors the desktop
        vec2 g = uv * 3.5, id = floor(g), f = fract(g) - 0.5;
        vec3 k = vec3(id, dot(vN, vec3(3, 5, 7)));
        vec3 j = vec3(hash(k), hash(k + 7.7), hash(k + 3.3)) - 0.5;
        vec3 M = normalize(N + j * 0.55 + vRot * (abs(vN.x) > 0.5 ? vec3(0, f) : abs(vN.y) > 0.5 ? vec3(f.y, 0, f.x) : vec3(f, 0)) * 0.25);
        vec3 r = reflect(rdW, M);
        c = backdrop(uCenter + vec2(r.x, -r.y) * uHalf * 1.7, 2.0);
        c = mix(vec3(dot(c, vec3(0.333))), c, 1.35) * 0.75 + 0.06;
        float tw = pow(max(dot(r, L), 0.0), 14.0);
        c += hue(uHue + hash(k + 1.1) * 0.8 + uTime * 0.1) * (tw * 1.7 + 0.12) + pow(tw, 5.0) * 1.2;
        c *= smoothstep(0.5, 0.44, max(abs(f.x), abs(f.y))) * 0.9 + 0.1;
    } else {                                              // NEGATIVE: the original idea, per pixel
        c = 1.0 - backdrop(px, 0.0);
        vec3 avg = 1.0 - backdrop(uCenter, 8.0);
        c = mix(c, avg, 0.25);
        c = mix(c, step(0.5, avg), 0.35 * (1.0 - 2.0 * abs(dot(avg, vec3(0.333)) - 0.5)));
        c = c * (0.7 + 0.4 * ndl) + spec * 0.4 + exp(-edge * 24.0) * 0.35;
        a = 0.94;
    }
    c += uFlash * (0.35 + 0.65 * tint);
    frag = vec4(clamp(c, 0.0, 1.0), a);
}
"""

# ------------------------------------- 2D quad: glow, shadow, edges and rings
QUAD_VS = COMMON + """
layout(location = 0) in vec2 aPos;
uniform vec2 uCenter, uScreen;
uniform float uRadius;
out vec2 vQ;
void main() {
    vQ = aPos * uRadius;                                   // y-down pixels from centre
    vec2 ndc = (uCenter + vQ) / uScreen * 2.0 - 1.0;
    gl_Position = vec4(ndc.x, -ndc.y, 0.0, 1.0);
}
"""

HALO_FS = COMMON + """
uniform vec4 uSeg[12];
uniform float uVis[12];
uniform float uRadius, uHalf, uHue, uTime, uAmount;
uniform int uPass;
in vec2 vQ;
out vec4 frag;
void main() {
    float rim = uPass == 0 ? smoothstep(1.0, 0.55, length(vQ) / uRadius) : smoothstep(0.0, 25.0, uRadius - length(vQ));
    if (uPass == 0) {                                      // drop shadow + ambient glow
        float s = length(vQ - vec2(0.12, 0.35) * uHalf) / uHalf;
        float shadow = 0.42 * exp(-s * s * 0.55) * rim;
        float g = length(vQ) / uHalf;
        vec3 glow = hue(uHue + 0.08 * sin(uTime + atan(vQ.y, vQ.x) * 2.0)) * exp(-g * g * 0.42) * 0.30 * uAmount * rim;
        frag = vec4(glow, max(shadow, light(glow).a));
        return;
    }
    vec3 c = vec3(0.0);
    for (int i = 0; i < 12; i++) {
        vec2 a = uSeg[i].xy, ab = uSeg[i].zw - a;
        float t = clamp(dot(vQ - a, ab) / max(dot(ab, ab), 1e-3), 0.0, 1.0);
        float d = length(vQ - a - ab * t);
        vec3 h = hue(uHue + float(i) * 0.025 + t * 0.06);
        float run = pow(0.5 + 0.5 * sin(t * 6.28318 + float(i) * 1.7 - uTime * 3.0), 8.0);
        c += uVis[i] * (smoothstep(1.9, 0.5, d) * (h * 0.6 + 0.3)
                        + h * exp(-d * 0.16) * (0.16 + 0.35 * run));
    }
    frag = light(c * uAmount * rim);
}
"""

# Rings and bolts cover a lot of screen but light up little of it, so their
# geometry hugs the lit part instead of filling a whole square.
RING_VS = COMMON + """
layout(location = 0) in vec2 aPos;                         // angle, 0 inner / 1 outer
uniform vec2 uCenter, uScreen;
uniform float uInner, uOuter;
out vec2 vQ;
void main() {
    vQ = vec2(cos(aPos.x), sin(aPos.x)) * mix(uInner, uOuter, aPos.y);
    vec2 ndc = (uCenter + vQ) / uScreen * 2.0 - 1.0;
    gl_Position = vec4(ndc.x, -ndc.y, 0.0, 1.0);
}
"""

BOLT_VS = COMMON + """
layout(location = 0) in vec2 aPos;
uniform vec2 uCenter, uScreen, uA, uB;
out vec2 vQ;
void main() {
    vec2 d = (uB - uA) / max(length(uB - uA), 1.0);
    vQ = d * aPos.x * (length(uB - uA) * 0.5 + 40.0) + vec2(-d.y, d.x) * aPos.y * 130.0;
    vec2 ndc = (uCenter + vQ) / uScreen * 2.0 - 1.0;
    gl_Position = vec4(ndc.x, -ndc.y, 0.0, 1.0);
}
"""

RING_FS = COMMON + """
uniform float uRadius, uAge, uHue, uPower, uFront, uWidth;
in vec2 vQ;
out vec4 frag;
void main() {
    float px = length(vQ), d = px / uRadius;
    vec3 k = (px - uFront) / uWidth + vec3(0.7, 0.0, -0.7);  // split into a rainbow
    vec3 c = exp(-k * k) * (0.45 + hue(uHue)) * pow(1.0 - uAge, 1.6) * uPower;
    c += hue(uHue) * exp(-px * px / 3000.0) * pow(1.0 - uAge, 6.0) * uPower;
    frag = light(c * smoothstep(1.0, 0.95, d));
}
"""

# ------------------------------------------------------------------ particles
SPARK_VS = COMMON + """
layout(location = 0) in vec4 aPosLifeSize;
layout(location = 1) in vec3 aColor;
uniform vec2 uScreen;
out vec3 vC;
void main() {
    vec2 ndc = aPosLifeSize.xy / uScreen * 2.0 - 1.0;
    gl_Position = vec4(ndc.x, -ndc.y, 0.0, 1.0);
    gl_PointSize = aPosLifeSize.w * (0.35 + 0.65 * aPosLifeSize.z);
    vC = aColor * aPosLifeSize.z;
}
"""

SPARK_FS = COMMON + """
in vec3 vC;
out vec4 frag;
void main() {
    vec2 q = gl_PointCoord * 2.0 - 1.0;
    float d = dot(q, q);
    float star = exp(-abs(q.x * q.y) * 40.0) * 0.35;
    float g = (exp(-d * 5.0) + exp(-d * 40.0) + star) * smoothstep(1.0, 0.4, d);
    frag = light(vC * g + exp(-d * 60.0) * length(vC) * 0.4);
}
"""

# ------------------------------------------------------------------- portals
PORTAL_FS = COMMON + """
uniform float uRadius, uOpen, uHue, uTime;
in vec2 vQ;
out vec4 frag;
void main() {
    vec2 q = vQ / (uRadius * max(uOpen, 0.01));
    float d = length(q), a = atan(q.y, q.x);
    float wob = 0.72 + 0.025 * sin(a * 5.0 + uTime * 9.0) + 0.015 * sin(a * 9.0 - uTime * 13.0);
    float inside = smoothstep(wob, wob - 0.04, d);
    float arms = 0.5 + 0.5 * sin(a * 3.0 + 9.0 * log(d + 0.05) + uTime * 11.0);
    vec3 c = hue(uHue + d * 0.4) * arms * arms * d * 1.1 * inside;
    float rim = exp(-abs(d - wob) * 26.0) + 0.35 * exp(-abs(d - wob) * 8.0);
    c += (hue(uHue + a * 0.16) * 0.9 + 0.25) * rim;
    float fade = smoothstep(1.0, 0.85, d) * min(1.0, uOpen * 4.0);
    vec4 l = light(c * fade);
    frag = vec4(l.rgb, max(l.a, 0.88 * inside * fade));
}
"""

# ----------------------------------------------------------------- lightning
BOLT_FS = COMMON + """
uniform vec2 uA, uB;
uniform float uAge, uHue, uSeed, uTime;
in vec2 vQ;
out vec4 frag;
void main() {
    vec2 ab = uB - uA, n = vec2(-ab.y, ab.x) / max(length(ab), 1.0);
    float len = length(ab), along = dot(vQ - uA, ab) / max(len * len, 1.0);
    float t = clamp(along, 0.0, 1.0), pin = sin(t * 3.14159);
    float off = dot(vQ - uA, n), glow = 0.0;
    for (int i = 0; i < 2; i++) {                          // a main bolt and a fainter fork
        float s = uSeed + float(i) * 31.7, f = floor(uTime * 12.0);
        float j = (noise(vec3(t * len / 70.0, s, f)) - 0.5) * 90.0
                + (noise(vec3(t * len / 17.0, s + 5.0, f)) - 0.5) * 26.0;
        float d = length(vec2(off - j * pin * (1.0 + float(i)), (along - t) * len));
        glow += (smoothstep(2.4, 0.4, d) + 0.5 * exp(-d * 0.11)) * (i == 0 ? 1.0 : 0.4);
    }
    vec3 c = (hue(uHue) * 0.75 + 0.3) * glow * pow(1.0 - uAge, 1.5);
    frag = light(c);
}
"""
