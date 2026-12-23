const scene = document.querySelector('.landscape')
for(let i=0;i<24;i++){
  const petal=document.createElement('i')
  const size=6+(i*7)%10
  petal.style.cssText=`left:${(i*37)%109}%;width:${size}px;--drift:${6+i%9}vw;animation-duration:${12+i%11}s;animation-delay:-${(i*13)%23}s`
  scene.append(petal)
}

const tree=scene.querySelector('.warrior')
const branches=[[28,19],[38,11],[46,13],[60,8],[73,14],[80,9],[88,20],[53,20],[71,27]]
branches.forEach(([x,y],index)=>{
  const petal=document.createElement('i')
  petal.style.left=x+'%'
  petal.style.top=y+'%'
  petal.style.animationDuration=(7+index%4*1.3)+'s'
  petal.style.animationDelay=-(index*2.7)+'s'
  tree.append(petal)
})

const river=scene.querySelector('.valley')
for(const [x,y,delay] of [[29,90,0],[29,90,-4.3],[57,86,-2],[42,94,-3]]){
  const ring=document.createElement('span')
  ring.style.left=x+'%'
  ring.style.top=y+'%'
  ring.style.animationDelay=delay+'s'
  river.append(ring)
}

import('./wind.js').then(({animateInk})=>animateInk(tree)).catch(console.warn)
