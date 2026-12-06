const palette = {pharmacy:"#35634e",night:"#173b31",store:"#9b583e",other:"#75592d"};
const baseMap = {ground:"#d5d8c9",district:"#e5e1d3",boundary:"#8e9e90",roadEdge:"#cfcebf",road:"#f6f0e5",text:"#344f43"};
const nightMap = {ground:"#203b32",district:"#29473b",boundary:"#769789",roadEdge:"#29473b",road:"#668575",text:"#e7f0e6"};

export class LocalMap {
  constructor(canvas, geography, {onPoint, onFacility, onGrid, onNavigate, overview=false, interactive=true}={}) {
    Object.assign(this,{canvas, geography, onPoint, onFacility, onGrid, onNavigate, overview});
    this.context=canvas.getContext("2d");
    this.facilities=[];
    this.research=[];
    this.reset();
    this.observer=new ResizeObserver(()=>this.draw());
    this.observer.observe(canvas);
    if (interactive) this.bind();
  }

  reset() {
    const [xmin,ymin,xmax,ymax]=this.geography.bounds;
    this.center=[(xmin+xmax)/2,(ymin+ymax)/2];
    this.scale=null;
    this.routeFrame=null;
    this.draw();
  }

  bind() {
    let drag;
    const at = event => {
      const rect=this.canvas.getBoundingClientRect();
      return [event.clientX-rect.left,event.clientY-rect.top];
    };
    this.canvas.addEventListener("pointerdown",event=>{
      drag={at:at(event),center:[...this.center]};
      this.canvas.setPointerCapture(event.pointerId);
    });
    this.canvas.addEventListener("pointermove",event=>{
      if (!drag) return;
      const [x,y]=at(event), [a,b]=drag.at;
      if (!drag.moved && Math.hypot(x-a,y-b)<5) return;
      if (!drag.moved) this.onNavigate?.();
      if (this.routeFrame) this.scale=this.factor;
      drag.moved=true;
      this.routeFrame=null;
      this.center=[drag.center[0]-(x-a)/this.factor,drag.center[1]+(y-b)/this.factor];
      this.draw();
    });
    this.canvas.addEventListener("pointerup",event=>{
      if (!drag) return;
      if (!drag.moved) this.pick(at(event));
      drag=null;
    });
    this.canvas.addEventListener("pointercancel",()=>{drag=null;});
    this.canvas.addEventListener("wheel",event=>{
      if (!event.ctrlKey&&!this.onNavigate) return;
      event.preventDefault();
      this.zoom(event.deltaY<0?1.22:1/1.22);
    },{passive:false});
    this.canvas.addEventListener("keydown",event=>{
      const directions={ArrowLeft:[-70,0],ArrowRight:[70,0],ArrowUp:[0,70],ArrowDown:[0,-70]};
      if (directions[event.key]) {
        event.preventDefault();
        this.onNavigate?.();
        if (this.routeFrame) this.scale=this.factor;
        this.routeFrame=null;
        this.center=this.center.map((value,i)=>value+directions[event.key][i]/this.factor);
        this.draw();
      } else if (["+", "=", "-"].includes(event.key)) {
        event.preventDefault();
        this.zoom(event.key==="-" ? .75 : 1.33);
      } else if (event.key==="Enter" && this.onPoint) {
        event.preventDefault();
        this.onPoint(...this.center);
      }
    });
  }

  pick([x,y]) {
    const hit=this.hits.filter(dot=>Math.hypot(x-dot.x,y-dot.y)<15).at(-1);
    if (hit) {
      if (hit.facilities.length===1) this.onFacility?.(hit.facilities[0]);
      else {
        const unique=new Set(hit.facilities.map(f=>`${f.x},${f.y}`));
        if (unique.size===1 || this.factor>=5) this.onFacility?.(hit.facilities[0]);
        else {this.center=this.world(x,y);this.zoom(1.65);}
      }
    } else if (this.onPoint) this.onPoint(...this.world(x,y));
    else if (this.layer && this.onGrid) {
      const cell=this.research.find(cell=>{
        this.shape(cell.geometry);
        const ratio=this.canvas.width/this.width;
        return this.context.isPointInPath(x*ratio,y*ratio,"evenodd");
      });
      if (cell) this.onGrid(cell);
    }
  }

