import * as T from 'three';

export const colors = {amber: 0xff6b1a, gold: 0xffb347, cyan: 0x38bdf8};

export function particles(count, color, size, coordinates) {
  const geometry = new T.BufferGeometry();
  const positions = new Float32Array(count * 3);
  const phase = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    positions.set(coordinates(i), i * 3);
    phase[i] = (i * .61803398875) % 1;
  }
  geometry.setAttribute('position', new T.BufferAttribute(positions, 3));
  geometry.setAttribute('phase', new T.BufferAttribute(phase, 1));
  return new T.Points(geometry, new T.ShaderMaterial({
    transparent: true, depthWrite: false, blending: T.AdditiveBlending,
    uniforms: {hue: {value: new T.Color(color)}, pointSize: {value: size}, clock: {value: 0},
      speed: {value: 0}, deflect: {value: 0}},
    vertexShader: `
      attribute float phase;
      uniform float clock, pointSize, speed, deflect;
      varying float pulse;
      void main() {
        vec3 p = position;
        float u = fract(phase + clock * speed);
        p.x += (u - 0.5) * 10.0 * step(.001, speed);
        p.y += deflect * smoothstep(.40, .75, u) * sign(position.y + .025) * 2.2;
        pulse = .35 + .65 * pow(.5 + .5 * sin(phase * 48. + clock * 2.), 2.);
        vec4 mv = modelViewMatrix * vec4(p, 1.0);
        gl_PointSize = clamp(pointSize * 14. / -mv.z, 1., 24.);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      uniform vec3 hue;
      varying float pulse;
      void main() {
        float r = length(gl_PointCoord - .5);
        if (r > .5) discard;
        gl_FragColor = vec4(hue * 1.7, exp(-r*r*24.) * (1.-smoothstep(.36,.5,r)) * pulse);
      }`,
  }));
}

export function plasma() {
  return new T.ShaderMaterial({
    transparent: true, depthWrite: false, side: T.DoubleSide, blending: T.AdditiveBlending,
    uniforms: {clock: {value: 0}},
    vertexShader: `
      varying vec2 pos;
      uniform float clock;
      void main() {
        pos = uv;
        vec3 p = position;
        p.z += .27 * sin(p.x*1.45 + clock*1.6 + cos(p.y*1.7));
        gl_Position = projectionMatrix * modelViewMatrix * vec4(p, 1.);
      }`,
    fragmentShader: `
      varying vec2 pos;
      uniform float clock;
      void main() {
        float width = 1. - smoothstep(.15,.54,abs(pos.x-.5));
        float wave = pos.y - .5 + .14 * sin(pos.x*8. - clock*2.)
                     + .028 * sin(pos.x*54. + clock*4.);
        float core = exp(-abs(wave)*37.);
        float halo = exp(-abs(wave)*9.);
        gl_FragColor = vec4(vec3(1.9,.37,.075)*halo + vec3(1.25,.55,.19)*core,
                            width * min(.94, .40*halo + .64*core));
      }`,
  });
}

