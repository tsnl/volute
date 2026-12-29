// The texture heap: pictures packed into the pages of a few arrays, one for each class of format, and a table that says
// where each level of each picture is. A texture is its place in the table, so any shader may sample any of them.
@group(1) @binding(0) var<storage, read> textures: array<u32>;
@group(1) @binding(1) var linear: sampler;
@group(1) @binding(2) var pages_bc1_srgb: texture_2d_array<f32>;
@group(1) @binding(3) var pages_rgba8: texture_2d_array<f32>;
fn filtered(class_: u32, at: vec2<f32>, page: u32) -> vec4<f32> {
  if (class_ == 0u) { return textureSampleLevel(pages_bc1_srgb, linear, at / vec2<f32>(textureDimensions(pages_bc1_srgb)), page, 0.0); }
  return textureSampleLevel(pages_rgba8, linear, at / vec2<f32>(textureDimensions(pages_rgba8)), page, 0.0);
}
fn texel(class_: u32, at: vec2<f32>, page: u32) -> vec4<f32> {
  if (class_ == 0u) { return textureLoad(pages_bc1_srgb, vec2<u32>(at), page, 0); }
  return textureLoad(pages_rgba8, vec2<u32>(at), page, 0);
}
// Where `t` is within one repeat: 0 repeats, 1 mirrors, 2 clamps.
fn wrapped(how: u32, t: f32) -> f32 {
  if (how == 2u) { return clamp(t, 0.0, 1.0); }
  if (how == 1u) { return 1.0 - abs(1.0 - (t - 2.0 * floor(t * 0.5))); }
  return t - floor(t);
}
fn sampled_level(kind: u32, level: u32, uv: vec2<f32>) -> vec4<f32> {
  let corner = textures[level]; let page = textures[level + 1u]; let extent = textures[level + 2u];
  let origin = vec2<f32>(f32(corner & 65535u), f32(corner >> 16u)); let size = vec2<f32>(f32(extent & 65535u), f32(extent >> 16u));
  let how = vec2<u32>((kind >> 4u) & 3u, (kind >> 6u) & 3u);
  let at = vec2<f32>(wrapped(how.x, uv.x), wrapped(how.y, uv.y)) * size;
  // Half a texel inside its edges, the four texels a sampler mixes are the picture's own. Past that, a clamped or
  // mirrored edge gives its last texel, and a repeated one mixes in the far side's.
  let inside = clamp(at, vec2<f32>(0.5), size - vec2<f32>(0.5));
  let seam = (at != inside) & (how == vec2<u32>(0u));
  if (!any(seam)) { return filtered(kind & 15u, origin + inside, page); }
  let from_ = select(inside, at, seam) - vec2<f32>(0.5); let low = floor(from_); let part = from_ - low;
  let a = origin + (low + size) % size; let b = origin + (low + vec2<f32>(1.0)) % size;
  return mix(mix(texel(kind & 15u, a, page), texel(kind & 15u, vec2<f32>(b.x, a.y), page), part.x), mix(texel(kind & 15u, vec2<f32>(a.x, b.y), page), texel(kind & 15u, b, page), part.x), part.y);
}
fn sample_at(id: u32, uv: vec2<f32>, lod: f32) -> vec4<f32> {
  if (id >= textures[0]) { return vec4<f32>(1.0); }
  let first = textures[4u + id * 4u]; let count = textures[5u + id * 4u]; let kind = textures[6u + id * 4u];
  let at = clamp(lod, 0.0, f32(count - 1u)); let low = u32(at); let between = at - f32(low);
  let near = sampled_level(kind, first + low * 4u, uv);
  if (between == 0.0) { return near; }
  return mix(near, sampled_level(kind, first + (low + 1u) * 4u, uv), between);
}
