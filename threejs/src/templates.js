import * as T from 'three';
import {colors, particles, plasma, timedEffect} from './effects.js';
import {surfaceMap} from './look.js';

const {amber, gold, cyan} = colors;
const tau = Math.PI * 2;
const ease = (x) => {const n = T.MathUtils.clamp(x, 0, 1); return n * n * (3 - 2 * n);};

function metal(color, emissive = 0x000000, emissiveIntensity = 0, finish = 'metal') {
  const map = surfaceMap(finish);
  return new T.MeshStandardMaterial({color, map, bumpMap: map, bumpScale: finish === 'metal' ? .018 : .055,
    metalness: finish === 'metal' ? .43 : .08, roughness: finish === 'metal' ? .44 : .74,
    emissive, emissiveIntensity, dithering: true});
}

function mesh(parent, geometry, material, x = 0, y = 0, z = 0) {
  const object = new T.Mesh(geometry, material);
  object.position.set(x, y, z);
  parent.add(object);
  return object;
}

function group(parent) {
  const object = new T.Group();
  parent.add(object);
  return object;
}

function ring(parent, radius, color, width = .022) {
  const object = mesh(parent, new T.TorusGeometry(radius, width, 9, 96),
    new T.MeshBasicMaterial({color, transparent: true}));
  object.rotation.x = Math.PI / 2;
  return object;
}

function stream(parent, props, tint, offset, deflect = 1) {
  const field = particles(Math.round(250 * props.density), tint, 6, (i) => [
    0, offset + .52 * Math.sin(i * 2.399), 1.3 * Math.sin(i * 1.911),
  ]);
  field.material.uniforms.speed.value = .24 * props.speed;
  field.material.uniforms.deflect.value = deflect;
  parent.add(field);
  return (time) => {field.material.uniforms.clock.value = time;};
}

function space_flyby(stage, props) {
  const probe = group(stage);
  const titanium = metal(0x8ea8c5);
  const insulation = metal(0xb57c2f, 0x48210b, .48);
  mesh(probe, new T.BoxGeometry(1.12, .9, .88), insulation);
  const dish = mesh(probe, new T.SphereGeometry(.93, 48, 20, 0, tau, Math.PI * .69, Math.PI * .31),
    metal(0xdbebf3), 0, .73);
  dish.rotation.z = Math.PI;
  mesh(probe, new T.CylinderGeometry(.044, .08, .85, 12), titanium, 0, 1.23);
  mesh(probe, new T.SphereGeometry(.11, 16, 12), titanium, 0, 1.7);
  for (const side of [-1, 1]) {
    mesh(probe, new T.BoxGeometry(2, .075, .13), titanium, side * 1.35);
    for (let cell = 0; cell < 5; cell++) {
      mesh(probe, new T.BoxGeometry(.26, .078, .62), metal(0x134a81, 0x062644, .75), side * (1.13 + cell * .29));
    }
  }
  const barrier = mesh(stage, new T.PlaneGeometry(8, 5, 48, 32), plasma(), 0, -.25, -1.6);
  barrier.rotation.set(.25, -.25, -.64);
  const flow = stream(stage, props, gold, -.87);
  return (time, phase) => {
    probe.position.set(-1.2 + 2.4 * ease(phase), -.25 + .45 * ease(phase), .3);
    probe.rotation.set(.29 + .2 * phase, -.65 + 1.28 * phase, -.18);
    barrier.material.uniforms.clock.value = time;
    flow(time);
    return [[probe.position.x, 1.1, .55], [1.6, -.9, -.9]];
  };
}

function orbital_mechanism(stage, props) {
  const body = mesh(stage, new T.SphereGeometry(.87, 80, 56), metal(0xedbb89, 0x8d3b13, .2, 'rock'));
  const shell = mesh(stage, new T.SphereGeometry(1.28, 40, 24),
    new T.MeshBasicMaterial({color: cyan, transparent: true, opacity: .09, depthWrite: false}));
  const system = group(stage);
  system.rotation.set(.34, -.26, .17);
  for (const [radius, color] of [[1.28, cyan], [2.13, gold], [2.85, cyan]]) ring(system, radius, color).material.opacity = .74;
  const planet = mesh(system, new T.SphereGeometry(.23, 32, 24), metal(0x61bcdd, 0x2588a0, .75));
  const incoming = stream(stage, props, gold, .23);
  const outgoing = stream(stage, props, cyan, -.42, 1.2);
  return (time, phase) => {
    const a = phase * tau * props.speed + .5;
    planet.position.set(Math.cos(a) * 2.13, 0, Math.sin(a) * 2.13);
    body.rotation.y = time * .55;
    shell.scale.setScalar(1 + .034 * Math.sin(time * 4));
    incoming(time);
    outgoing(time + 1.8);
    system.updateWorldMatrix(true, true);
    return [planet.getWorldPosition(new T.Vector3()).toArray(), [0, .9, 0]];
  };
}

