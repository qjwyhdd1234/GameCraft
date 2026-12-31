// GLSL ES 3.00 shaders derived from Lumen-Hologram, upgraded for GameCraft:
// 1. Dynamic 3-stop RGB palette uniforms (supports amber, cyan, emerald, coral, violet, etc.)
// 2. Transparent premultiplied-alpha compositing + light-theme contrast boost
// 3. Directional acoustic reactivity (listening inward capture vs speaking outward waves)
// 4. Boot ignition gather convergence & compact fast morph bridge mode

export const COMMON_GLSL = `
precision highp float;
precision highp int;
uniform vec4 frame;     // framebuffer w, h, projection scale, optical center y from bottom
uniform vec4 timeFx;    // time, layer separation, live audio envelope, lightTheme (0 dark / 1 light)
uniform vec4 look;      // paletteBlend (unused legacy slot), faceTintSlot, morphProgress, energyGain
uniform vec4 impulse;   // pressure wave xy, wave radius, amplitude
uniform vec4 viewFx;    // parallax xy, stage scale, central beacon strength
uniform vec4 shapeFx;   // twist, ripple amplitude, field phase, bridge kind (0..4)
uniform vec4 audioFx;   // voiceDir (-1 inward, 0 neutral, +1 outward), bootGather (0..1), strokeBoost, flareScale
uniform vec3 uColorLow;
uniform vec3 uColorHigh;
uniform vec3 uColorHot;
uniform vec3 uColorLowB;
uniform vec3 uColorHighB;
uniform vec3 uColorHotB;

const float PI = 3.14159265;
float sat(float v) { return clamp(v, 0., 1.); }
float sq(float x) { return x * x; }

float hash(float p) {
  p = fract(p * .1031);
  p *= p + 33.33;
  p *= p + p;
  return fract(p);
}

float hash2(vec2 p) {
  vec3 p3 = fract(p.xyx * vec3(.1031, .1030, .0973));
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}

float quintic(float x) {
  float c = sat(x);
  return c * c * c * (c * (c * 6. - 15.) + 10.);
}

vec3 rgb2hsv(vec3 c) {
  vec4 K = vec4(0., -1. / 3., 2. / 3., -1.);
  vec4 p = mix(vec4(c.bg, K.wz), vec4(c.gb, K.xy), step(c.b, c.g));
  vec4 q = mix(vec4(p.xyw, c.r), vec4(c.r, p.yzx), step(p.x, c.r));
  float d = q.x - min(q.w, q.y);
  float e = 1e-4;
  return vec3(abs(q.z + (q.w - q.y) / (6. * d + e)), d / (q.x + e), q.x);
}

vec3 hsv2rgb(vec3 c) {
  vec4 K = vec4(1., 2. / 3., 1. / 3., 3.);
  vec3 p = abs(fract(c.xxx + K.xyz) * 6. - K.www);
  return c.z * mix(K.xxx, clamp(p - K.xxx, 0., 1.), c.y);
}

// Perceptual vivid color blend:
// - Neighboring hues (|dh| < 0.34, e.g. Cyan<->Emerald, Emerald<->Amber, Amber<->Coral):
//   follow shortest HSV arc so colors stay jewel-bright without dipping into gray.
// - Complementary hues (|dh| >= 0.34, e.g. Amber<->Ice-Blue):
//   use energy-preserving optical cross-fade so warm gold never detours through pink/magenta.
vec3 mixVivid(vec3 a, vec3 b, float t) {
  float k = quintic(t);
  float lumA = max(a.r, max(a.g, a.b));
  float lumB = max(b.r, max(b.g, b.b));
  if (lumA < .001 || lumB < .001) return mix(a, b, k);
  vec3 ha = rgb2hsv(a);
  vec3 hb = rgb2hsv(b);
  float dh = fract(hb.x - ha.x + .5) - .5;
  if (abs(dh) >= .34) {
    vec3 lin = mix(a, b, k);
    float targetLum = mix(lumA, lumB, k);
    float curLum = max(lin.r, max(lin.g, lin.b));
    return curLum > .001 ? lin * mix(1., targetLum / curLum, .55) : lin;
  }
  float h = fract(ha.x + dh * k);
  float s = mix(ha.y, hb.y, k);
  float mid = 4. * k * (1. - k);
  s = clamp(s + mid * .06 * min(ha.y, hb.y), 0., 1.);
  float v = mix(ha.z, hb.z, k) * (1. + mid * .03);
  return hsv2rgb(vec3(h, s, v));
}

vec3 inkPalette(vec3 lowC, vec3 highC, vec3 hotC, float tone) {
  float t = sat(tone);
  vec3 base = mix(lowC, highC, t);
  float hot = smoothstep(.66, 1., t);
  return base + hot * hotC;
}

vec4 projectAt(vec3 p) {
  float w = 1. - p.z * .18;
  return vec4(
    p.x * frame.z * 2. / frame.x,
    (p.y * frame.z * 2. + w * (frame.w * 2. - frame.y)) / frame.y,
    -p.z * .158,
    w
  );
}

float waveAt(vec3 p) {
  float d = length(p.xy / (1. - p.z * .18) - impulse.xy);
  return exp(-86. * sq(d - impulse.z)) * impulse.w;
}

vec3 react(vec3 p, float f) {
  p.xy += .099 * f * normalize(p.xy - impulse.xy + vec2(.0001));
  p.z += .148 * f;
  return p;
}

vec3 deform(vec3 p) {
  float amp = shapeFx.y;
  float phase = shapeFx.z;
  float t = timeFx.x;
  float angle = shapeFx.x * p.y * 2.7 + amp * .44 * sin(p.y * 4. + t + phase);
  p.xz = mat2(cos(angle), sin(angle), -sin(angle), cos(angle)) * p.xz;
  float v = sin(p.x * (4. + 1.4 * sin(phase)) + 2.2 * p.y + .92 * t + phase) * cos(p.z * 4.2 - .57 * t);
  p.y += amp * (v * .197 + .1 * sin(2.15 * p.z + t + phase));
  p.xz *= 1. + amp * .161 * sin(p.y * 5. + t + phase);
  return p;
}
`;

