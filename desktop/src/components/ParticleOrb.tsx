import { memo } from "react";
export const ParticleOrb = memo(function ParticleOrb() {
  return <div className="orb-stage" aria-hidden="true"><div className="orb">{Array.from({length: 300}, (_, i) => <i key={i} className="particle" />)}</div></div>;
});