function micro_physics(stage, props) {
  const material = metal(0x82acbf, 0x081822, .3);
  const surface = group(stage);
  surface.rotation.set(.12, .2, -.13);
  mesh(surface, new T.BoxGeometry(5.9, .2, 3), material, 0, -.9);
  for (let row = 0; row < 5; row++) {
    for (let col = 0; col < 11; col++) {
      const y = -.69 + .12 * Math.sin((row + col) * 1.8);
      mesh(surface, new T.SphereGeometry(.19, 12, 9), material, (col - 5) * .49, y, (row - 2) * .5);
    }
  }
  const flow = stream(stage, props, cyan, .16, 1.1);
  const impacts = [-1.1, .25, 1.25].map((x) => {
    const effect = ring(surface, .31, gold, .033);
    effect.position.set(x, -.46, .3);
    return effect;
  });
  return (time) => {
    flow(time);
    impacts.forEach((effect, i) => {
      const pulse = (time * props.speed * 1.25 + i / impacts.length) % 1;
      effect.scale.setScalar(.25 + 2.55 * pulse);
      effect.material.opacity = (1 - pulse) * .88;
    });
    return [[.2, -.45, .4], [-1.25, .3, 0]];
  };
}

function cutaway_diagram(stage) {
  const parts = [.51, 1.02, 1.55].map((radius, i) => {
    const layer = group(stage);
    const material = metal([0xf8b472, 0xe5a689, 0x7496ac][i], [0x8c2e03, 0x232032, 0x091424][i], .28, 'rock');
    mesh(layer, new T.SphereGeometry(radius, 88, 56, 0, Math.PI), material);
    const crossSection = mesh(layer, new T.RingGeometry(i ? radius * .72 : 0, radius, 72),
      new T.MeshBasicMaterial({color: material.color, side: T.DoubleSide}));
    crossSection.position.z = -.012;
    return layer;
  });
  const field = group(stage);
  for (let i = 0; i < 5; i++) {
    const line = ring(field, 1.8 + .19 * i, cyan, .012);
    line.rotation.set(.17 + i * .47, .26, -.16);
    line.material.opacity = .28;
  }
  return (time, phase) => {
    const open = ease(phase * 1.48);
    parts.forEach((part, i) => {
      part.position.set((i - 1) * (1.45 * open + .17), -.18 + i * .13, -i * .35);
      part.rotation.y = Math.PI + .22 * Math.sin(time * .8) + .48 * i * open;
    });
    field.rotation.z = time * .18;
    return parts.map((part) => [part.position.x, part.position.y + .45, part.position.z]);
  };
}

function telemetry_card(stage) {
  const grid = new T.GridHelper(18, 36, cyan, 0x1a4a64);
  grid.position.y = -.9;
  stage.add(grid);
  const signal = group(stage);
  for (let i = 0; i < 25; i++) {
    mesh(signal, new T.BoxGeometry(.085, 1, .11), metal(i % 4 === 0 ? gold : cyan, 0x0b465d, .65),
      (i - 12) * .17, -.48);
  }
  return (time) => {
    signal.children.forEach((bar, i) => {
      bar.scale.y = .12 + .94 * Math.pow(.5 + .5 * Math.sin(i * .42 - time * 3), 2);
    });
    signal.rotation.y = .18 * Math.sin(time);
    return [];
  };
}

export const templates = {space_flyby, orbital_mechanism, micro_physics, cutaway_diagram, telemetry_card};