export const STROKE_VERT_GLSL = `
layout(location=0) in vec4 pointA;
layout(location=1) in vec4 endA;
layout(location=2) in vec4 styleA;
layout(location=3) in vec4 splitA;
layout(location=4) in vec4 pointB;
layout(location=5) in vec4 endB;
layout(location=6) in vec4 styleB;
layout(location=7) in vec4 splitB;
uniform mat4 ma[24];
uniform mat4 mb[24];
out vec2 segment;
flat out vec2 span;
flat out vec3 radiance;

vec3 tintWith(vec4 data, vec4 style, float z, vec3 cLow, vec3 cHigh, vec3 cHot, float blueBias) {
  float run = style.z == 0. ? 0. : abs(fract(style.y - style.z * timeFx.x + .5) - .5);
  float signal = style.z == 0. ? 0. : exp(-run * run * 540.);
  float flicker = style.z == 0. ? 1. : .91 + .09 * sin(timeFx.x * 4. + 14. * style.y);
  float front = clamp(.76 + z * .61, .16, 1.43);
  float distanceGain = mix(front, clamp(.98 + .33 * z, .46, 1.5), blueBias);
  float energy = data.w * distanceGain * (1. + 2.65 * signal) * flicker;
  return inkPalette(cLow, cHigh, cHot, style.w + signal * .29) * energy;
}

// Coherent intermediate geometry during morph transitions.
// kind 0..3: Lumen canonical bridges (braided ring, spiral bundle, starburst, hourglass)
// kind 4: compact orbital contraction for crisp fast agent state transitions
vec3 bridge(float id, float u, float kind, float t) {
  float v = hash(id * 1.147), w = hash(id * 2.311), s = hash(id * 1.792);
  float a = 6.283185 * u + 3.4 * t;
  float b = floor(5. * v) / 5. * 6.283185;
  vec3 p;
  if (kind > 3.5) {
    // Airy hollow orbital vortex: keeps strokes evenly spread with zero center blowout
    float theta = a + 1.6 * (v - .5) + 3.6 * t;
    float phi = (w - .5) * 3.14159 + 2.1 * t;
    float r = .68 + .22 * cos(phi) + .08 * s;
    p = vec3(cos(theta) * r, .54 * sin(phi) + .10 * (v - .5), sin(theta) * r);
  } else if (kind < .5) {
    float phi = 3. * a - 7. * t + b;
    float r = .72 + .22 * cos(phi) + .055 * w;
    p = vec3(cos(a) * r, .27 * sin(phi) + .065 * (s - .5), sin(a) * r);
    float k = .52 + 1.63 * (t - .5);
    p.yz = mat2(cos(k), sin(k), -sin(k), cos(k)) * p.yz;
    p.xy = mat2(.955, .296, -.296, .955) * p.xy;
  } else if (kind < 1.5) {
    float x = 2. * u - 1.;
    float theta = x * 4.6 + floor(v * 3.) * 2.0944 + 7. * t + .41 * w;
    float r = .39 + .12 * cos(5. * x - 3. * t) + .11 * s;
    p = vec3(x * .98, sin(theta) * r, cos(theta) * r);
    p.xy = mat2(.946, .324, -.324, .946) * p.xy;
  } else if (kind < 2.5) {
    float theta = a + 2.5 * v + floor(3. * v) * 2.0944;
    float r = .24 + .72 * pow(w, .64);
    p = vec3(cos(theta) * r, sin(theta) * r, .33 * sin(4. * a + v * 6. + t * 2.));
    p.xy *= .82 + .18 * cos(theta * 6. - 7. * t + r * 5.);
  } else {
    float y = 2. * v - 1.;
    float r = .19 + .68 * pow(abs(y), 1.47) + .12 * w;
    float theta = floor(27. * u) * .232711 + 3.5 * y + 3. * t + s * .036;
    p = vec3(r * cos(theta), y * .86, r * sin(theta));
  }
  return p;
}

void main() {
  float id = float(gl_InstanceID) + .031;
  float f = 0.;
  float separation = timeFx.y;
  mat4 m = ma[int(styleA.x)];
  vec3 a = (m * vec4(pointA.xyz + splitA.xyz * separation, 1.)).xyz;
  vec3 b = (m * vec4(endA.xyz + splitA.xyz * separation, 1.)).xyz;
  vec3 center = (a + b) * .5;
  vec3 direction = (b - a) * .5;
  vec3 rgb = tintWith(endA, styleA, center.z, uColorLow, uColorHigh, uColorHot, look.x);
  float d = pointA.w;
  float morph = look.z;

  if (morph > 0.) {
    float tag = hash(id * .79);
    // Spherical wave sweep delay: morph ripples smoothly across latitude + radial shell
    float lat = sat(.5 + center.y * .46);
    float rad = sat(length(center) * .62);
    float delay = .055 * tag + .085 * lat + .05 * rad;
    f = quintic(sat((morph - delay) / .81));
    float w = 4. * f * (1. - f);
    mat4 tm = mb[int(styleB.x)];
    vec3 c = (tm * vec4(pointB.xyz + splitB.xyz * separation, 1.)).xyz;
    vec3 e = (tm * vec4(endB.xyz + splitB.xyz * separation, 1.)).xyz;
    vec3 tc = (c + e) * .5;
    float focusScale = shapeFx.w > 3.5 ? .36 : .78;
    float focus = quintic(sat(f / .38)) * (1. - quintic(sat((f - .62) / .38))) * focusScale;
    float origin = .5 + atan(center.y, center.x + .000001) / 6.2831853;
    float dest = .5 + atan(tc.y, tc.x + .000001) / 6.2831853;
    float travel = quintic(sat((morph - .22) / .56));
    float track = origin + travel * (fract(dest - origin + .5) - .5) + .014 * (tag - .5);
    if (shapeFx.w > .5 && shapeFx.w < 1.5) {
      track = mix(clamp(.5 + center.x * .48, .01, .99), clamp(.5 + tc.x * .48, .01, .99), travel) * .77 + .23 * tag;
    }
    vec3 path = bridge(id, track, shapeFx.w, morph);
    center = mix(mix(center, tc, travel), path, focus);
    direction = mix(direction, (e - c) * .5, f) * sq(1. - focus * .88);
    direction += w * (tc - center) * .009 * (1. - focus);
    // Crisp per-filament ignition wave: outgoing & incoming energy streams physically interweave
    float tintMix = quintic(sat((f - .16 + (hash(id * .61) - .5) * .52) / .54));
    vec3 rgbB = tintWith(endB, styleB, tc.z, uColorLowB, uColorHighB, uColorHotB, look.y);
    rgb = mixVivid(rgb, rgbB, tintMix);
    rgb *= 1. + w * .18;
    d = mix(mix(d, pointB.w, f), .78 + .92 * hash(id * 2.817), w * .72);
  }

  // Boot ignition gather: spiral particles collapse cleanly into the locked holographic core
  float gather = audioFx.y;
  if (gather > .001) {
    float gEase = gather * gather;
    float s1 = hash(id * 3.17);
    float s2 = hash(id * 5.41);
    float ang = gEase * (3.8 + s1 * 4.2);
    vec3 radialDir = normalize(center + vec3(s1 - .5, s2 - .5, hash(id * 7.13) - .5) * .25 + vec3(.0001));
    center += radialDir * gEase * (.42 + s2 * .68);
    center.xz = mat2(cos(ang), sin(ang), -sin(ang), cos(ang)) * center.xz;
    direction *= mix(1., .18, gEase);
    rgb *= mix(1., .55 + 1.45 * (1. - gather), gather);
  }

  vec3 first = deform(center - direction), last = deform(center + direction);
  center = (first + last) * .5;
  direction = (last - first) * .5;

  float pulse = waveAt(center);
  first = react(first, waveAt(first));
  last = react(last, waveAt(last));
  center = (first + last) * .5;
  direction = (last - first) * .5;
  rgb *= 1. + pulse * 2.85;

  // Upgraded directional acoustic waveform response:
  // voiceDir < 0 (listening): inward focusing capture waves
  // voiceDir > 0 (speaking): multi-band outward harmonic radiation
  float voice = timeFx.z;
  float vDir = audioFx.x;
  float r1 = length(first), r2 = length(last), radial = length(center);
  if (voice > .001) {
    float wavePhase = vDir < -.1 ? (radial * 24. + timeFx.x * 11.5) : (radial * 26. - timeFx.x * 11.5);
    float harmonic = sin(wavePhase) + .45 * sin(wavePhase * 1.9 + id * .07);
    float band1 = sin((vDir < -.1 ? r1 * 24. + timeFx.x * 11.5 : r1 * 26. - timeFx.x * 11.5));
    float band2 = sin((vDir < -.1 ? r2 * 24. + timeFx.x * 11.5 : r2 * 26. - timeFx.x * 11.5));
    float radialBias = vDir < -.1 ? -.045 : .055;
    float waveGain = vDir < -.1 ? .032 : .048;
    first *= 1. + voice * (radialBias + waveGain * band1);
    last *= 1. + voice * (radialBias + waveGain * band2);
    center = (first + last) * .5;
    direction = (last - first) * .5;
    rgb *= 1. + voice * (1.28 + harmonic * .62);
  }

  vec4 x = projectAt(center - direction), y = projectAt(center + direction);
  vec2 dp = (y.xy / y.w - x.xy / x.w) * frame.xy * .5;
  float l = length(dp);
  vec2 along = l > .001 ? dp / l : vec2(1., 0.);
  vec2 perp = vec2(-along.y, along.x);
  // Crisp hairline calibration: scale point sprites proportionally with viewport size
  // so 58px-118px orbs keep razor-fine Stark rings instead of chunky blobs
  float isPoint = step(l, .002);
  float lineFactor = clamp(frame.z / 300., .38, 3.6) * audioFx.z / max(.44, x.w);
  float dotFactor = clamp(frame.z / 360., .22, 3.2) / max(.44, x.w);
  float width = mix(max(d * lineFactor, .26), max(d * dotFactor, .45), isPoint);
  float r = .5 * width;
  float pad = r + 1.08;
  float end = gl_VertexID >= 2 ? 1. : 0.;
  float side = gl_VertexID % 2 == 0 ? 1. : -1.;
  vec4 clip = mix(x, y, end);
  vec2 delta = along * (end * 2. - 1.) * pad + perp * side * pad;
  clip.xy += delta * 2. * clip.w / frame.xy;
  clip.z -= .00145 * clip.w;
  gl_Position = clip;
  segment = vec2(mix(-pad, l + pad, end), side * pad);
  span = vec2(l, r);
  radiance = rgb;
}
`;