  screen(x,y) {return [this.width/2+(x-this.center[0])*this.factor,this.height/2-(y-this.center[1])*this.factor];}
  world(x,y) {return [this.center[0]+(x-this.width/2)/this.factor,this.center[1]-(y-this.height/2)/this.factor];}
  zoom(multiplier) {
    this.onNavigate?.();
    this.routeFrame=null;
    this.scale=Math.min(5,Math.max(.025,this.factor*multiplier));
    this.followScale=this.scale;
    this.draw();
  }
  focus(facility) {this.routeFrame=null;this.center=[facility.x,facility.y];this.scale=Math.max(.55,this.factor||0);this.draw();}
  fitRoute(points, padding={top:32,right:32,bottom:40,left:32}) {
    const valid=points.filter(point=>point?.length===2&&point.every(Number.isFinite));
    if (!valid.length) return;
    const xs=valid.map(p=>p[0]), ys=valid.map(p=>p[1]);
    this.routeFrame={bounds:[Math.min(...xs),Math.min(...ys),Math.max(...xs),Math.max(...ys)],padding};
    this.draw();
  }
  followPosition(point,heading) {
    this.routeFrame=null;
    this.heading=heading;
    this.scale=this.followScale??Math.max(.85,Math.min(2.5,this.canvas.clientWidth/280));
    const angle=Number.isFinite(heading)?heading*Math.PI/180:0;
    this.center=[point.x+28*Math.sin(angle),point.y+28*Math.cos(angle)];
    this.draw();
  }

  path(line) {
    for (let i=0;i<line.length;i++) {
      const [x,y]=this.screen(...line[i]);
      if (i===0) this.context.moveTo(x,y);
      else this.context.lineTo(x,y);
    }
  }

  shape(geometry) {
    const ctx=this.context;
    ctx.beginPath();
    const polygons=geometry.type==="Polygon"?[geometry.coordinates]:geometry.coordinates;
    for (const polygon of polygons) for (const ring of polygon) {this.path(ring);ctx.closePath();}
  }