export function timedEffect(stage, body, local, spec) {
  const {effect, cueTime, duration} = spec;
  const warm = new T.Color(colors.amber);
  const cold = new T.Color(colors.cyan);
  const anchor = (name) => body.localToWorld(local[name].clone());
  const up = new T.Vector3(0, 1, 0);
  const mix = T.MathUtils.smoothstep;
  function glow(tint, intensity = 1.4) {
    return new T.MeshBasicMaterial({color: new T.Color(tint).multiplyScalar(intensity), transparent: true,
      depthWrite: false, blending: T.AdditiveBlending, opacity: 0});
  }
  function ring() {
    const item = new T.Mesh(new T.TorusGeometry(1, .023, 10, 96), glow(colors.cyan));
    stage.add(item);
    return item;
  }
  const rings = ['radial_pulse', 'collision_shock', 'orbit_highlight'].includes(effect)
    ? Array.from({length: effect === 'radial_pulse' ? 3 : 1}, ring) : [];
  const hasParticles = ['eruption_arc', 'stream_flow', 'collision_shock'].includes(effect);
  const dots = hasParticles ? particles(128, effect === 'stream_flow' ? colors.cyan : colors.gold, 11,
    () => [0, 0, 0]) : null;
  if (dots) {
    dots.frustumCulled = false;
    dots.visible = false;
    stage.add(dots);
  }
  const arc = effect === 'eruption_arc' ? new T.Mesh(new T.PlaneGeometry(1, 1), glow(colors.gold, 2.6)) : null;
  const brokenArc = arc ? new T.Mesh(new T.PlaneGeometry(1, 1), arc.material) : null;
  if (arc) stage.add(arc, brokenArc);
  const orbiter = effect === 'orbit_highlight'
    ? new T.Mesh(new T.SphereGeometry(.17, 24, 16), new T.MeshBasicMaterial({color: colors.cyan})) : null;
  if (orbiter) stage.add(orbiter);
  const heat = new T.PointLight(colors.cyan, 0, 7);
  if (effect === 'heat_cool_shift') stage.add(heat);
  const materials = new Set();
  const temperatureUniforms = new Set();
  body.traverse((object) => {
    if (object.material?.emissive) materials.add(object.material);
    if (object.material?.uniforms?.heatTint) temperatureUniforms.add(object.material.uniforms);
  });
  const baseEmissions = new Map(Array.from(materials, (mat) => [mat, mat.emissive.clone()]));
  const roundSection = ["planet", "earth", "sun", "cell"].includes(spec.subject);
  const sectionRadius = local.rim.x;
  let halves;
  if (effect === 'split_apart') {
    halves = [-1, 1].map((side) => {
      const half = body.clone(true);
      const plane = new T.Plane(new T.Vector3(side, 0, 0), 0);
      half.traverse((object) => {
        if (!object.material) return;
        object.material = object.material.clone();
        object.material.clippingPlanes = [plane];
        if (object.material.isShaderMaterial) object.material.clipping = true;
      });
      const section = new T.Group();
      if (roundSection) {
        const layerColors = spec.subject === 'cell' ? [0xdff8aa, 0x6cbd9b, 0xb3f5cf]
          : spec.subject === 'sun' ? [0xffe3ac, 0xffa25f, 0xef6c35] : [0xffb963, 0xba6a56, 0xf2b795];
        const fractions = [0, .36, .83, 1];
        fractions.slice(1).forEach((size, i) => {
          const face = new T.Mesh(new T.RingGeometry(fractions[i] * sectionRadius, size * sectionRadius, 128),
            new T.MeshStandardMaterial({color: layerColors[i], roughness: .63, side: T.DoubleSide,
              emissive: layerColors[i], emissiveIntensity: .21, dithering: true}));
          section.add(face);
        });
        section.rotation.y = Math.PI / 2;
        section.position.x = side * .005;
        half.add(section);
      }
      stage.add(half);
      return {half, plane, side};
    });
  }
  return (time) => {
    const since = time - cueTime;
    const active = since >= -1e-7;
    const t = Math.max(0, since);
    const speed = spec.props.speed;
    const at = anchor('center');
    const surface = anchor('surface');
    const target = anchor('target');
    const direction = target.clone().sub(at).normalize();
    const tangent = direction.clone().cross(new T.Vector3(0, 0, 1)).normalize();
    const outer = effect === 'eruption_arc' ? mix(t, 0, .63) : 0;
    let arcFeature;
    let streamFeature;
    if (arc) {
      const foot = (offset) => {
        const point = surface.clone().addScaledVector(tangent, offset);
        if (spec.subject === 'sun' || spec.subject === 'planet' || spec.subject === 'earth') {
          point.z += .32;
          point.sub(at).setLength(surface.distanceTo(at) - .045).add(at);
        }
        return point;
      };
      const from = foot(-.56);
      const to = foot(.68);
      const apex = surface.clone().addScaledVector(direction, .40 + outer * 1.43);
      const curve = new T.QuadraticBezierCurve3(from, apex, to);
      arcFeature = curve.getPoint(.49);
      arc.visible = active && t < 1.15;
      brokenArc.visible = arc.visible && t >= .74;
      if (arc.visible) {
        const tube = (item, path) => {
          item.geometry.dispose();
          item.geometry = new T.TubeGeometry(path, 40, .021 + .026 * outer, 8, false);
        };
        if (brokenArc.visible) {
          const gap = .09 + .29 * mix(t, .74, 1.15);
          const section = (start, end) => new T.CatmullRomCurve3(
            Array.from({length: 13}, (_, i) => curve.getPoint(start + (end - start) * i / 12)));
          tube(arc, section(0, .5 - gap));
          tube(brokenArc, section(.5 + gap, 1));
          arcFeature = surface.clone().addScaledVector(direction, 1 + (t - .74) * 2);
        } else {
          tube(arc, curve);
        }
        arc.material.opacity = mix(t, 0, .12) * (1 - mix(t, .65, 1.15));
      }
    }
    if (dots) {
      dots.visible = active || effect === 'collision_shock';
      const points = dots.geometry.attributes.position;
      const flow = new T.CubicBezierCurve3(surface, surface.clone().addScaledVector(up, 1.4),
        target.clone().addScaledVector(tangent, 1.25), target);
      if (effect === 'stream_flow') streamFeature = flow.getPoint(.68);
      for (let i = 0; i < points.count; i++) {
        const u = ((i * .61803398875) % 1);
        let point;
        if (effect === 'stream_flow') {
          point = flow.getPoint((u + t * speed * .73) % 1);
          point.z += .10 * Math.sin(i * 2.29);
        } else if (effect === 'collision_shock') {
          const side = i % 2 ? 1 : -1;
          point = surface.clone().addScaledVector(tangent, side * (active ? t * (1 + u * 2.7) : -since * (1 + u * 3)));
          point.z += active ? Math.sin(i * 7.41) * t * 1.45 : .07 * Math.sin(i);
          point.addScaledVector(direction, active ? t * (1 + u) : .03 * Math.cos(i));
        } else {
          const travel = Math.max(0, t - .42) * (.8 + 2.3 * u) * speed;
          point = surface.clone().addScaledVector(direction, .05 + travel)
            .addScaledVector(tangent, (u - .5) * (.63 + travel * .88));
          point.z += Math.sin(i * 3.2) * (.035 + travel * .29);
        }
        points.setXYZ(i, point.x, point.y, point.z);
      }
      points.needsUpdate = true;
      dots.material.uniforms.clock.value = time;
      if (effect === 'eruption_arc') dots.visible = t > .42;
    }
    rings.forEach((item, index) => {
      const age = t - index * .17;
      const orbit = effect === 'orbit_highlight';
      item.visible = active && age >= 0;
      item.position.copy(effect === 'collision_shock' ? surface : at);
      item.rotation.set(orbit ? 1.14 : -.21, orbit ? -.23 : .27, 0);
      item.scale.setScalar(orbit ? 2.18 : .22 + Math.max(0, age) * 3);
      item.material.opacity = orbit ? .86 * mix(t, 0, .34) : Math.max(0, 1 - age / 1.05);
    });
    let sectionPoints;
    if (halves) {
      body.visible = !active;
      halves.forEach(({half, plane, side}) => {
        half.visible = active;
        const progress = mix(t, 0, .94);
        half.position.x = side * 1.04 * progress;
        half.rotation.y = side * .55 * progress;
        const normal = new T.Vector3(side, 0, 0).applyQuaternion(half.quaternion);
        plane.setFromNormalAndCoplanarPoint(normal, half.position);
      });
      if (roundSection) {
        const face = halves[1].half;
        const points = {core: [.14, .02], mantle: [-.35, .46], crust: [-.66, .66]};
        sectionPoints = spec.props.labels.map((text, i) => {
          const key = /core|nucleus|interior/i.test(text) ? 'core'
            : /crust|surface|atmosphere|shell|membrane/i.test(text) ? 'crust'
            : /mantle|layer/i.test(text) ? 'mantle' : ['core', 'mantle', 'crust'][i];
          const [y, z] = points[key];
          return face.localToWorld(new T.Vector3(0, sectionRadius * y, sectionRadius * z)).toArray();
        });
      }
    }
    if (effect === 'heat_cool_shift') {
      const amount = active ? mix(t, 0, 1.05) : 0;
      const color = cold.clone().lerp(warm, amount);
      heat.color.copy(color);
      heat.position.copy(surface).addScaledVector(direction, .35);
      heat.intensity = 9 + amount * 12;
      for (const mat of materials) mat.emissive.copy(baseEmissions.get(mat)).lerp(color, .55);
      for (const uniforms of temperatureUniforms) {
        uniforms.heatTint.value.copy(color);
        uniforms.heatMix.value = .85;
      }
    }
    const orbitPosition = new T.Vector3(2.18 * Math.cos(t * 1.78), 2.18 * Math.sin(t * 1.78), 0);
    if (orbiter) {
      rings[0].updateWorldMatrix(true, false);
      orbitPosition.set(Math.cos(t * 1.78), Math.sin(t * 1.78), 0);
      rings[0].localToWorld(orbitPosition);
      orbiter.position.copy(orbitPosition);
      orbiter.visible = active;
    }
    let pulseFeature;
    if (effect === 'radial_pulse') {
      const current = rings.find((item) => item.visible && item.material.opacity > .15);
      if (current) pulseFeature = current.localToWorld(new T.Vector3(-.85, .53, 0));
    }
    const feature = arcFeature ?? streamFeature ?? pulseFeature
      ?? (effect === 'orbit_highlight' ? orbitPosition : surface);
    const punch = active && (spec.camera_punch || effect === 'camera_punch' || effect === 'counter_pop')
      ? Math.sin(Math.PI * mix(t, 0, Math.min(.65, duration - cueTime))) * .88 : 0;
    const shake = active && effect === 'collision_shock' ? Math.sin(t * 54) * Math.exp(-t * 10) * .115 : 0;
    return {points: sectionPoints ?? [feature.toArray(), at.toArray(), anchor('rim').toArray()],
      layout: sectionPoints ? 'section' : 'alternating', punch, shake};
  };
}
