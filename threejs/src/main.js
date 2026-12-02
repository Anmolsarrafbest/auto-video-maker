import * as T from 'three';
import {EffectComposer} from 'three/addons/postprocessing/EffectComposer.js';
import {RenderPass} from 'three/addons/postprocessing/RenderPass.js';
import {UnrealBloomPass} from 'three/addons/postprocessing/UnrealBloomPass.js';
import {OutputPass} from 'three/addons/postprocessing/OutputPass.js';
import {colors, particles, plasma} from './effects.js';
import {safeAnchor} from './layout.mjs';
import {studioBackground, surfaceMap} from './look.js';
import {narratedScene, templates} from './templates.js';
import './style.css';

const renderer = new T.WebGLRenderer({powerPreference: 'low-power', alpha: true, antialias: true});
renderer.toneMapping = T.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.06;
renderer.outputColorSpace = T.SRGBColorSpace;
renderer.localClippingEnabled = true;
document.body.append(renderer.domElement);
const camera = new T.PerspectiveCamera(36, 1, .1, 110);
const scene = new T.Scene();
const defaultBackground = studioBackground();
scene.background = defaultBackground;
scene.fog = new T.FogExp2('#0b101d', .024);
scene.add(new T.HemisphereLight(0xbbd9ff, 0x4a3145, 1.25));
for (const [color, intensity, position] of [
  [0xffaa69, 2.25, [4, 2, -2]], [0x70bfff, 3.0, [-4, .5, -2]], [0xffefe4, 2.8, [1, 4, 4]],
]) {
  const light = new T.DirectionalLight(color, intensity);
  light.position.set(...position);
  scene.add(light);
}
const stars = particles(720, 0x82b1e8, 4, (i) => [
  43 * Math.sin(i * 2.39996), 32 * Math.sin(i * 3.21215), -22 + 18 * Math.cos(i * 1.2176),
]);
scene.add(stars);
const renderTarget = new T.WebGLRenderTarget(1, 1, {
  type: T.HalfFloatType,
  samples: Math.min(4, renderer.capabilities.maxSamples),
});
const composer = new EffectComposer(renderer, renderTarget);
composer.addPass(new RenderPass(scene, camera));
const bloom = new UnrealBloomPass(new T.Vector2(1, 1), .31, .38, .82);
composer.addPass(bloom);
composer.addPass(new OutputPass());

const hud = document.createElement('div');
hud.className = 'hud';
hud.innerHTML = '<span>3D EXPLAINER</span><h1></h1><p></p><div class="metrics"></div>';
document.body.append(hud);
const callouts = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
callouts.classList.add('callouts');
document.body.append(callouts);

let stage, photoBackdrop, currentSpec, animate;
let transparent = false;
const position = new T.Vector3();
const clamp = T.MathUtils.clamp;

function updateSize() {
  camera.aspect = innerWidth / innerHeight;
  camera.fov = T.MathUtils.radToDeg(2 * Math.atan(Math.tan(T.MathUtils.degToRad(39 / 2)) / Math.min(1, camera.aspect / .75)));
  camera.updateProjectionMatrix();
  renderer.setSize(innerWidth, innerHeight);
  composer.setSize(innerWidth, innerHeight);
  bloom.setSize(Math.round(innerWidth / 2), Math.round(innerHeight / 2));
  callouts.setAttribute('viewBox', '0 0 ' + innerWidth + ' ' + innerHeight);
}
updateSize();
addEventListener('resize', updateSize);

function resetStage(spec) {
  if (stage) {
    scene.remove(stage);
    const resources = new Set();
    stage.traverse((node) => {
      if (node.geometry) resources.add(node.geometry);
      if (node.material) resources.add(node.material);
    });
    resources.forEach((resource) => resource.dispose());
  }
  stage = new T.Group();
  scene.add(stage);
  const props = spec.props ?? {title: '', subject: '', labels: []};
  hud.querySelector('h1').textContent = props.title ?? '';
  hud.querySelector('p').textContent = props.subject ?? '';
  hud.querySelector('.metrics').replaceChildren();
  callouts.replaceChildren();
  if (spec.template !== 'telemetry_card') {
    for (const label of props.labels ?? []) {
      const node = document.createElementNS(callouts.namespaceURI, 'g');
      for (const tag of ['path', 'circle', 'text']) node.append(document.createElementNS(callouts.namespaceURI, tag));
      node.lastChild.textContent = label;
      callouts.append(node);
    }
  }
  return stage;
}

function setScene(spec) {
  resetStage(spec);
  animate = spec.effect ? narratedScene(stage, spec.template, spec) : templates[spec.template](stage, spec.props);
  const metrics = hud.querySelector('.metrics');
  if ((!spec.effect && spec.template === 'micro_physics') || spec.template === 'telemetry_card') {
    const count = spec.template === 'micro_physics' ? 1 : spec.props.values.length;
    for (let i = 0; i < count; i++) {
      const metric = document.createElement('div');
      metric.append(document.createElement('small'), document.createElement('strong'));
      metric.querySelector('small').textContent = spec.template === 'micro_physics' ? 'SIMULATED IMPACTS' : spec.props.labels[i];
      metrics.append(metric);
    }
  }
}

