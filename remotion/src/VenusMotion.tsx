import {AbsoluteFill, Easing, interpolate, useCurrentFrame, useVideoConfig} from 'remotion';

export type VenusProps = {
  orbitDays: number;
  spinDays: number;
  orbitCue: number;
  spinCue: number;
  durationInFrames: number;
};

export function VenusMotion({orbitDays, spinDays, orbitCue, spinCue}: VenusProps) {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const time = frame / fps;
  const clamp = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'} as const;
  const ramp = (start: number, span: number) =>
    interpolate(time, [start, start + span], [0, 1], {...clamp, easing: Easing.inOut(Easing.cubic)});
  const orbit = ramp(orbitCue, Math.max(.45, spinCue - orbitCue - .12));
  const spin = ramp(spinCue, Math.max(.45, (durationInFrames - 1) / fps - spinCue - .18));
  const orbitAngle = -Math.PI / 2 + Math.PI * 2 * orbit;
  const markerAngle = -.7 - Math.PI * 2 * spin;
  const opacity = Math.max(0, Math.min(1, frame / 8, (durationInFrames - 1 - frame) / 6));
  return <AbsoluteFill>
    <svg width="1080" height="1920" viewBox="0 0 1080 1920" opacity={opacity}
      style={{fontFamily: 'Arial, sans-serif'}}>
      <defs>
        <linearGradient id="observatory" x2="0" y2="1">
          <stop stopColor="#152237" /><stop offset="1" stopColor="#090f1c" />
        </linearGradient>
        <radialGradient id="venus" cx=".32" cy=".29" r=".76">
          <stop stopColor="#ffebad" /><stop offset=".53" stopColor="#e99f59" />
          <stop offset="1" stopColor="#673854" />
        </radialGradient>
        <clipPath id="planet-disc"><circle cx="741" cy="700" r="128" /></clipPath>
      </defs>
      <rect x="70" y="322" width="885" height="680" rx="38" fill="url(#observatory)" stroke="#486176" strokeWidth="2" />
      <text x="123" y="393" fill="#e8f6ff" fontSize="36" fontWeight="700" letterSpacing="2">TWO CLOCKS ON VENUS</text>
      <text x="123" y="434" fill="#afc4d7" fontSize="23">Schematic · Earth days · NASA Science</text>
      <path d="M 123 480 H 902 M 519 514 V 928" stroke="#3c5269" strokeWidth="2" />
      <text x="309" y="547" textAnchor="middle" fill="#83efec" fontSize="29" fontWeight="700">AROUND THE SUN</text>
      <text x="741" y="547" textAnchor="middle" fill="#ffd07b" fontSize="29" fontWeight="700">ON ITS AXIS</text>
      <ellipse cx="309" cy="700" rx="149" ry="93" fill="none" stroke="#4d6579" strokeWidth="3" />
      <path d="M 309 607 A 149 93 0 1 1 308.99 607" pathLength="1" fill="none"
        stroke="#83efec" strokeWidth="6" strokeDasharray={`${orbit} 1`} />
      <circle cx="309" cy="700" r="48" fill="#ffbb75" opacity=".13" />
      <circle cx="309" cy="700" r="34" fill="#ffcb80" />
      <circle cx={309 + 149 * Math.cos(orbitAngle)} cy={700 + 93 * Math.sin(orbitAngle)} r="18" fill="#83efec" />
      <circle cx="741" cy="700" r="128" fill="url(#venus)" />
      <g clipPath="url(#planet-disc)">
        <ellipse cx="741" cy="700" rx="123" ry="40" fill="none" stroke="#442e4f" opacity=".38" strokeWidth="3" />
        <ellipse cx="741" cy="700" rx={Math.max(4, 105 * Math.abs(Math.cos(markerAngle)))} ry="126"
          fill="none" stroke="#fff2ba" opacity=".42" strokeWidth="3" />
        <circle cx={741 + 112 * Math.sin(markerAngle)} cy={691 + 13 * Math.cos(markerAngle)}
          r="10" fill={Math.cos(markerAngle) >= 0 ? '#fff3cc' : '#b37661'} />
      </g>
      <path d="M 710 557 L 772 843" stroke="#ffde9c" strokeWidth="3" strokeDasharray="7 8" opacity=".55" />
      {[[309, orbitDays, orbitCue, '#83efec'], [741, spinDays, spinCue, '#ffd07b']].map(
        ([x, days, cue, color]) => <text key={String(x)} x={x} y={909 - 16 * (1 - ramp(Number(cue), .28))}
          opacity={ramp(Number(cue), .28)} textAnchor="middle" fill={String(color)} fontWeight="700" fontSize="57">
          {days} <tspan fontSize="29">days</tspan>
        </text>)}
    </svg>
  </AbsoluteFill>;
}