export const STROKE_FRAG_GLSL = `
in vec2 segment;
flat in vec2 span;
flat in vec3 radiance;
out vec4 color;
uniform float gain;
void main() {
  vec2 d = vec2(segment.x - clamp(segment.x, 0., span.x), segment.y);
  float dist = length(d);
  float c = clamp(span.y + .54 - dist, 0., 1.) * clamp(2. * span.y, 0., 1.);
  if (span.x < .002) {
    c *= mix(1., .11 + .89 * exp(-2.9 * sq(dist / max(span.y, .2))), smoothstep(.72, 2.83, span.y));
  }
  color = vec4(gain * c * radiance, 0.);
}
`;

export const FACE_VERT_GLSL = `
layout(location=0) in vec4 point;
layout(location=1) in vec4 style;
layout(location=2) in vec4 splitOffset;
uniform mat4 ma[24];
out vec3 world;
out vec3 raw;
flat out vec3 material;
void main() {
  vec3 p = (ma[int(style.x)] * vec4(point.xyz + timeFx.y * splitOffset.xyz, 1.)).xyz;
  p = deform(p);
  p = react(p, waveAt(p));
  float wave = sin(length(p) * 26. - timeFx.x * 10.5);
  p *= 1. + timeFx.z * (.03 + .022 * wave);
  world = p;
  raw = point.xyz;
  material = vec3(point.w, style.yz);
  gl_Position = projectAt(p);
}
`;