export function narratedScene(stage, template, spec) {
  const body = group(stage);
  const sphere = (radius, tint, x = 0, y = 0, z = 0) => mesh(body, new T.SphereGeometry(radius, 88, 58), tint, x, y, z);
  const blue = metal(0x8ac8ed, 0x103948, .27);
  const organic = metal(0x9ce1ce, 0x123b29, .20, 'organic');
  const stone = metal(0xf0b580, 0x472c1e, .18, 'rock');
  const solar = new T.ShaderMaterial({
    uniforms: {clock: {value: 0}, heatTint: {value: new T.Color(0xffffff)}, heatMix: {value: 0}},
    vertexShader: `
      #include <clipping_planes_pars_vertex>
      varying vec3 n;
      void main(){
        n=normalize(normalMatrix*normal);
        vec4 mvPosition=modelViewMatrix*vec4(position,1.);
        gl_Position=projectionMatrix*mvPosition;
        #include <clipping_planes_vertex>
      }`,
    fragmentShader: `
      varying vec3 n;
      uniform float clock;
      uniform vec3 heatTint;
      uniform float heatMix;
      #include <clipping_planes_pars_fragment>
      void main(){
        #include <clipping_planes_fragment>
        float warp=sin(n.y*8.+n.z*14.)*3.+cos(n.x*10.+n.z*8.)*2.;
        float p=sin(n.x*74.+warp+clock*.45)*cos(n.y*79.+n.z*20.+warp);
        float q=sin(n.y*152.+cos(n.x*107.+n.z*77.)*2.4);
        float granules=.49+.22*p+.10*q+.17*sin(n.x*13.+warp)*sin(n.y*17.);
        float rim=pow(1.-abs(n.z),2.7);
        vec3 surface=mix(vec3(1.19,.235,.018),heatTint*1.34,heatMix);
        gl_FragColor=vec4(surface*(.56+granules)+mix(vec3(.58,.13,.018),heatTint*.65,heatMix)*rim,1.);
      }`,
  });
  switch (spec.subject) {
    case 'sun': sphere(1.65, solar); break;
    case 'planet':
    case 'earth': {
      const base = spec.subject === 'earth' ? metal(0xe1f3ff, 0x16496a, .19, 'ocean') : stone;
      sphere(1.4, base);
      break;
    }
    case 'spacecraft': {
      mesh(body, new T.BoxGeometry(1.48, .86, 1.02), metal(gold));
      mesh(body, new T.CylinderGeometry(.08, .62, .52, 36), metal(0xb0cee2), 0, .65);
      for (const side of [-1, 1]) {
        mesh(body, new T.BoxGeometry(1.8, .08, .8), blue, side * 1.55);
        for (let i = 0; i < 5; i++) mesh(body, new T.BoxGeometry(.013, .09, .8), metal(0x68dffa), side * (1 + .3 * i));
      }
      break;
    }
    case 'atom':
      for (let i = 0; i < 6; i++) sphere(.25, i % 2 ? blue : stone, .31 * Math.cos(i), .32 * Math.sin(i), i % 2 ? .13 : -.14);
      for (let i = 0; i < 3; i++) ring(body, 1.49, cyan, .017).rotation.set(i * .97, .56 + i * .6, .5);
      break;
    case 'cell':
      sphere(1.43, new T.MeshPhongMaterial({color: 0x75dfb3, opacity: .33, transparent: true, depthWrite: false}));
      sphere(.62, organic, .23, .12, .2);
      for (let i = 0; i < 13; i++) sphere(.12, stone, Math.sin(i * 5) * .99, Math.cos(i * 2) * .89, Math.sin(i) * .55);
      break;
    case 'wave':
    case 'terrain': {
      const wave = spec.subject === 'wave';
      const grid = new T.PlaneGeometry(4.6, 3.1, 74, 50);
      const positions = grid.attributes.position;
      for (let i = 0; i < positions.count; i++) {
        const [x, y] = [positions.getX(i), positions.getY(i)];
        positions.setZ(i, wave ? .53 * Math.sin(x * 2.7 + .4 * y) : .32 * (Math.sin(x * 3) + Math.cos(y * 3)));
      }
      grid.computeVertexNormals();
      const plane = mesh(body, grid, wave ? blue : stone);
      plane.rotation.x = -Math.PI / 2;
      const wire = new T.LineSegments(new T.WireframeGeometry(grid), new T.LineBasicMaterial({
        color: wave ? cyan : gold, transparent: true, opacity: .09,
      }));
      plane.add(wire);
      break;
    }
  }
  if (!body.children.some((item) => item.material === solar)) solar.dispose();
  const limb = new T.Vector3(-.70, .69, .19).normalize();
  const radius = spec.subject === 'sun' ? 1.65 : 1.4;
  const surface = limb.clone().multiplyScalar(radius);
  if (['spacecraft', 'terrain', 'wave'].includes(spec.subject)) surface.set(-.75, .52, .25);
  const anchors = {center: new T.Vector3(), surface, rim: new T.Vector3(radius, .08, .11),
    target: surface.clone().multiplyScalar(1.8)};
  const update = timedEffect(stage, body, anchors, spec);
  return (time, phase) => {
    solar.uniforms.clock.value = time;
    if (template === 'space_flyby' && spec.effect !== 'split_apart' && spec.subject === 'spacecraft') {
      body.rotation.set(.13, .35 * (phase - .5), -.12);
    }
    return update(time);
  };
}
