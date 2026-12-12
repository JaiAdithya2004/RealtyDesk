/** An isometric apartment block that assembles floor by floor. Pure SVG. */

const COS = Math.cos(Math.PI / 6);
const SIN = 0.5;
const FLOOR = 19;

type P = [number, number, number];
const pt = ([x, y, z]: P) => `${((x - y) * COS).toFixed(1)},${((x + y) * SIN - z).toFixed(1)}`;
const poly = (...points: P[]) => points.map(pt).join(" ");

type Wing = { x: number; y: number; w: number; d: number; floors: number; delay: number };

function Floor({ x, y, w, d, z, ground }: { x: number; y: number; w: number; d: number; z: number; ground: boolean }) {
  const top = z + FLOOR;
  const windows = [];
  // windows on the two faces we can see: front (along x) and side (along y)
  for (let i = 8; i + 9 <= w; i += 17) {
    windows.push(
      <polygon
        key={`f${i}`}
        points={poly([x + i, y + d, z + 4], [x + i + 9, y + d, z + 4], [x + i + 9, y + d, top - 4], [x + i, y + d, top - 4])}
        fill={ground ? "#16233c" : "#24406b"}
      />,
    );
  }
  for (let i = 8; i + 9 <= d; i += 17) {
    windows.push(
      <polygon
        key={`s${i}`}
        points={poly([x + w, y + i, z + 4], [x + w, y + i + 9, z + 4], [x + w, y + i + 9, top - 4], [x + w, y + i, top - 4])}
        fill={ground ? "#101a2e" : "#1b3052"}
      />,
    );
  }
  return (
    <>
      <polygon points={poly([x, y + d, z], [x + w, y + d, z], [x + w, y + d, top], [x, y + d, top])} fill="#8ba3c9" />
      <polygon points={poly([x + w, y, z], [x + w, y + d, z], [x + w, y + d, top], [x + w, y, top])} fill="#5f7aa6" />
      <polygon points={poly([x, y, top], [x + w, y, top], [x + w, y + d, top], [x, y + d, top])} fill="#d3ddec" />
      {windows}
    </>
  );
}

function Block({ x, y, w, d, floors, delay }: Wing) {
  const roof = floors * FLOOR;
  return (
    <>
      {Array.from({ length: floors }, (_, n) => (
        <g key={n} className="drop-in" style={{ animationDelay: `${delay + n * 0.13}s` }}>
          <Floor x={x} y={y} w={w} d={d} z={n * FLOOR} ground={n === 0} />
        </g>
      ))}
      <g className="drop-in" style={{ animationDelay: `${delay + floors * 0.13 + 0.1}s` }}>
        <RoofUnit x={x + w * 0.2} y={y + d * 0.25} z={roof} />
        <RoofUnit x={x + w * 0.6} y={y + d * 0.45} z={roof} />
      </g>
    </>
  );
}

function RoofUnit({ x, y, z }: { x: number; y: number; z: number }) {
  const s = 16;
  const h = 7;
  return (
    <>
      <polygon points={poly([x, y + s, z], [x + s, y + s, z], [x + s, y + s, z + h], [x, y + s, z + h])} fill="#a9bbd8" />
      <polygon points={poly([x + s, y, z], [x + s, y + s, z], [x + s, y + s, z + h], [x + s, y, z + h])} fill="#7e95bd" />
      <polygon points={poly([x, y, z + h], [x + s, y, z + h], [x + s, y + s, z + h], [x, y + s, z + h])} fill="#e6ecf6" />
    </>
  );
}

function Tree({ x, y, delay }: { x: number; y: number; delay: number }) {
  const [sx, sy] = pt([x, y, 0]).split(",").map(Number);
  return (
    <g className="rise" style={{ animationDelay: `${delay}s` }}>
      <line x1={sx} y1={sy} x2={sx} y2={sy - 12} stroke="#4a5872" strokeWidth="2" />
      <circle cx={sx} cy={sy - 17} r="8" fill="#7f9cc4" />
      <circle cx={sx - 3} cy={sy - 20} r="4" fill="#a8c0df" />
    </g>
  );
}

export default function Building({ className = "" }: { className?: string }) {
  return (
    <svg viewBox="-250 -130 500 410" className={className} role="img" aria-label="An apartment building being assembled">
      {/* plot and roads */}
      <g className="rise">
        <polygon points={poly([-45, -45, 0], [215, -45, 0], [215, 215, 0], [-45, 215, 0])} fill="#e2e5e9" />
        <polygon points={poly([-25, -25, 0], [195, -25, 0], [195, 195, 0], [-25, 195, 0])} fill="#f1f2f3" />
        <polygon points={poly([-70, 195, 0], [240, 195, 0], [240, 215, 0], [-70, 215, 0])} fill="#c9ced6" />
        <polygon points={poly([195, -70, 0], [215, -70, 0], [215, 240, 0], [195, 240, 0])} fill="#c9ced6" />
        <line
          x1={pt([-65, 205, 0]).split(",")[0]}
          y1={pt([-65, 205, 0]).split(",")[1]}
          x2={pt([235, 205, 0]).split(",")[0]}
          y2={pt([235, 205, 0]).split(",")[1]}
          stroke="#fff"
          strokeWidth="1.5"
          strokeDasharray="7 7"
        />
      </g>
      {/* drawn back to front */}
      <Block x={0} y={0} w={170} d={52} floors={7} delay={0.25} />
      <Block x={0} y={52} w={52} d={118} floors={6} delay={0.7} />
      <Tree x={95} y={105} delay={1.8} />
      <Tree x={125} y={90} delay={1.9} />
      <Block x={105} y={118} w={65} d={52} floors={5} delay={1.15} />
      <Tree x={30} y={185} delay={2.1} />
      <Tree x={75} y={185} delay={2.2} />
      <Tree x={185} y={60} delay={2.3} />
      <Tree x={185} y={150} delay={2.4} />
    </svg>
  );
}

/** Faint architectural floor plan that draws itself behind the hero. */
export function FloorPlan({ className = "" }: { className?: string }) {
  const paths = [
    "M40 20 H360 V460 H40 Z",
    "M40 160 H190 V20 M190 160 H360",
    "M40 300 H140 V460 M140 360 H360",
    "M250 160 V360",
    "M190 70 a40 40 0 0 1 40 40 M250 220 a45 45 0 0 0 -45 45 M140 400 a40 40 0 0 1 40 -40",
    "M70 190 H120 V270 H70 Z M285 195 H335 V255 H285 Z",
    "M300 380 V440 M310 380 V440 M320 380 V440 M330 380 V440 M340 380 V440",
    "M420 80 H520 V420 H420 Z M420 190 H520 M420 300 H520",
  ];
  return (
    <svg viewBox="0 0 540 480" className={className} fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
      {paths.map((d, i) => (
        <path key={d} d={d} pathLength={1} className="draw" style={{ animationDelay: `${i * 0.18}s` }} />
      ))}
    </svg>
  );
}
