import a from '$HOME/.cache/qb/dl/cmem/plug/skills/2026/scripts/announcement.cjs';
import p from '$HOME/.cache/qb/dl/cmem/plug/skills/2026/scripts/profile.cjs';
console.log(p.dataDir()); for (const k of Object.keys(a)) if (a[k]?.stop) console.log(k, a[k].stop(p.dataDir()));