function updateLabels(points, phase, width, height, layout) {
  const portrait = width < height;
  Array.from(callouts.children).forEach((node, index) => {
    const point = points[index];
    if (!point || phase < .07 + index * .13) {
      node.setAttribute('visibility', 'hidden');
      return;
    }
    node.removeAttribute('visibility');
    position.set(...point).project(camera);
    const [x, y] = safeAnchor((position.x + 1) * width / 2, (1 - position.y) * height / 2, width, height);
    const left = layout !== 'section' && index % 2 === 0;
    const edge = width * (left ? .076 : .84);
    const rows = layout === 'section' ? [.440, .547, .656]
      : portrait ? [.385, .607, .662] : [.425, .64, .705];
    const row = height * rows[index];
    const elbow = edge + (left ? 24 : -24) * width / 1080;
    node.children[0].setAttribute('d', ['M', edge, row, 'H', elbow, 'L', x, y].join(' '));
    node.children[1].setAttribute('cx', x);
    node.children[1].setAttribute('cy', y);
    node.children[1].setAttribute('r', Math.max(2, width * .003));
    node.children[2].setAttribute('x', edge);
    node.children[2].setAttribute('y', row - height * .009);
    node.children[2].setAttribute('text-anchor', left ? 'start' : 'end');
  });
}

window.renderSceneBeat = (specJson, timeSec) => {
  const serialized = typeof specJson === 'string' ? specJson : JSON.stringify(specJson);
  const spec = JSON.parse(serialized);
  if (!Object.hasOwn(templates, spec.template)) throw new Error('Unknown Three.js template');
  if (currentSpec !== serialized) {
    setScene(spec);
    currentSpec = serialized;
  }
  const time = clamp(timeSec, 0, spec.duration);
  const phase = time / spec.duration;
  const animated = animate(time, phase);
  const portraitDistance = !spec.effect && ['space_flyby', 'micro_physics'].includes(spec.template) ? 13
    : !spec.effect && spec.template === 'orbital_mechanism' ? 12.35 : 11.7;
  camera.position.set(.65 + .62 * Math.sin(phase * 2.5) + (animated.shake ?? 0), 2.25,
    (innerWidth >= innerHeight ? 11.8 : portraitDistance) - phase * .92 - (animated.punch ?? 0));
  camera.lookAt(0, -.08, 0);
  camera.updateMatrixWorld(true);
  stars.material.uniforms.clock.value = time;
  const labelPhase = spec.effect ? (time >= spec.cueTime ? .5 : 0) : phase;
  updateLabels(animated.points ?? animated, labelPhase, innerWidth, innerHeight, animated.layout);
  hud.querySelectorAll('strong').forEach((metric, i) => {
    if (spec.template === 'micro_physics') {
      const cycles = time * .24 * spec.props.speed;
      let hits = 0;
      for (let index = 0; index < Math.round(250 * spec.props.density); index++) {
        const initialPhase = (index * .61803398875) % 1;
        hits += Math.floor(initialPhase + cycles - .5) - Math.floor(initialPhase - .5);
      }
      metric.textContent = String(hits);
    } else if (spec.effect === 'counter_pop') {
      const elapsed = time - spec.cueTime;
      const value = spec.props.values[i];
      const progress = T.MathUtils.smoothstep(elapsed, 0, .42);
      metric.textContent = elapsed < 0 ? '—' : Number((value * progress).toFixed(2)) + ' ' + (spec.props.unit ?? '');
      metric.style.display = 'inline-block';
      metric.style.transform = 'scale(' + (1 + .16 * Math.sin(Math.PI * progress)) + ')';
    } else {
      metric.textContent = phase >= .14 + i * .16 ? (spec.props.values[i] + ' ' + (spec.props.unit ?? '')).trim() : '—';
    }
  });
  if (transparent) renderer.render(scene, camera);
  else composer.render(0);
};

window.initEphemeralBeat = async (module, spec, assets) => {
  const helpers = {colors, particles, plasma, surfaceMap};
  const configure = async (overrideAssets = assets) => {
    transparent = spec.route === 'original_with_3d_overlay';
    document.documentElement.style.background = transparent ? 'transparent' : '';
    document.body.style.background = transparent ? 'transparent' : '';
    renderer.setClearColor(0, transparent ? 0 : 1);
    const activeStage = resetStage(spec);
    if (photoBackdrop) {
      scene.remove(photoBackdrop);
      photoBackdrop.geometry?.dispose();
      photoBackdrop.material?.dispose();
      photoBackdrop = null;
    }
    if (overrideAssets?.photoUrl) {
      const texture = await new T.TextureLoader().loadAsync(overrideAssets.photoUrl);
      texture.colorSpace = T.SRGBColorSpace;
      const ratio = texture.image.width / texture.image.height;
      const height = Math.min(6.6, 6.8 / ratio);
      photoBackdrop = new T.Mesh(new T.PlaneGeometry(height * ratio, height),
        new T.MeshBasicMaterial({map: texture, color: 0xb6c3d5, toneMapped: false, fog: false}));
      photoBackdrop.position.set(0, -.50, -2.8);
      scene.add(photoBackdrop);
    }
    scene.background = transparent ? null : defaultBackground;
    stars.visible = !transparent && !overrideAssets?.photoUrl;
    hud.hidden = transparent;
    const portrait = innerWidth < innerHeight;
    camera.position.set(.65, 2.25, portrait ? 12.2 : 11.8);
    camera.lookAt(0, -.08, 0);
    camera.updateMatrixWorld(true);
    return {stage: activeStage, spec, helpers, camera};
  };
  const renderFrame = (timeSec, points = [], phase = 1, layout = '') => {
    stars.material.uniforms.clock.value = timeSec;
    camera.updateMatrixWorld(true);
    updateLabels(points, phase, innerWidth, innerHeight, layout);
    if (transparent) renderer.render(scene, camera);
    else composer.render(0);
  };
  await module.init(T, scene, camera, renderer, {
    configure,
    renderFrame,
    spec,
    helpers,
    render: (time, duration) => window.renderSceneBeat({...spec, duration}, time),
  }, assets);
  window.renderAt = module.renderAt;
};
