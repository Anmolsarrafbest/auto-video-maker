import * as T from 'three';

function noise(x, y) {
  const seed = Math.sin(x * 127.1 + y * 311.7) * 43758.5453;
  return seed - Math.floor(seed);
}

function smoothNoise(x, y, period) {
  const ix = Math.floor(x);
  const iy = Math.floor(y);
  const ease = (t) => t * t * (3 - 2 * t);
  const u = ease(x - ix);
  const v = ease(y - iy);
  const value = (a, b) => noise(a % period, b);
  return T.MathUtils.lerp(
    T.MathUtils.lerp(value(ix, iy), value(ix + 1, iy), u),
    T.MathUtils.lerp(value(ix, iy + 1), value(ix + 1, iy + 1), u), v);
}

const palettes = {
  rock: [[49, 29, 24], [214, 145, 101]],
  ocean: [[22, 54, 100], [129, 166, 109]],
  metal: [[82, 106, 131], [216, 228, 232]],
  organic: [[31, 77, 78], [150, 220, 172]],
};
const textures = new Map();

export function surfaceMap(kind) {
  if (textures.has(kind)) return textures.get(kind);
  const width = 512, height = 256;
  const data = new Uint8Array(width * height * 4);
  const [dark, light] = palettes[kind];
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const u = x / width, v = y / height;
      const broad = smoothNoise(u * 9, v * 7, 9);
      const detail = smoothNoise(u * 35 + broad * 1.8, v * 30, 35);
      const grain = noise(x, y);
      let amount = .48 * broad + .33 * detail + .19 * grain;
      if (kind === 'metal') amount = .28 + .31 * broad + .21 * detail + .17 * noise(0, y);
      if (kind === 'ocean') amount = T.MathUtils.smoothstep(amount, .43, .63);
      const index = (y * width + x) * 4;
      for (let channel = 0; channel < 3; channel++) {
        data[index + channel] = Math.round(T.MathUtils.lerp(dark[channel], light[channel], amount));
      }
      data[index + 3] = 255;
    }
  }
  const texture = new T.DataTexture(data, width, height);
  texture.colorSpace = T.SRGBColorSpace;
  texture.wrapS = T.RepeatWrapping;
  texture.generateMipmaps = true;
  texture.minFilter = T.LinearMipmapLinearFilter;
  texture.magFilter = T.LinearFilter;
  texture.needsUpdate = true;
  textures.set(kind, texture);
  return texture;
}

export function studioBackground() {
  const canvas = document.createElement('canvas');
  canvas.width = 320;
  canvas.height = 568;
  const context = canvas.getContext('2d');
  context.fillStyle = '#05070f';
  context.fillRect(0, 0, canvas.width, canvas.height);
  for (const [x, y, radius, color] of [
    [114, 288, 228, 'rgba(31, 58, 91, .56)'],
    [255, 350, 177, 'rgba(42, 35, 69, .40)'],
  ]) {
    const light = context.createRadialGradient(x, y, 0, x, y, radius);
    light.addColorStop(0, color);
    light.addColorStop(1, 'rgba(0,0,0,0)');
    context.fillStyle = light;
    context.fillRect(0, 0, canvas.width, canvas.height);
  }
  const tex = new T.CanvasTexture(canvas);
  tex.colorSpace = T.SRGBColorSpace;
  return tex;
}