export const FACE_FRAG_GLSL = `
in vec3 world;
in vec3 raw;
flat in vec3 material;
uniform float opacity;
uniform float gain;
uniform vec3 uFaceLow;
uniform vec3 uFaceHigh;
uniform vec3 uFaceHot;
out vec4 color;
void main() {
  float y = world.y;
  if (opacity < .999) {
    float clip = smoothstep(-.3, .3, 2.92 * (opacity - .5) - y);
    if (clip < .015) discard;
  }
  vec3 normal = normalize(cross(dFdx(world), dFdy(world)));
  float rim = pow(1. - abs(normal.z), 3.);
  float lambert = abs(dot(normal, normalize(vec3(.16, .89, .63))));
  float grid = .5 + .5 * cos(raw.y * 332.);
  if (material.z > 1.5) grid = .5 + .5 * sin(127. * (raw.z - raw.x)) * sin(raw.x * 294.);
  float z = clamp(.78 + world.z * .49, .21, 1.38);
  float beam = exp(-186. * sq(y + 1.23 - 2.49 * fract(timeFx.x * .087)));
  float etch = material.z > 0. ? .68 + .32 * grid : 1.;
  float f = (.36 + .55 * lambert + rim * .98) * etch * z * (1. + beam * .7);
  color = vec4(inkPalette(uFaceLow, uFaceHigh, uFaceHot, material.y) * material.x * f * opacity * gain, 1.);
}
`;

