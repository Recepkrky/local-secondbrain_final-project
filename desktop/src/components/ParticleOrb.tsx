import { memo } from "react";

const PARTICLE_INDICES = Array.from({ length: 300 }, (_, index) => index);

export const ParticleOrb = memo(function ParticleOrb() {
  return (
    <div className="orb-stage" aria-hidden="true">
      <div className="orb">
        {PARTICLE_INDICES.map((index) => (
          <i key={index} className="particle" />
        ))}
      </div>
    </div>
  );
});
