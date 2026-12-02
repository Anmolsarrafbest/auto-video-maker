import type {CSSProperties} from 'react';
import {AbsoluteFill, Composition, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {VenusMotion} from './VenusMotion';

const cyan = '#83efec';
const amber = '#ffd07b';
const canvas: CSSProperties = {
  color: '#f4fbff',
  fontFamily: 'Arial, sans-serif',
};
const panel: CSSProperties = {
  position: 'absolute',
  left: 74,
  width: 820,
  boxSizing: 'border-box',
  padding: '34px 42px',
  background: 'linear-gradient(135deg, rgba(27, 49, 68, .92), rgba(9, 19, 35, .86))',
  border: '2px solid rgba(160, 243, 241, .42)',
  borderRadius: 28,
  boxShadow: '0 15px 32px rgba(0, 0, 0, .38), inset 0 1px 0 rgba(255, 255, 255, .16)',
};
const smallLabel: CSSProperties = {
  fontSize: 26,
  fontWeight: 700,
  letterSpacing: 3,
  textTransform: 'uppercase',
  color: '#bbd9e8',
  overflowWrap: 'anywhere',
};

type Duration = {durationInFrames: number};
type StatProps = Duration & {value: string; label: string; unit?: string};
type ChartProps = Duration & {
  leftLabel: string; leftValue: number; rightLabel: string; rightValue: number; unit?: string;
};
type HookProps = Duration & {title: string};

function useEntrance() {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const position = spring({frame, fps, config: {mass: .75, damping: 16, stiffness: 120}});
  const opacity = Math.min(1, frame / 6, (durationInFrames - 1 - frame) / 7);
  return {frame, fps, position, opacity: Math.max(0, opacity)};
}

function StatCard({value, label, unit}: StatProps) {
  const {frame, position, opacity} = useEntrance();
  const parts = value.match(/^([+-]?)(\d+(?:\.\d+)?)(.*)$/);
  const fraction = parts?.[2].split('.')[1]?.length ?? 0;
  const amount = parts ? (Number(parts[2]) * Math.min(1, Math.max(0, spring({
    frame, fps: 30, durationInFrames: 23, config: {damping: 200},
  })))).toFixed(fraction) : value;
  return <AbsoluteFill style={canvas}>
    <div style={{...panel, top: 300, opacity, transform: `translateX(${(1 - position) * -95}px)`}}>
      <div style={smallLabel}>{label}</div>
      <div style={{marginTop: 8, fontSize: value.length > 10 ? 57 : 83, fontWeight: 850,
        fontVariantNumeric: 'tabular-nums', overflowWrap: 'anywhere'}}>
        {parts?.[1]}{amount}{' '}
        <span style={{color: cyan, textShadow: '0 0 19px #45dbd38c',
          fontSize: 46}}>{unit ?? parts?.[3]?.trim()}</span>
      </div>
    </div>
  </AbsoluteFill>;
}

function ComparisonChart({leftLabel, leftValue, rightLabel, rightValue, unit}: ChartProps) {
  const {frame, fps, position, opacity} = useEntrance();
  const scale = Math.max(leftValue, rightValue, 1e-9);
  const rows = [{label: leftLabel, value: leftValue, color: cyan}, {label: rightLabel, value: rightValue, color: amber}];
  return <AbsoluteFill style={canvas}>
    <div style={{...panel, top: 425, opacity, transform: `translateY(${(1 - position) * 27}px)`}}>
      {rows.map(({label, value, color}, i) => {
        const race = spring({frame: frame - 4 - i * 4, fps, config: {damping: 17, stiffness: 105}});
        return <div key={i} style={{marginBottom: i === 0 ? 24 : 0}}>
          <div style={{display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 20}}>
            <span style={smallLabel}>{label}</span>
            <strong style={{color, fontSize: 36, whiteSpace: 'nowrap'}}>{value} {unit}</strong>
          </div>
          <div style={{height: 15, marginTop: 10, borderRadius: 10, background: '#ffffff21', overflow: 'hidden'}}>
            <div style={{height: '100%', width: `${Math.min(100, 100 * race * value / scale)}%`,
              borderRadius: 10, background: color}} />
          </div>
        </div>;
      })}
    </div>
  </AbsoluteFill>;
}

function HookTitle({title}: HookProps) {
  const {frame, position, opacity} = useEntrance();
  const reveal = interpolate(frame, [0, 16], [100, 0], {extrapolateRight: 'clamp'});
  return <AbsoluteFill style={canvas}>
    <div style={{...panel, top: 363, opacity, overflow: 'hidden', padding: '24px 40px 28px',
      transform: `translateY(${(1 - position) * 40}px) scale(${.96 + .04 * position})`}}>
      <div style={{position: 'absolute', left: 0, top: 0, bottom: 0, width: 6, background: amber}} />
      <div style={{clipPath: `inset(0 ${reveal}% 0 0)`, fontSize: title.length > 36 ? 54 : 66,
        lineHeight: 1.04, fontWeight: 850, letterSpacing: -1.8, overflowWrap: 'anywhere'}}>{title}</div>
    </div>
  </AbsoluteFill>;
}

const dimensions = {width: 1080, height: 1920, fps: 30};

export function Root() {
  return <>
    <Composition id="VenusMotion" component={VenusMotion} {...dimensions} durationInFrames={150}
      defaultProps={{orbitDays: 225, spinDays: 243, orbitCue: .35, spinCue: 3.4, durationInFrames: 150}}
      calculateMetadata={({props}) => ({durationInFrames: props.durationInFrames})} />
    <Composition id="StatCard" component={StatCard} {...dimensions} durationInFrames={105}
      defaultProps={{value: '9.2', unit: 'GHz', label: 'Peak core clock', durationInFrames: 105}}
      calculateMetadata={({props}) => ({durationInFrames: props.durationInFrames})} />
    <Composition id="ComparisonChart" component={ComparisonChart} {...dimensions} durationInFrames={105}
      defaultProps={{leftLabel: 'Reference', leftValue: 10, rightLabel: 'New result', rightValue: 16, unit: 'cm',
        durationInFrames: 105}}
      calculateMetadata={({props}) => ({durationInFrames: props.durationInFrames})} />
    <Composition id="HookTitle" component={HookTitle} {...dimensions} durationInFrames={75}
      defaultProps={{title: 'The machine that changed flying', durationInFrames: 75}}
      calculateMetadata={({props}) => ({durationInFrames: props.durationInFrames})} />
  </>;
}