export const SCREEN_VERT_GLSL = `
out vec2 uv;
void main() {
  uv = vec2((gl_VertexID & 1) * 2, gl_VertexID & 2);
  gl_Position = vec4(uv * 2. - 1., 0., 1.);
}
`;

export const FILTER_FRAG_GLSL = `
in vec2 uv;
uniform sampler2D source;
out vec4 color;
void main() {
  vec2 d = 1. / vec2(textureSize(source, 0));
  vec3 sum = texture(source, uv).rgb * 4.;
  sum += texture(source, uv + vec2(.95, .95) * d).rgb;
  sum += texture(source, uv + vec2(-.95, .95) * d).rgb;
  sum += texture(source, uv + vec2(.95, -.95) * d).rgb;
  sum += texture(source, uv + vec2(-.95, -.95) * d).rgb;
  sum += (texture(source, uv + vec2(1.42, 0.) * d).rgb + texture(source, uv - vec2(1.42, 0.) * d).rgb +
          texture(source, uv + vec2(0., 1.42) * d).rgb + texture(source, uv - vec2(0., 1.42) * d).rgb) * 1.18;
  color = vec4(sum / 12.72, 1.);
}
`;

export const GRADE_FRAG_GLSL = `
in vec2 uv;
out vec4 color;
uniform sampler2D original;
uniform sampler2D halfRes;
uniform sampler2D quarterRes;
uniform sampler2D eighthRes;
uniform sampler2D broad;
uniform sampler2D aura;
uniform sampler2D mist;
uniform float hdr;
uniform int bloomLevels;

void main() {
  vec2 q = (uv * frame.xy - vec2(.5 * frame.x, frame.w)) / viewFx.z;
  float morph = quintic(sat((look.z - .08) / .84));
  float t = timeFx.x;
  vec3 lamp = mixVivid(uColorHigh, uColorHighB, morph);

  vec3 raw = texture(original, uv).rgb / hdr;
  vec3 b1 = texture(halfRes, uv).rgb;
  vec3 b2 = texture(quarterRes, uv).rgb;
  vec3 b3 = bloomLevels > 3 ? texture(eighthRes, uv).rgb : b2 * .5;
  float lightTheme = timeFx.w;
  vec3 bloom = b1 * .36 + b2 * .34 + b3 * .34;
  if (bloomLevels > 4 && lightTheme < .5) {
    bloom += texture(broad, uv).rgb * .44 + texture(aura, uv).rgb * .48 + texture(mist, uv).rgb * .46;
  }

  vec3 bloomTint = mix(vec3(1., .76, .58), vec3(.74, .96, 1.), mix(look.x, look.y, morph));
  vec3 energy = raw * 1.12 + (bloom / hdr) * (lightTheme > .5 ? .34 : .64) * bloomTint;

  // Calibrated central optical star flare
  float y = q.y;
  float glint = exp(-abs(y) * 140.) * exp(-abs(q.x) * 3.1);
  float halo = exp(-3.8 * dot(q, q));
  float beacon = viewFx.w * audioFx.w * (1. + .06 * sin(2.63 * t) + timeFx.z * .82);
  energy += lamp * (.052 * halo + .92 * glint + .20 * exp(-abs(y) * 32. - abs(q.x) * 2.5)) * beacon * (lightTheme > .5 ? .55 : 1.);

  energy *= look.w;
  float scan = sin(gl_FragCoord.y * 2.097 + t * .82);
  energy *= 1. + .018 * scan;

  // Soft circular edge fade so bloom dissolves seamlessly
  vec2 centered = (uv - .5) * 2.;
  float edgeDist = length(centered);
  float radialMask = 1. - smoothstep(.80, .99, edgeDist);
  energy *= radialMask;
  raw *= radialMask;

  if (lightTheme > .5) {
    // Daylight Crystal Hologram (ZERO black backdrop, ZERO muddy rust):
    // Smooth exponential optical alpha preserves razor-fine anti-aliased hairlines
    // in vibrant sunlit amber / sapphire / emerald with a warm luminous star core.
    vec3 rawScaled = raw * look.w;
    float lumRaw = max(rawScaled.r, max(rawScaled.g, rawScaled.b));
    float lumGlow = max(energy.r, max(energy.g, energy.b));

    float strokeAlpha = 1. - exp(-lumRaw * 1.55);
    float glowAlpha = (1. - exp(-lumGlow * .62)) * .34;
    float alpha = clamp(max(strokeAlpha, glowAlpha), 0., .96);

    vec3 lowMix = mixVivid(uColorLow, uColorLowB, morph);
    vec3 highMix = mixVivid(uColorHigh, uColorHighB, morph);
    // Rich vibrant jewel-gold / azure / jade with sunlit gold core that pops crisply at 26px on white glass
    vec3 jewelMid = mix(highMix * .88, lowMix * .96, .32);
    vec3 jewelBright = mix(highMix, vec3(1., .90, .52), .22);
    vec3 coreHot = mix(highMix, vec3(1., .92, .62), .48);

    vec3 col = mix(jewelMid, jewelBright, smoothstep(.22, 1.15, lumRaw));
    col = mix(col, coreHot, smoothstep(1.35, 3.2, lumRaw));
    // Soft feathered outer aura stays bright sunlit tint rather than gray haze
    vec3 auraCol = mix(highMix, vec3(1., .94, .82), .18);
    vec3 finalCol = mix(auraCol, col, clamp(strokeAlpha / max(alpha, .001), 0., 1.));

    vec3 premul = min(finalCol * alpha, vec3(alpha));
    color = vec4(premul, alpha);
  } else {
    vec3 lit = 1. - exp(-energy);
    lit = mix(lit, sqrt(max(vec3(0.), lit)), .135);
    float lumMax = max(lit.r, max(lit.g, lit.b));
    float alpha = clamp(lumMax * 1.05, 0., 1.);
    vec3 premul = min(lit, vec3(alpha));
    color = vec4(premul, alpha);
  }
}
`;
