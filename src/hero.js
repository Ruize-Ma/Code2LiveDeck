import * as THREE from 'three';

// A code-to-live landscape around the paper's typography. All graphics are
// procedural, and every animation is driven by one pausable time source.
export function initHero(container, { onReady } = {}) {
  if (!(container instanceof HTMLElement)) throw new TypeError('A stage container is required.');
  const pointerTarget = container.closest('.paper-hero') || container;
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: false, alpha: false, powerPreference: 'high-performance' });
  } catch (cause) {
    throw new Error('This live stage requires WebGL.', { cause });
  }
  const resources = new Set();
  let releaseScene = () => {}, released = false;
  function dispose() {
    if(released)return;
    released=true;releaseScene();
    for(const resource of resources)resource.dispose();
    renderer.dispose();renderer.domElement.remove();
  }
  try {
  const background = new THREE.Color('#090c10');
  renderer.setPixelRatio(1);
  renderer.setClearColor(background, 1);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.1;
  renderer.domElement.style.cssText = 'display:block;width:100%;height:100%;touch-action:pan-y;';
  renderer.domElement.setAttribute('aria-hidden', 'true');
  container.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = background;
  const camera = new THREE.PerspectiveCamera(40, 1, .1, 50);
  camera.position.set(0, .12, 7.2);

  const keep = resource => { resources.add(resource); return resource; };
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  let playing = !reducedMotion.matches;
  let disposed = false, contextLost = false, visible = true;
  let phase = 0, energy = .55, lastFrame = 0, raf = 0;
  let aspect = 1.6, compact = false, reveal = 1;
  let halfViewWidth = 4.8;
  let replayElapsed = 2.4;
  let replayActive = false;
  let modeElapsed = 1.2, modeActive = false;
  const modes = { space: new THREE.Vector3(1, 0, 0), signal: new THREE.Vector3(0, 1, 0), flow: new THREE.Vector3(0, 0, 1) };
  const modeWeights = modes.space.clone();
  const modeFrom = modeWeights.clone(), modeTo = modeWeights.clone();
  const pointer = new THREE.Vector2(), pointerSmooth = new THREE.Vector2();
  const root = new THREE.Group();
  scene.add(root);
  const field = new THREE.Group();
  root.add(field);

  const uniforms = {
    uTime: { value: 0 }, uEnergy: { value: energy }, uReveal: { value: reveal },
    uModes: { value: modeWeights }, uPixelRatio: { value: renderer.getPixelRatio() },
    uCompact: { value: 0 },
  };
  const surfaceFunctions = `
    uniform float uTime;
    uniform float uEnergy;
    uniform float uReveal;
    uniform vec3 uModes;
    vec3 liveSurface(vec2 uv) {
      float u=uv.x*2.0-1.0, v=uv.y*2.0-1.0;
      float clock=uTime*.48;
      float tension=.72+uEnergy*.55;
      float a=u*3.14159265+clock*.16;
      // A folded orbital folio. Different latitude lines form one continuous sheet.
      vec3 space=vec3(
        (1.77+v*.54)*cos(a),
        sin(a*2.0-clock*.24)*(.70+uEnergy*.25)+v*.40*cos(a)+.14*sin(v*5.0+clock),
        (1.12+v*.36)*sin(a)
      );
      space.y+=sin(a+clock)*.13;
      // A signal becomes a physical standing-wave surface.
      vec3 signal=vec3(
        u*2.48,
        sin(u*6.283185-clock)*(.66+uEnergy*.50)+v*.36,
        v*.94+cos(u*3.14159265-clock*.4)*.47
      );
      signal.y+=sin(v*4.0+u*3.0+clock)*.06;
      // The slide curls into a broad S-shaped flowing ribbon.
      vec3 flow=vec3(
        u*2.44+sin(v*3.14159265+u*2.0)*.13,
        sin(u*3.14159265+sin(clock*.45)*.36)*tension+v*.66*cos(u*2.5+clock*.14),
        cos(u*3.14159265+clock*.16)*.68+v*.91*sin(u*2.5+clock*.20)
      );
      flow.z+=sin(u*6.0+v*3.0-clock)*.24;
      vec3 spatial=space*uModes.x+signal*uModes.y+flow*uModes.z;
      vec3 flatPosition=vec3(u*2.5,v*1.38,0.0);
      return mix(flatPosition,spatial,uReveal);
    }
    vec3 liveColor(vec2 uv) {
      vec3 ice=vec3(.12,.82,1.0);
      vec3 acid=vec3(.72,1.0,.23);
      vec3 pale=vec3(.68,1.0,.85);
      float gradient=smoothstep(.08,.9,uv.y*.76+uv.x*.24);
      vec3 color=mix(ice,acid,gradient);
      color=mix(color,pale,pow(1.0-abs(uv.y-.5)*2.0,8.0)*.30);
      float copper=smoothstep(.86,.99,uv.y)*smoothstep(.55,.95,uv.x);
      return mix(color,vec3(1.0,.48,.21),copper*.9);
    }
    float readingLight(vec2 screenPosition) {
      // Keep motion visible through the center, with softer light behind text.
      float radius=length(screenPosition*vec2(1.10,1.02));
      return .34+.66*smoothstep(.08,.94,radius);
    }
  `;
  const vertex = `
    ${surfaceFunctions}
    attribute vec2 fieldUv;
    varying vec2 vUv;
    varying float vDepth;
    varying float vReading;
    void main(){
      vUv=fieldUv;
      vec4 mv=modelViewMatrix*vec4(liveSurface(fieldUv),1.0);
      vDepth=clamp((-mv.z-4.0)/6.0,0.0,1.0);
      gl_Position=projectionMatrix*mv;
      vReading=readingLight(gl_Position.xy/gl_Position.w);
    }
  `;
  const lineMaterial = keep(new THREE.ShaderMaterial({
    uniforms, vertexShader: vertex,
    fragmentShader: `
      ${surfaceFunctions}
      varying vec2 vUv;
      varying float vDepth;
      varying float vReading;
      void main(){
        float lane=floor(vUv.y*92.0);
        float stream=pow(.5+.5*sin(vUv.x*32.0-uTime*(.85+uEnergy)+lane*.17),13.0);
        float fine=.5+.5*sin(vUv.x*130.0+lane*.9-uTime*1.7);
        float edge=pow(abs(vUv.y-.5)*2.0,10.0);
        float brilliance=.28+stream*.72+edge*.24;
        vec3 color=liveColor(vUv)*(brilliance*1.8);
        float alpha=(.34+stream*.52+edge*.12)*(1.0-vDepth*.27)*vReading;
        alpha*=smoothstep(0.0,.018,vUv.x)*(1.0-smoothstep(.982,1.0,vUv.x));
        gl_FragColor=vec4(color,alpha);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>

      }
    `,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
  }));

  // Longitudinal fibers are actual 3D segments, not a screen-space decoration.
  const rows = 72, steps = 192;
  const lineUvs = new Float32Array(rows*(steps-1)*4);
  const linePositions = new Float32Array(rows*(steps-1)*6);
  let index = 0;
  for (let row=0; row<rows; row++) for (let step=0; step<steps-1; step++) {
    lineUvs[index++]=step/(steps-1); lineUvs[index++]=row/(rows-1);
    lineUvs[index++]=(step+1)/(steps-1); lineUvs[index++]=row/(rows-1);
  }
  const fiberGeometry = keep(new THREE.BufferGeometry());
  fiberGeometry.setAttribute('position',new THREE.BufferAttribute(linePositions,3));
  fiberGeometry.setAttribute('fieldUv',new THREE.BufferAttribute(lineUvs,2));
  const fibers = new THREE.LineSegments(fiberGeometry,lineMaterial);
  fibers.frustumCulled=false;
  field.add(fibers);

  const crossUvs=[];
  for(let u=0;u<=30;u++) for(let v=0;v<90;v++) crossUvs.push(u/30,v/90,u/30,(v+1)/90);
  const crossGeometry=keep(new THREE.BufferGeometry());
  crossGeometry.setAttribute('position',new THREE.Float32BufferAttribute(new Float32Array(crossUvs.length/2*3),3));
  crossGeometry.setAttribute('fieldUv',new THREE.Float32BufferAttribute(crossUvs,2));
  const crossMaterial=keep(new THREE.ShaderMaterial({
    uniforms,vertexShader:vertex,
    fragmentShader:`${surfaceFunctions} varying vec2 vUv; varying float vReading; void main(){gl_FragColor=vec4(liveColor(vUv)*.42,.12*vReading);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
}`,
    transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,
  }));
  const crossLines=new THREE.LineSegments(crossGeometry,crossMaterial);
  crossLines.frustumCulled=false;
  field.add(crossLines);

  const particleUvs=[];
  for(let r=0;r<45;r++) for(let c=0;c<126;c++) particleUvs.push(c/125,r/44);
  const particleGeometry=keep(new THREE.BufferGeometry());
  particleGeometry.setAttribute('position',new THREE.Float32BufferAttribute(new Float32Array(particleUvs.length/2*3),3));
  particleGeometry.setAttribute('fieldUv',new THREE.Float32BufferAttribute(particleUvs,2));
  const particleMaterial=keep(new THREE.ShaderMaterial({
    uniforms,
    vertexShader:`
      ${surfaceFunctions}
      uniform float uPixelRatio;
      attribute vec2 fieldUv;
      varying vec2 vUv;
      varying float vLight;
      varying float vReading;
      void main(){
        vec2 uv=fieldUv;
        uv.x=fract(uv.x+uTime*.062*(.4+uEnergy)+uv.y*.04);
        vUv=uv;
        float stream=sin(uv.x*28.0-uTime*1.6+uv.y*15.0);
        vLight=pow(max(stream,0.0),14.0);
        vec4 mv=modelViewMatrix*vec4(liveSurface(uv),1.0);
        gl_PointSize=(.65+vLight*2.2)*uPixelRatio*(6.0/-mv.z);
        gl_Position=projectionMatrix*mv;
        vReading=readingLight(gl_Position.xy/gl_Position.w);
      }
    `,
    fragmentShader:`
      ${surfaceFunctions}
      varying vec2 vUv;
      varying float vLight;
      varying float vReading;
      void main(){
        float r=length(gl_PointCoord-.5)*2.0;
        if(r>1.0)discard;
        float alpha=(1.0-smoothstep(.1,1.0,r))*(.15+vLight*.85)*vReading;
        gl_FragColor=vec4(mix(liveColor(vUv),vec3(.93,1.0,.91),vLight*.55)*(1.0+vLight*1.5),alpha);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>

      }
    `,
    transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,
  }));
  const sparks=new THREE.Points(particleGeometry,particleMaterial);
  sparks.frustumCulled=false;
  field.add(sparks);

  // A fine transparent surface catches the curves' light without hiding their depth.
  const surfaceGeometry=keep(new THREE.PlaneGeometry(1,1,100,40));
  const surfaceUvs=surfaceGeometry.attributes.uv.array.slice();
  surfaceGeometry.setAttribute('fieldUv',new THREE.BufferAttribute(surfaceUvs,2));
  const membraneMaterial=keep(new THREE.ShaderMaterial({
    uniforms,vertexShader:vertex,
    fragmentShader:`
      ${surfaceFunctions}
      varying vec2 vUv;
      varying float vDepth;
      varying float vReading;
      void main(){
        float sheen=pow(.5+.5*sin(vUv.y*6.283185+vUv.x*2.0-uTime*.09),5.0);
        float alpha=(.012+sheen*.037)*uReveal*vReading;
        gl_FragColor=vec4(liveColor(vUv)*.48,alpha);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>

      }
    `,
    transparent:true,depthWrite:false,side:THREE.DoubleSide,blending:THREE.AdditiveBlending,
  }));
  const membrane=new THREE.Mesh(surfaceGeometry,membraneMaterial);
  membrane.frustumCulled=false;
  field.add(membrane);

  // A broad atmospheric tint joins the entire animated background.
  const glowMaterial=keep(new THREE.ShaderMaterial({
    uniforms:{uEnergy:uniforms.uEnergy},
    vertexShader:'varying vec2 vUv;void main(){vUv=uv;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.0);}',
    fragmentShader:`varying vec2 vUv;uniform float uEnergy;void main(){
      vec2 p=(vUv-.5)*vec2(1.0,1.1);
      float g=exp(-dot(p,p)*18.0);
      vec3 color=mix(vec3(.025,.19,.22),vec3(.16,.22,.035),vUv.x);
      gl_FragColor=vec4(color,g*(.27+uEnergy*.15));
        #include <tonemapping_fragment>
        #include <colorspace_fragment>

    }`,transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,
  }));
  const glow=new THREE.Mesh(keep(new THREE.PlaneGeometry(8.5,4.5)),glowMaterial);
  glow.position.set(0,0,-2.2);
  root.add(glow);

  function line(points,color,opacity=1,loop=false){
    const geo=keep(new THREE.BufferGeometry().setFromPoints(points));
    const mat=keep(new THREE.LineBasicMaterial({color,transparent:true,opacity,depthWrite:false}));
    return loop?new THREE.LineLoop(geo,mat):new THREE.Line(geo,mat);
  }
  // Peripheral presentation sheets are generated locally. They suggest the
  // authoring medium without depending on a particular showcase collection.
  function makeSheetTexture(kind){
    const canvas=document.createElement('canvas');canvas.width=960;canvas.height=540;
    const context=canvas.getContext('2d');
    if(context){
      context.fillStyle='#091219';context.fillRect(0,0,960,540);
      context.strokeStyle='#214039';context.lineWidth=1;
      context.beginPath();context.moveTo(40,80);context.lineTo(920,80);context.stroke();
      context.fillStyle='#a6c3b8';context.font='19px monospace';
      context.fillText(['< code / live >','< signal / response >','< scene / state >'][kind],45,48);
      context.fillStyle='#5b797c';context.font='15px monospace';context.fillText('HTML  •  CANVAS  •  INTERACTION',45,505);
      if(kind===0){
        const lines=[['#8bb9b8','const presentation = {'],['#b9e99c','  content: intent,'],['#8bb9b8','  timeline: sequence,'],['#8bb9b8','  onPointer: update,'],['#b9e99c','  onChange: render'],['#8bb9b8','};'],['#688b8b','// write · inspect · revise']];
        context.font='27px monospace';
        lines.forEach(([color,value],i)=>{context.fillStyle=color;context.fillText(value,55,139+i*46);});
      }else if(kind===1){
        context.strokeStyle='#18332e';context.lineWidth=1;
        for(let x=55;x<915;x+=43){context.beginPath();context.moveTo(x,120);context.lineTo(x,440);context.stroke();}
        for(let y=120;y<=440;y+=40){context.beginPath();context.moveTo(55,y);context.lineTo(915,y);context.stroke();}
        for(let layer=0;layer<3;layer++){
          context.strokeStyle=['#95dbcc','#bfe68d','#456f71'][layer];context.lineWidth=layer===0?3:2;context.beginPath();
          for(let x=0;x<=860;x+=3){const y=280+Math.sin(x/860*Math.PI*(4+layer))*75*(1-layer*.19)+Math.sin(x/80)*12; x?context.lineTo(55+x,y):context.moveTo(55+x,y);}
          context.stroke();
        }
      }else{
        context.strokeStyle='#467d73';context.lineWidth=2;
        for(let layer=0;layer<5;layer++){
          const x=250+layer*37,y=137+layer*28;
          context.strokeRect(x,y,390,213);
        }
        context.fillStyle='#b8e594';context.fillRect(285,185,150,6);
        context.fillStyle='#82afb2';context.fillRect(285,213,260,4);
        context.fillStyle='#436d70';context.fillRect(285,234,220,4);
        context.beginPath();context.arc(587,320,38,0,Math.PI*2);context.strokeStyle='#b4e591';context.stroke();
      }
    }
    const texture=keep(new THREE.CanvasTexture(canvas));texture.colorSpace=THREE.SRGBColorSpace;
    texture.anisotropy=Math.min(renderer.capabilities.getMaxAnisotropy(),4);
    return texture;
  }
  const sheets=[];
  const sheetSpecs=[
    {side:-1,y:1.04,z:-.7,rot:[.16,.38,-.13],kind:0},
    {side:1,y:.25,z:-.35,rot:[-.10,-.38,.12],kind:1},
    {side:-1,y:-1.72,z:.14,rot:[.12,.28,.10],kind:2},
  ];
  for(let i=0;i<sheetSpecs.length;i++){
    const spec=sheetSpecs[i],group=new THREE.Group();root.add(group);
    const material=keep(new THREE.MeshBasicMaterial({map:makeSheetTexture(spec.kind),color:new THREE.Color(.64,.64,.64),transparent:true,opacity:0,depthWrite:false,side:THREE.DoubleSide}));
    group.add(new THREE.Mesh(keep(new THREE.PlaneGeometry(1.82,1.024)),material));
    const border=line([new THREE.Vector3(-.935,-.536,.01),new THREE.Vector3(.935,-.536,.01),new THREE.Vector3(.935,.536,.01),new THREE.Vector3(-.935,.536,.01)],i===1?'#a8d4cb':'#a4cf91',0,true);
    group.add(border);
    const backBorder=line([new THREE.Vector3(-.935,-.536,-.07),new THREE.Vector3(.935,-.536,-.07),new THREE.Vector3(.935,.536,-.07),new THREE.Vector3(-.935,.536,-.07)],'#6e9d95',0,true);
    backBorder.position.set(.045,-.045,0);group.add(backBorder);
    const rail=line([new THREE.Vector3(-.935,.57,.01),new THREE.Vector3(-.46,.57,.01)],i===2?'#f5a36c':'#d6ff6b',0);
    group.add(rail);
    sheets.push({group,spec,material,borderMaterial:border.material,backMaterial:backBorder.material,railMaterial:rail.material});
  }

  // Opposing upper and lower light paths wrap one continuous canvas.
  const trajectoryUniforms={...uniforms,uStageWidth:{value:1}};
  const trajectoryFunctions=`
    uniform float uTime;
    uniform float uEnergy;
    uniform float uReveal;
    uniform float uCompact;
    uniform float uStageWidth;
    uniform vec3 uModes;
    vec3 trajectory(vec2 uv){
      float u=uv.x*2.0-1.0;
      float family=step(.5,uv.y);
      float lane=fract(uv.y*2.0)*2.0-1.0;
      float x=u*4.7*(1.0+lane*.035)*uStageWidth;
      float arc=-2.62+pow(abs(u),1.42)*5.35;
      float y=mix(arc,-arc,family)+lane*.20;
      y+=sin(u*5.0-uTime*.30+lane)*.065;
      y+=sin(u*10.0-uTime*.45)*.11*uModes.y;
      float z=-.75+sin(u*3.14159265)*.65+lane*.10;
      z+=sin(u*6.0-uTime*.28)*.30*uModes.z;
      return vec3(x,y,z);
    }
    vec3 trailColor(float along){return mix(vec3(.12,.76,.91),vec3(.70,1.0,.34),smoothstep(.1,.9,along));}
  `;
  const trailUvs=[];
  for(let lane=0;lane<30;lane++)for(let step=0;step<180;step++)trailUvs.push(step/180,lane/29,(step+1)/180,lane/29);
  const trailGeometry=keep(new THREE.BufferGeometry());
  trailGeometry.setAttribute('position',new THREE.Float32BufferAttribute(new Float32Array(trailUvs.length/2*3),3));
  trailGeometry.setAttribute('travelUv',new THREE.Float32BufferAttribute(trailUvs,2));
  const trailMaterial=keep(new THREE.ShaderMaterial({
    uniforms:trajectoryUniforms,
    vertexShader:`${trajectoryFunctions} attribute vec2 travelUv;varying vec2 vUv;void main(){vUv=travelUv;gl_Position=projectionMatrix*modelViewMatrix*vec4(trajectory(travelUv),1.0);}`,
    fragmentShader:`${trajectoryFunctions} varying vec2 vUv;void main(){
      float packet=fract(vUv.x*3.0-uTime*(.20+uEnergy*.12)+vUv.y*.20);
      float highlight=pow(1.0-packet,19.0);
      float fade=smoothstep(0.0,.05,vUv.x)*(1.0-smoothstep(.95,1.0,vUv.x));
      float alpha=(.045+highlight*.48)*fade*(.35+.65*uReveal)*(1.0-uCompact*.36);
      gl_FragColor=vec4(trailColor(vUv.x)*(.30+highlight*2.3),alpha);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>

    }`,transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,
  }));
  const trails=new THREE.LineSegments(trailGeometry,trailMaterial);trails.frustumCulled=false;root.add(trails);
  const moteUvs=[];
  for(let lane=0;lane<18;lane++)for(let segment=0;segment<11;segment++)moteUvs.push(segment/11,lane/17);
  const moteGeometry=keep(new THREE.BufferGeometry());
  moteGeometry.setAttribute('position',new THREE.Float32BufferAttribute(new Float32Array(moteUvs.length/2*3),3));
  moteGeometry.setAttribute('travelUv',new THREE.Float32BufferAttribute(moteUvs,2));
  const moteMaterial=keep(new THREE.ShaderMaterial({
    uniforms:trajectoryUniforms,
    vertexShader:`${trajectoryFunctions} uniform float uPixelRatio;attribute vec2 travelUv;varying float vAlong;void main(){
      vec2 uv=travelUv;uv.x=fract(uv.x+uTime*(.055+uEnergy*.025)+uv.y*.12);vAlong=uv.x;
      vec4 mv=modelViewMatrix*vec4(trajectory(uv),1.0);
      gl_PointSize=(1.15+pow(.5+.5*sin(uv.y*34.0),8.0)*2.1)*uPixelRatio*(7.5/-mv.z);
      gl_Position=projectionMatrix*mv;
    }`,
    fragmentShader:`${trajectoryFunctions} varying float vAlong;void main(){
      float radius=length(gl_PointCoord-.5)*2.0;if(radius>1.0)discard;
      float alpha=(1.0-smoothstep(.05,1.0,radius))*(.5+.5*uReveal)*(1.0-uCompact*.35);
      gl_FragColor=vec4(trailColor(vAlong)*2.3,alpha);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>

    }`,transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,
  }));
  const motes=new THREE.Points(moteGeometry,moteMaterial);motes.frustumCulled=false;root.add(motes);

  // A few moving code-like pixels occupy only the outer reading margins.
  // Their center exclusion also holds on narrow screens.
  const edgeSeeds=[];
  for(let i=0;i<72;i++)edgeSeeds.push(i%2,(i*.61803398875)%1,(i*.41421356237)%1);
  const edgeGeometry=keep(new THREE.BufferGeometry());
  edgeGeometry.setAttribute('position',new THREE.Float32BufferAttribute(new Float32Array(72*3),3));
  edgeGeometry.setAttribute('edgeSeed',new THREE.Float32BufferAttribute(edgeSeeds,3));
  const edgeMaterial=keep(new THREE.ShaderMaterial({
    uniforms:trajectoryUniforms,
    vertexShader:`
      uniform float uTime;uniform float uPixelRatio;uniform float uStageWidth;uniform float uCompact;
      attribute vec3 edgeSeed;varying float vAlpha;varying float vTint;
      void main(){
        float side=edgeSeed.x*2.0-1.0;
        float lane=mix(.65,.98,edgeSeed.y);
        float x=side*4.7*uStageWidth*lane;
        x+=sin(uTime*.16+edgeSeed.z*12.0)*.025;
        float progress=fract(edgeSeed.z+uTime*.027);
        float y=2.85-progress*4.10;
        float z=-.40-edgeSeed.y*.70;
        vec4 mv=modelViewMatrix*vec4(x,y,z,1.0);
        gl_Position=projectionMatrix*mv;
        gl_PointSize=(1.25+edgeSeed.y*1.80)*uPixelRatio*(8.1/-mv.z);
        vAlpha=(.16+edgeSeed.y*.26)*smoothstep(0.0,.09,progress)*(1.0-smoothstep(.88,1.0,progress));
        vAlpha*=1.0-uCompact*.18;vTint=edgeSeed.y;
      }
    `,
    fragmentShader:`
      varying float vAlpha;varying float vTint;
      void main(){
        vec2 p=abs(gl_PointCoord-.5)*2.0;
        float shape=(1.0-smoothstep(.28,.96,p.x))*(1.0-smoothstep(.28,.96,p.y));
        vec3 color=mix(vec3(.26,.64,.78),vec3(.67,.84,.44),vTint);
        gl_FragColor=vec4(color,shape*vAlpha);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>

      }
    `,
    transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,
  }));
  const edgePixels=new THREE.Points(edgeGeometry,edgeMaterial);edgePixels.frustumCulled=false;root.add(edgePixels);

  const smooth=(a)=>a*a*(3-2*a);
  function updateComposition(){
    const mobile=compact;
    // One full-bleed moving field, with the paper identity centered over it.
    // Width follows the viewport; vertical extent fills both portrait and
    // landscape screens rather than creating a separate lower stage.
    const scaleX=THREE.MathUtils.clamp(aspect*1.22,.43,2.9);
    field.scale.set(scaleX,mobile?1.68:1.80,mobile?.75:1.20);
    field.position.set(0,0,-.15);
    field.rotation.set(
      (.08+Math.sin(phase*.25)*.055)*reveal,
      (-.04+Math.sin(phase*.19)*.16)*reveal,
      (-.10+Math.sin(phase*.16)*.055)*reveal,
    );
    uniforms.uTime.value=phase;
    uniforms.uEnergy.value=energy;
    uniforms.uReveal.value=reveal;
    uniforms.uCompact.value=mobile?1:0;
    trajectoryUniforms.uStageWidth.value=THREE.MathUtils.clamp(halfViewWidth/5.1,.22,1.72);
    const spread=smooth(THREE.MathUtils.clamp((reveal-.18)/.82,0,1));
    sheets.forEach(({group,spec,material,borderMaterial,backMaterial,railMaterial},i)=>{
      group.visible=!mobile||i<2;
      const edgeX=spec.side*halfViewWidth*(mobile?.83:.84);
      const y=mobile?(i===0?1.65:-1.6):spec.y;
      const driftX=Math.sin(phase*.24+i*2.1)*(mobile?.035:.14);
      const driftY=Math.sin(phase*.31+i*2.0)*(mobile?.05:.14);
      group.position.set(edgeX*spread+driftX*spread,y*spread+driftY*spread,spec.z);
      group.rotation.set(spec.rot[0]+Math.sin(phase*.19+i)*.05,spec.rot[1]+Math.sin(phase*.23+i)*.08,spec.rot[2]+Math.sin(phase*.17+i)*.04);
      group.scale.setScalar((mobile?.42:.85)*(.80+.20*spread));
      material.opacity=spread*(mobile?.15:.31);
      borderMaterial.opacity=spread*(mobile?.15:.25);
      backMaterial.opacity=spread*(mobile?.07:.11);
      railMaterial.opacity=spread*(mobile?.20:.40);
    });
    glow.position.set(0,0,-2.2);
    glow.scale.set(Math.max(.55,halfViewWidth/3.6),1.7,1);
  }
  function draw(now){
    raf=0;
    if(disposed||!visible||document.hidden||contextLost)return;
    if(playing&&lastFrame&&now-lastFrame<1000/60-1){schedule();return;}
    const dt=playing&&lastFrame?Math.min((now-lastFrame)/1000,.05):0;
    lastFrame=playing?now:0;
    if(playing){
      phase+=dt*(.55+energy*1.25);
      if(replayActive){
        replayElapsed+=dt;
        const progress=THREE.MathUtils.clamp((replayElapsed-.20)/1.85,0,1);
        reveal=smooth(progress);
        if(replayElapsed>=2.1){replayActive=false;reveal=1;}
      }
      if(modeActive){
        modeElapsed+=dt;
        const t=smooth(Math.min(modeElapsed/1.15,1));
        modeWeights.copy(modeFrom).lerp(modeTo,t);
        if(t>=1)modeActive=false;
      }
      pointerSmooth.lerp(pointer,1-Math.exp(-dt*4));
    }
    root.rotation.y=pointerSmooth.x*(compact?.035:.065);
    root.rotation.x=-pointerSmooth.y*.035;
    updateComposition();
    renderer.render(scene,camera);
    // Paused control changes may request one static render, never a new loop.
    if(playing)schedule();
  }
  function schedule(){if(!raf&&!disposed&&visible&&!document.hidden&&!contextLost)raf=requestAnimationFrame(draw);}
  function stop(){if(raf)cancelAnimationFrame(raf);raf=0;lastFrame=0;}
  function resize(){
    if(disposed||contextLost)return;
    const w=Math.max(container.clientWidth,1),h=Math.max(container.clientHeight,1);
    aspect=w/h;compact=w<760||aspect<.85;camera.aspect=aspect;
    camera.position.set(0,.08,8.3);
    halfViewWidth=Math.tan(THREE.MathUtils.degToRad(20))*camera.position.z*aspect;
    camera.lookAt(0,0,0);camera.updateProjectionMatrix();
    const pixelRatio=Math.min(window.devicePixelRatio||1,1.25,Math.sqrt(1400000/(w*h)));
    renderer.setPixelRatio(pixelRatio);
    uniforms.uPixelRatio.value=pixelRatio;
    renderer.setSize(w,h,false);
    schedule();
  }
  function move(event){
    if(!playing||reducedMotion.matches)return;
    const r=pointerTarget.getBoundingClientRect();
    pointer.set((event.clientX-r.left)/r.width*2-1,(event.clientY-r.top)/r.height*2-1);schedule();
  }
  function leave(){if(playing){pointer.set(0,0);schedule();}}
  function visibility(){stop();if(!document.hidden)schedule();}
  function motionChange(event){
    if(event.matches){playing=false;stop();settleTransitions();pointer.set(0,0);pointerSmooth.set(0,0);schedule();}
  }
  function settleTransitions(){
    replayActive=false;replayElapsed=2.1;reveal=1;
    modeActive=false;modeElapsed=1.15;modeWeights.copy(modeTo);
  }
  function lost(event){
    event.preventDefault();contextLost=true;stop();container.dataset.stageState='unavailable';
    container.dispatchEvent(new CustomEvent('stage-unavailable',{bubbles:true}));
  }
  function restored(){
    if(disposed)return;
    contextLost=false;container.dataset.stageState='ready';resize();
    container.dispatchEvent(new CustomEvent('stage-restored',{bubbles:true}));
  }
  let resizeObserver, intersectionObserver;
  releaseScene=()=>{
    disposed=true;stop();resizeObserver?.disconnect();intersectionObserver?.disconnect();
    pointerTarget.removeEventListener('pointermove',move);pointerTarget.removeEventListener('pointerleave',leave);
    document.removeEventListener('visibilitychange',visibility);reducedMotion.removeEventListener('change',motionChange);
    renderer.domElement.removeEventListener('webglcontextlost',lost);renderer.domElement.removeEventListener('webglcontextrestored',restored);
  };
  resizeObserver=new ResizeObserver(resize);resizeObserver.observe(container);
  intersectionObserver=new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;stop();if(visible)schedule();},{rootMargin:'80px'});
  intersectionObserver.observe(container);
  pointerTarget.addEventListener('pointermove',move,{passive:true});pointerTarget.addEventListener('pointerleave',leave);
  document.addEventListener('visibilitychange',visibility);reducedMotion.addEventListener('change',motionChange);
  renderer.domElement.addEventListener('webglcontextlost',lost);renderer.domElement.addEventListener('webglcontextrestored',restored);
  resize();updateComposition();renderer.render(scene,camera);container.dataset.stageState='ready';onReady?.();
  return {
    setPlaying(value){
      const next=Boolean(value);
      if(next===playing){if(next)schedule();else stop();return;}
      playing=next;stop();
      // Keep the last rendered camera pose while a dialog or collapsed section
      // suspends the scene, and resume from the stored animation times.
      if(playing)schedule();else pointer.copy(pointerSmooth);
    },
    setEnergy(value){
      if(Number.isFinite(value)){
        energy=THREE.MathUtils.clamp(value,0,1);
        if(!playing)settleTransitions();
        schedule();
      }
    },
    setMode(value){
      if(!Object.hasOwn(modes,value))return;
      modeFrom.copy(modeWeights);modeTo.copy(modes[value]);modeElapsed=0;
      if(!playing||reducedMotion.matches)settleTransitions();else modeActive=true;
      schedule();
    },
    replay(){
      if(!playing||reducedMotion.matches)settleTransitions();else{replayElapsed=0;reveal=0;replayActive=true;}
      lastFrame=0;schedule();
    },
    dispose,
  };
  } catch(error) {
    dispose();
    throw error;
  }
}
