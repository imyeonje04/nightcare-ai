const separation = (a, b) => Math.hypot(a[0]-b[0], a[1]-b[1]);

export function prepareTrace(trace) {
  const points = trace.filter((point, i) => !i || separation(point, trace[i-1]) > .1);
  const segments = [];
  let total = 0;
  for (let i=1; i<points.length; i++) {
    const from=points[i-1], to=points[i];
    const dx=to[0]-from[0], dy=to[1]-from[1], length=Math.hypot(dx,dy);
    segments.push({from, to, dx, dy, length, start:total});
    total+=length;
  }
  const turns=[];
  for (let i=1; i<segments.length; i++) {
    const a=segments[i-1], b=segments[i];
    if (Math.min(a.length,b.length)<4) continue;
    const angle=Math.atan2(a.dx*b.dy-a.dy*b.dx,a.dx*b.dx+a.dy*b.dy)*180/Math.PI;
    if (Math.abs(angle)<40) continue;
    turns.push({at:b.start, point:b.from, text:Math.abs(angle)>150?"방향 전환":angle>0?"좌회전":"우회전"});
  }
  return {segments, turns, total, destination:points.at(-1)};
}

export function trackTrace(route, point, previous) {
  let closest={offset:Infinity, progress:0};
  for (const segment of route.segments) {
    const {from,dx,dy,length,start}=segment;
    const t=Math.min(1,Math.max(0,((point[0]-from[0])*dx+(point[1]-from[1])*dy)/length**2));
    const progress=start+t*length;
    if (previous!==null && (progress<previous-45 || progress>previous+115)) continue;
    const offset=separation(point,[from[0]+dx*t,from[1]+dy*t]);
    if (offset<closest.offset) closest={offset,progress};
  }
  return {
    ...closest,
    remaining:route.total-closest.progress,
    toDestination:separation(point,route.destination),
    next:route.turns.find(turn=>turn.at-closest.progress>7),
  };
}
