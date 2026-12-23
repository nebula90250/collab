// Coordinates are in the original illustration's 376 × 497 space.
const width=376, height=497
const reduced=matchMedia('(prefers-reduced-motion: reduce)')

function layer(){
  const canvas=document.createElement('canvas')
  canvas.width=width
  canvas.height=height
  return canvas.getContext('2d')
}

// Spring response to a shared wind field. The ends lag behind the roots.
function spring(frequency){
  let x=0, v=0
  return (target,dt)=>{
    v+=((target-x)*frequency*frequency-1.6*frequency*v)*dt
    x+=v*dt
    return x
  }
}

function gust(t){
  return .52*Math.sin(t*1.72)+.32*Math.sin(t*2.83+.8)+.22*Math.sin(t*4.4)+.14*Math.sin(t*6.1)
}

// The two boughs meet the trunk at separate joints.
const boughs=[
  [264,87,'M0 0H280L274 41L244 61L235 82L258 89L224 89L183 77L151 92L123 105L0 121Z',.042],
  [258,99,'M0 121L123 105L151 92L183 77L224 89L258 89L263 110L222 142L143 147L116 181L0 190Z',.06],
  [311,58,'M233 0H319L307 54L270 59L235 80L244 61L274 41L280 0Z',.069]
]

// Cloth strips are attached along the painted shoulder. Each section follows
// the previous one with inertia, keeping the length of the seam constant.
const tails=[
  [235,244,76, .12,-.17,6,'#49423d'],
  [231,244,102,.15,.37,11,'#302d2b'],
  [227,250,92,.42,.71,16,'#403a37'],
  [222,265,80,.51,.89,9,'#59514d'],
  [214,273,85,.78,.62,8,'#393432']
]
function cloth([x,y,length,start,end,radius,color],index){
  const joints=Array.from({length:14},()=>spring(18+index))
  return (ctx,time,dt)=>{
    const edge=[],fold=[],other=[]
    let a=x,b=y
    joints.forEach((move,i)=>{
      const u=i/(joints.length-1)
      const wave=move(gust(time-u*.53-index*.08),dt)
      const angle=start+(end-start)*u+u*(wave*.47+Math.sin(7*u-time*4+index)*.14)
      const c=Math.cos(angle),s=Math.sin(angle)
      const r=radius*(1-u**1.5)*(.88+.12*Math.cos(23*u))
      edge.push([a-s*r,b+c*r])
      fold.push([a-s*r*.35,b+c*r*.35])
      other.push([a+s*r,b-c*r])
      a+=length*c/(joints.length-1)
      b+=length*s/(joints.length-1)
    })
    ctx.beginPath()
    for(const p of [...edge,...other.reverse()])ctx.lineTo(...p)
    ctx.fillStyle=color
    ctx.fill()
    ctx.beginPath()
    for(const p of fold)ctx.lineTo(...p)
    ctx.strokeStyle='#eee4d235'
    ctx.lineWidth=.85
    ctx.stroke()
  }
}

export async function animateInk(root){
  const image=new Image()
  image.src='ronin.jpg'
  await image.decode()
  const base=layer(), ctx=layer()
  base.drawImage(image,0,0)
  const branches=boughs.map(([x,y,d,range],i)=>{
    const path=new Path2D(d)
    const cut=layer()
    cut.clip(path)
    cut.drawImage(image,0,0)
    base.fillStyle='#fff3e5'
    base.fill(path)
    const move=spring(6+i)
    return (t,dt)=>{
      ctx.save()
      ctx.translate(x,y)
      ctx.rotate(move(gust(t-i*.18)*range,dt))
      ctx.drawImage(cut.canvas,-x,-y)
      ctx.restore()
    }
  })
  // Clear only the free ends. The fixed coat, sword and legs stay on the plate.
  base.fillStyle='#fff3e5'
  base.fill(new Path2D('M236 226L285 218L320 241L332 286L302 308L278 328L254 324L246 318L235 300L223 292L217 272L228 259Z'))
  // Feather the painted folds over the simulated fabric at its attachment.
  const shoulder=layer()
  shoulder.drawImage(image,180,205,88,105,180,205,88,105)
  shoulder.globalCompositeOperation='destination-in'
  const fade=shoulder.createLinearGradient(214,246,252,268)
  fade.addColorStop(0,'black')
  fade.addColorStop(1,'transparent')
  shoulder.fillStyle=fade
  shoulder.fillRect(0,0,width,height)
  const strips=tails.map(cloth)
  ctx.canvas.className='ink'
  root.prepend(ctx.canvas)
  let frame=0, last=0
  function draw(now){
    frame=requestAnimationFrame(draw)
    if(now-last<32)return
    const dt=Math.min(.04,(now-last)/1000)
    last=now
    ctx.drawImage(base.canvas,0,0)
    for(const branch of branches)branch(now/1000,dt)
    for(const strip of strips)strip(ctx,now/1000,dt)
    ctx.drawImage(shoulder.canvas,0,0)
  }
  function update(){
    cancelAnimationFrame(frame)
    if(reduced.matches)ctx.drawImage(image,0,0)
    else if(!document.hidden)frame=requestAnimationFrame(draw)
  }
  document.addEventListener('visibilitychange',update)
  reduced.addEventListener('change',update)
  update()
}