  draw() {
    const {canvas,context:ctx,geography}=this;
    const width=canvas.clientWidth,height=canvas.clientHeight;
    if (!width || !height) return;
    const ratio=window.devicePixelRatio||1;
    canvas.width=Math.round(width*ratio);
    canvas.height=Math.round(height*ratio);
    [this.width,this.height]=[width,height];
    ctx.setTransform(ratio,0,0,ratio,0,0);
    const [xmin,ymin,xmax,ymax]=geography.bounds;
    if (this.routeFrame) {
      const {bounds:[left,bottom,right,top],padding:p}=this.routeFrame;
      this.scale=Math.min(3,Math.max(1,width-p.left-p.right)/Math.max(1,right-left),
        Math.max(1,height-p.top-p.bottom)/Math.max(1,top-bottom));
      this.center=[(left+right)/2+(p.right-p.left)/(2*this.scale),(bottom+top)/2+(p.top-p.bottom)/(2*this.scale)];
    }
    this.factor=this.scale||Math.min(width/(xmax-xmin+500),height/(ymax-ymin+350));
    const surface=this.overview?nightMap:baseMap;
    ctx.fillStyle=surface.ground;
    ctx.fillRect(0,0,width,height);
    for (const district of geography.districts) {
      this.shape(district.geometry);
      ctx.fillStyle=surface.district;
      ctx.fill("evenodd");
      ctx.strokeStyle=surface.boundary;
      ctx.lineWidth=1.6;
      ctx.stroke();
    }
    ctx.beginPath();
    for (const line of geography.roads) this.path(line);
    ctx.lineCap="round";ctx.lineJoin="round";
    if (!this.overview) {ctx.strokeStyle=surface.roadEdge;ctx.lineWidth=3;ctx.stroke();}
    ctx.strokeStyle=surface.road;ctx.lineWidth=this.overview?.85:1.55;ctx.stroke();
    if (this.layer) {
      for (const cell of this.research) {
        this.shape(cell.geometry);
        const value=cell[this.layer];
        ctx.fillStyle=value==null?"#52615c36":value>(this.layer==="elderly"?65:24)?"#a8493478":value>12?"#b9893c75":"#4c8b7e70";
        ctx.fill("evenodd");
        ctx.strokeStyle="#46595045";ctx.lineWidth=.65;ctx.stroke();
      }
    }
    ctx.fillStyle=surface.text;ctx.font='700 12px "Noto Sans KR", system-ui';
    for (const [name, point] of Object.entries(geography.demo)) {
      const [x,y]=this.screen(point.x,point.y);
      ctx.fillText(name,x+9,y-11);
    }
    if (this.alternativeRoutes?.length) {
      ctx.save();ctx.beginPath();
      for (const line of this.alternativeRoutes) this.path(line);
      ctx.setLineDash([6,4]);ctx.strokeStyle="#76837a";ctx.lineWidth=3;ctx.stroke();ctx.restore();
    }
    if (this.route?.length || this.routeConnectors?.length) {
      if (this.routeConnectors?.length) {
        ctx.save();ctx.beginPath();
        for (const leg of this.routeConnectors) this.path(leg);
        ctx.setLineDash([5,5]);ctx.lineWidth=3;ctx.strokeStyle="#4d645b";ctx.stroke();ctx.restore();
      }
      ctx.beginPath();this.path(this.route);ctx.strokeStyle="white";ctx.lineWidth=8;ctx.stroke();
      ctx.strokeStyle=this.routeColor||"#244d40";ctx.lineWidth=4;ctx.stroke();
    }
    if (this.nextTurn) {
      const [x,y]=this.screen(...this.nextTurn);
      ctx.beginPath();ctx.arc(x,y,7,0,2*Math.PI);
      ctx.fillStyle="#e6b976";ctx.fill();ctx.strokeStyle="#173b31";ctx.lineWidth=2;ctx.stroke();
    }
    this.hits=[];
    const groups=new Map();
    const grid=!this.overview&&this.factor<.3?30:0;
    for (const facility of this.facilities) {
      const [x,y]=this.screen(facility.x,facility.y);
      if (x<-20||x>width+20||y<-20||y>height+20) continue;
      const key=grid?`${Math.round(x/grid)},${Math.round(y/grid)}` : facility.id;
      if (!groups.has(key)) groups.set(key,{x,y,facilities:[]});
      groups.get(key).facilities.push(facility);
    }
    for (const dot of groups.values()) {
      const {x,y,facilities}=dot;
      const [facility]=facilities;
      const r=facilities.length>1||this.overview?10:6;
      const type=facility.type;
      if (facilities.some(f=>f.id===this.selectedId)) {
        ctx.beginPath();ctx.arc(x,y,r+5,0,Math.PI*2);ctx.strokeStyle="#d08318";ctx.lineWidth=2.4;ctx.stroke();
      }
      ctx.fillStyle=facilities.length>1?"#23554c":palette[type];
      ctx.beginPath();
      if (type==="store" && facilities.length===1) ctx.roundRect(x-r,y-r,r*2,r*2,2);
      else if (type==="other" && facilities.length===1) {
        ctx.moveTo(x,y-r-1);ctx.lineTo(x+r+1,y);ctx.lineTo(x,y+r+1);ctx.lineTo(x-r-1,y);ctx.closePath();
      }
      else ctx.arc(x,y,r,0,Math.PI*2);
      ctx.fill();ctx.strokeStyle="white";ctx.lineWidth=1.6;ctx.stroke();
      if (facilities.length>1||type==="night"||facility.coordinate_review) {
        ctx.fillStyle="#fff";ctx.textAlign="center";ctx.textBaseline="middle";
        ctx.font=`800 ${facilities.length>1?10:12}px system-ui`;
        ctx.fillText(facilities.length>1?facilities.length:type==="night"?"+":"!",x,y);
        ctx.textAlign="start";ctx.textBaseline="alphabetic";
      }
      this.hits.push(dot);
    }
    if (this.origin && Number.isFinite(this.origin.x)) {
      const [x,y]=this.screen(this.origin.x,this.origin.y);
      ctx.beginPath();ctx.arc(x,y,11,0,2*Math.PI);ctx.fillStyle="#09625744";ctx.fill();
      ctx.beginPath();ctx.arc(x,y,6,0,2*Math.PI);ctx.fillStyle="#096257";ctx.fill();ctx.strokeStyle="white";ctx.lineWidth=2;ctx.stroke();
      if (Number.isFinite(this.heading)) {
        ctx.save();ctx.translate(x,y);ctx.rotate(this.heading*Math.PI/180);
        ctx.beginPath();ctx.moveTo(0,-12);ctx.lineTo(4,0);ctx.lineTo(-4,0);ctx.closePath();
        ctx.fillStyle="#244d40";ctx.strokeStyle="#fff";ctx.lineWidth=1.5;ctx.fill();ctx.stroke();ctx.restore();
      }
    }
    if (this.onPoint) {
      ctx.beginPath();ctx.moveTo(width/2-7,height/2);ctx.lineTo(width/2+7,height/2);
      ctx.moveTo(width/2,height/2-7);ctx.lineTo(width/2,height/2+7);
      ctx.strokeStyle="#23554c";ctx.lineWidth=1.3;ctx.stroke();
    }
  }
}
