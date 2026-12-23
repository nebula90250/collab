import {reconnect,localBalance,fundLocal,metaMask,api,list,units,decimal,account,transact} from './api.js'
import {sample,simulate} from './demo.js'

const $=q=>document.querySelector(q)
const main=$('main'), dialog=$('dialog'), header=$('header')
const demo=new URLSearchParams(location.search).has('demo')
const state=demo?sample():{user:null,tasks:[],notices:[]}
const labels={submitted:'На проверке',revision:'Доработка',disputed:'Спор',open:'Открыто',in_progress:'В работе',completed:'Завершено',cancelled:'Отменено'}
const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const short=s=>esc(s?.startsWith('0x')?s.slice(0,6)+'…'+s.slice(-4):s)
const money=n=>esc(String(n).replace(/^\d+/,x=>BigInt(x).toLocaleString('ru-RU')))+' COLLAB'
const button=(action,label,cls='')=>`<button type="button" class="${cls}" data-action="${action}">${label}</button>`
const link=(route,title,cls='')=>`<a class="${cls}" href="#${route}">${title}</a>`
const icons={
 bell:'<path d="M5 10a7 7 0 0 1 14 0c0 6 2 6 2 8H3c0-2 2-2 2-8M10 21q2 2 4 0M12 1v2"/>',
 coin:'<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 4 18 4 18 0V5M3 10c0 4 18 4 18 0M3 15c0 4 18 4 18 0"/>',
 search:'<circle cx="10" cy="10" r="7"/><path d="m15 15 7 7"/>',
 clock:'<circle cx="12" cy="12" r="10"/><path d="M12 6v6l5 3"/>',
 filter:'<path d="M2 7h5m5 0h10M2 17h10m5 0h5"/><circle cx="9.5" cy="7" r="2.5"/><circle cx="14.5" cy="17" r="2.5"/>'
}
const icon=k=>`<svg aria-hidden="true" viewBox="0 0 24 24">${icons[k]}</svg>`
function crest(id){
  const paths=['M0 -1 Q-16 -23 -2 -22 L0 -18 L2 -22 Q16 -23 0 -1','M0 -2 Q-15 -12 0 -23 Q15 -12 0 -2','M0 -1 Q-7 -15 0 -23 Q7 -15 0 -1','M0 -2 Q-12 -14 -6 -21 L0 -19 L6 -21 Q12 -14 0 -2']
  const i=(id-1)%4,n=[5,4,8,3][i]
  return '<svg class="crest" viewBox="-25 -25 50 50">'+Array.from({length:n},(_,j)=>`<path transform="rotate(${360*j/n})" d="${paths[i]}"/>`).join('')+'</svg>'
}
let current,route,selected,query='',sort='new',busy=false,version=0,offline='',timer
const mine=t=>t.customer_id===state.user?.id
const worker=t=>!!state.user&&t.freelancer_wallet===state.user.wallet_address
const amount=t=>t.amount_formatted
const status=t=>`<span class="status ${t.status}">${t.on_chain_id==null?'Ожидает подписи или индексации':labels[t.status]}</span>`
const days=n=>n+' '+(n%100>=11&&n%100<=14?'дней':n%10===1?'день':[2,3,4].includes(n%10)?'дня':'дней')
function ago(date){
  const mins=Math.max(0,Math.floor((Date.now()-Date.parse(date))/60000))
  const fmt=new Intl.RelativeTimeFormat('ru')
  return mins<1?'только что':mins<60?fmt.format(-mins,'minute'):mins<1440?fmt.format(-Math.floor(mins/60),'hour'):fmt.format(-Math.floor(mins/1440),'day')
}
function notify(text,persist=false){
  const el=$('[role=status]')
  clearTimeout(timer)
  el.textContent=text
  el.hidden=!text
  if(!persist) timer=setTimeout(()=>el.hidden=true,5500)
}
function top(){
  const u=state.user
  const nav=(key,label)=>link(key,label,route===key?'active':'')
  header.innerHTML=`<div class="bar">
    ${link('market','<img src="seal.svg" alt="">Collab','brand')}
    <nav>${nav('market','Биржа')}${nav('orders','Мои заказы')}${nav('work','Моя работа')}${nav('wallet','Кошелёк')}${arbiter()?nav('court','Арбитраж'):''}</nav>
    <div class="tools">${demo?'<a class="tag" href="/">Выйти из демо</a>':''}
    ${u?link('wallet',icon('coin')+money(u.balance),'balance')+button('notices',icon('bell')+'<span class="sr">Уведомления</span>','bell')+button('profile','<span class="sr">Профиль</span>','avatar'):button('login','Войти','dark')}</div></div>`
}
function heading(title,create=false){
  return `<div class="heading"><h1>${esc(title)}</h1>${create&&!state.user?.is_arbiter?link('create','＋ Создать задание','dark'):''}</div>`
}
function taskRow(t,market=false){
  const period=t.on_chain?.deliveryPeriod
  return `<button class="row ${market&&selected===t.id?'chosen':''}" data-action="${market?'select':'detail'}" data-id="${t.id}">
    ${crest(t.id)}<span class="title">${esc(t.title)}${market?`<small>${icon('clock')}${ago(t.created_at)}${period?'　·　'+days(period/86400):''}</small>`:''}</span>
    ${market?'':status(t)}<b>${money(amount(t))}</b></button>`
}
function market(){
  main.innerHTML=heading('Биржа заданий',true)+`<div class="split">
    <section><div class="search"><label>${icon('search')}<input type="search" placeholder="Поиск заданий" aria-label="Поиск заданий" value="${esc(query)}"></label>
    ${button('filter',icon('filter')+'<span class="sr">Сортировка</span>','outline')}</div><div id="rows"></div></section>
    <article></article></div>`
  $('.search input').oninput=e=>{query=e.target.value; results()}
  results()
}
function results(){
  const items=state.tasks.filter(t=>t.status==='open'&&t.on_chain_id!=null&&!mine(t)&&
    (t.title+' '+t.description).toLowerCase().includes(query.toLowerCase()))
  if(sort==='price')items.sort((a,b)=>Number(amount(b))-Number(amount(a)))
  current=items.find(t=>t.id===selected)||items[0]
  selected=current?.id
  $('#rows').innerHTML=items.map(t=>taskRow(t,true)).join('')||'<p>Подходящих заданий пока нет.</p>'
  $('article').innerHTML=current?preview(current):''
  if(current) hydrate(current)
}
function preview(t){
  const period=t.on_chain?.deliveryPeriod
  return `<h2>${esc(t.title)}</h2>
    <p>${short(t.customer_wallet)}　·　${ago(t.created_at)}</p>
    <div class="facts"><div>Бюджет<strong>${money(amount(t))}</strong></div><div>Срок выполнения<strong>${period?days(period/86400):'Уточняется'}</strong></div></div>
    <h3>Описание задания</h3><p class="description">${esc(t.description)||'Без описания'}</p>
    ${state.user?.is_arbiter?'':button('accept','Принять задание','red')}`
}
async function hydrate(t){
  if(t.on_chain||demo)return
  try{
    const detail=await api('tasks/'+t.id)
    if(current!==t||route!=='market')return
    if(detail.on_chain){
      Object.assign(t,detail)
      $('article').innerHTML=preview(t)
      $('.chosen').outerHTML=taskRow(t,true)
    }
  }catch(e){notify(e.message)}
}
function collection(){
  const own=route==='orders'
  const items=state.tasks.filter(own?mine:worker)
  main.innerHTML=heading(own?'Мои заказы':'Моя работа',own)+
    (items.map(t=>taskRow(t)).join('')||'<p>Здесь пока нет заданий.</p>')+button('refresh','Обновить','subtle')
}
const arbiter=()=>demo||state.user?.is_arbiter
const inCourt=t=>arbiter()&&!mine(t)&&!worker(t)&&t.history?.some(h=>h.stage==='disputed')
const stages={submitted:'Работа сдана',revision:'Запрошена доработка',disputed:'Открыт спор',completed:'Решение арбитра'}
function detail(t){
  const owner=mine(t), executor=worker(t), judge=inCourt(t)
  const deadline=t.on_chain?.deadline??(t.on_chain?.acceptedAt+t.on_chain?.deliveryPeriod)
  const expired=deadline*1000<=Date.now()
  const reviewing=t.status==='submitted'
  const working=['in_progress','revision'].includes(t.status)
  const actions=[]
  const act=(key,title,style='outline wide')=>actions.push(button(key,title,style))
  if(t.on_chain_id!=null){
    if(executor&&working&&!expired)act('submitPrompt','Готово · Сдать работу','red')
    if(owner&&reviewing){
      act('pay','Принять и оплатить','red')
      if(!expired)act('revisionPrompt','Вернуть на доработку')
    }
    if(executor&&reviewing&&expired)act('claim','Получить оплату','red')
    if(owner&&(t.status==='open'||t.status==='in_progress'&&expired))act('cancelPrompt','Отменить заказ')
    if((owner||executor)&&(working||reviewing&&!expired))act('disputePrompt','Открыть спор')
    if(judge&&t.status==='disputed')act('resolvePrompt','Вынести решение','red')
  }
  const back=judge?['court','Арбитраж']:owner?['orders','Мои заказы']:['work','Моя работа']
  const history=(t.history||[]).map(h=>`<li><b>${stages[h.stage]||''}</b> · ${short(h.actor)}<p class="description">${esc(h.note)}</p></li>`).join('')
  main.innerHTML=link(...back,'crumb')+
    `<div class="heading"><h1>${esc(t.title)}</h1>${status(t)}</div>
    <div class="panel"><section>
    ${!owner?'<div class="line">Заказчик <b>'+short(t.customer_wallet)+'</b></div>':''}
    ${!executor?'<div class="line">Исполнитель <b>'+ (short(t.freelancer_wallet)||'Не назначен')+'</b></div>':''}
    <p class="description">${esc(t.description)}</p><div class="line">Бюджет <b>${money(amount(t))}</b></div>
    ${working||reviewing?`<div class="line">${reviewing?'Проверить до':'Сдать до'} <b>${deadline?new Date(deadline*1000).toLocaleString('ru-RU'):'Срок недоступен'}</b></div>`:''}
    ${history?'<h3>История работы</h3><ol>'+history+'</ol>':''}
    ${t.status==='disputed'?'<p>Выплата приостановлена до решения арбитра.</p>':''}
    ${reviewing?'<p>По истечении 48 часов без ответа исполнитель может получить весь бюджет.</p>':''}
    ${working&&expired?'<p>Срок сдачи истёк. Разногласия можно передать арбитру.</p>':''}
    ${t.paid!=null?'<div class="line">Исполнителю <b>'+money(t.paid)+'</b></div><div class="line">Возврат заказчику <b>'+money(t.refund)+'</b></div>':''}
    ${actions.join('')}${button('refresh','Обновить','subtle')}</section></div>`
}
function court(){
  const cases=state.tasks.filter(t=>t.status==='disputed'&&!mine(t)&&!worker(t))
  main.innerHTML=heading('Арбитраж')+'<p>Споры, ожидающие решения</p>'+
    (cases.map(t=>taskRow(t)).join('')||'<p>Открытых споров нет.</p>')+button('refresh','Обновить','subtle')
}
function workflowForm(action){
  const [title,label,cta]={
    submit:['Сдать работу','Результат или ссылка на него','Сдать на проверку'],
    revision:['Доработка','Что нужно исправить за 48 часов?','Вернуть в работу'],
    dispute:['Открыть спор','Опишите проблему и приложите ссылки на доказательства','Передать арбитру'],
    resolve:['Решение арбитра','Обоснование решения','Завершить спор']
  }[action]
  const split=action==='resolve'
  modal(title,`<form data-action="${action}">
    <label>${label}<textarea name="note" rows="3" maxlength="1000" required></textarea></label>
    <p>Текст будет публичным в блокчейне. Не указывайте личные данные.</p>
    ${split?field('Исполнителю, COLLAB','pay_amount',number+' value="'+esc(amount(current))+'"')+'<div class="line">Заказчику <b id="refund">0 COLLAB</b></div>':''}
    ${submit(cta)}</form>`)
  if(split)$('dialog input').oninput=e=>{
    try{
      const refund=units(amount(current))-units(e.target.value)
      $('#refund').innerHTML=refund<0n?'Сверх бюджета':money(decimal(refund))
    }catch{$('#refund').textContent='—'}
  }
}
const field=(label,name,attrs='')=>`<label>${label}<input required name="${name}" ${attrs}></label>`
const number='inputmode="decimal" maxlength="32"'
const submit=text=>`<button class="red">${text}</button>`
function create(){
  main.innerHTML=heading('Новое задание')+`<div class="panel"><form data-action="create">
    ${field('Название','title','minlength="3" maxlength="200"')}
    <label>Описание<textarea name="description" rows="5" maxlength="5000"></textarea></label>
    <div class="pair">${field('Бюджет, COLLAB','amount',number)}${field('Срок, дней','delivery_period_days','type="number" min="1" max="365" value="7"')}</div>
    ${submit('Опубликовать')}</form></div>`
}
async function wallet(rev){
  main.innerHTML=heading('Кошелёк')+'<p>Загружаем курс COLLAB…</p>'
  let price,chain
  try{
    if(demo){price='0.0001'}
    else{
      const [quote,info]=await Promise.all([api('tokens/price'),api('info')])
      price=quote.price_per_token_eth
      chain=info.chain
    }
  }catch(e){
    if(rev===version)main.innerHTML=heading('Кошелёк')+'<p>'+esc(e.message)+'</p>'+button('refresh','Повторить','dark')
    return
  }
  if(rev!==version)return
  const user=state.user
  let funding=''
  if(user&&!demo&&chain.chain_id===31337){
    try{
      const balance=await localBalance(user.wallet_address)
      funding='<div class="line">Тестовый баланс <b>'+esc(balance)+' ETH</b></div>'+
        button('fundLocal','Получить 10 тестовых ETH','outline wide')+
        '<p class="wallet-hint">Только в локальной сети Anvil. Оставьте немного ETH на комиссию.</p>'
    }catch{funding='<p>Проверьте доступ к локальному Anvil на порту 8545.</p>'}
    if(rev!==version)return
  }
  const network=demo?'Демо без транзакций':chain.chain_id===31337?'Anvil · 31337':'Сеть '+esc(chain.chain_id)
  const accountInfo=user
    ? '<p class="description">'+esc(user.wallet_address)+'</p><h2>'+money(user.balance)+'</h2>'
    : '<h2>Баланс COLLAB</h2><p>Войдите, чтобы увидеть баланс и купить токены.</p>'
  const actions=user?submit('Купить COLLAB'):button('login','Войти','red')+button('register','Зарегистрироваться','outline wide')
  main.innerHTML=heading('Кошелёк')+'<div class="panel"><section>'+accountInfo+
    '<div class="line">Сеть <b>'+network+'</b></div>'+
    (user&&!demo?'<button type="button" class="outline wide" data-action="reconnect" data-chain="'+esc(chain.chain_id)+'">Переподключить MetaMask</button><p id="connection" role="alert"></p>':'')+funding+
    '<div class="line">1 COLLAB <b>'+esc(price)+' ETH</b></div>'+
    '<h3>Расчёт покупки</h3><form data-action="'+(user?'buy':'guestLogin')+'">'+
    field('Сумма покупки, ETH','eth_amount',number+' placeholder="0,01"')+
    '<div class="line">К получению <b id="quote">—</b></div>'+actions+'</form>'+
    (!demo&&!metaMask()?'<p class="wallet-hint">Для регистрации и подписи транзакций откройте сайт в браузере с MetaMask.</p>':'')+
    button('refresh','Обновить','subtle')+'</section></div>'
  $('main input').oninput=e=>{
    try{$('#quote').innerHTML=money(decimal(units(e.target.value)*10n**18n/units(price)))}
    catch{$('#quote').textContent='—'}
  }
}
function modal(title,html){
  dialog.innerHTML=button('close','×','close')+'<h2>'+esc(title)+'</h2>'+html+'<p class="error"></p>'
  if(!dialog.open)dialog.showModal()
}
function auth(register=false){
  modal(register?'Регистрация':'Вход',`<form data-action="${register?'register':'login'}">
    ${field('Имя пользователя','username','autocomplete="username" minlength="3" maxlength="50"')}
    ${field('Пароль','password','type="password" minlength="6" maxlength="128" autocomplete="'+(register?'new':'current')+'"' )}
    ${register?'<p>'+(metaMask()?'MetaMask обнаружен. Подтвердите подключение в расширении.':'MetaMask не обнаружен. Проверьте доступ расширения к этому сайту.')+'</p>':''}
    ${submit(register?'Подключить кошелёк':'Войти')}</form>
    ${register?button('login','Уже есть аккаунт','subtle'):button('register','Зарегистрироваться','subtle')}
    <a class="subtle" href="/?demo">Открыть демо</a>`)
}
function payment(){
  modal('Принять работу?', '<p>Исполнитель получит '+money(amount(current))+'. Заказ будет завершён.</p><form data-action="approve">'+submit('Подтвердить оплату')+'</form>')
}
async function render(){
  const rev=++version
  const [page,id]=location.hash.slice(1).split('/')
  route=page||'market'
  document.body.dataset.page=offline?'offline':route
  current=null
  top()
  if(route==='wallet'&&!offline)return wallet(rev)
  if(offline){
    main.innerHTML=heading(route==='wallet'?'Кошелёк':'Биржа заданий')+'<p>'+esc(offline)+'</p>'+button('refresh','Повторить','dark')+' <a class="subtle" href="/?demo">Открыть демо</a>'
    return
  }
  if(route!=='market'&&!state.user){
    main.innerHTML=button('login','Войти','dark')
    return auth()
  }
  if(!demo&&state.user&&['orders','work','court','market'].includes(route)){
    state.tasks=await list()
    if(rev!==version)return
  }
  if(route==='court'&&arbiter())return court()
  if(route==='create'&&!state.user.is_arbiter)return create()
  if(['orders','work'].includes(route))return collection()
  if(route==='task'){
    const t=demo?state.tasks.find(t=>t.id===Number(id)):await api('tasks/'+Number(id))
    if(rev!==version)return
    if(t&&(mine(t)||worker(t)||inCourt(t))){current=t;return detail(t)}
    return location.replace('#market')
  }
  market()
}
async function refresh(){
  offline=''
  if(!demo){
    try{
      if(sessionStorage.token){
        try{state.user=await api('users/me')}
        catch(e){
          if(!e.message.includes('API token'))throw e
          delete sessionStorage.token
          state.user=null
        }
      }
      if(!state.user&&location.hash!=='#wallet')state.tasks=await list()
    }catch(e){offline=e.message}
  }
  await render()
}
async function operate(action,data){
  if(!state.user)return auth()
  for(const key of ['amount','eth_amount','pay_amount']){
    if(!(key in data))continue
    data[key]=data[key].trim().replace(',','.')
    const raw=units(data[key])
    if(raw<=0n&&action!=='resolve')throw Error('Сумма должна быть больше нуля')
    if(key==='pay_amount'&&raw>units(amount(current)))throw Error('Сумма превышает бюджет')
  }
  if(action==='create'){
    data.title=data.title.trim()
    if(data.title.length<3)throw Error('Введите название от трёх символов')
    data.delivery_period_days=Number(data.delivery_period_days)
  }
  if('note' in data&&!data.note.trim())throw Error('Введите комментарий')
  const task=current
  const path=action==='buy'?'tokens/buy':action==='create'?'tasks':'tasks/'+task.id+'/'+action
  if(demo)simulate(state,action,task,data)
  else await transact(state.user,path,data,text=>notify(text,true))
  dialog.close()
  notify(demo?'Готово · Демо без транзакций':'Транзакция подтверждена')
  const target=action==='create'?'orders':action==='accept'?'work':action==='buy'?'wallet':'task/'+task.id
  history.replaceState(null,'','#'+target)
  await refresh()
}
async function handle(action,el,data){
  switch(action){
    case 'guestLogin':return auth()
    case 'login':case 'register':
      if(!data)return auth(action==='register')
      if(action==='register'){
        const submitButton=el.querySelector('.red')
        const hint=el.querySelector('p')
        const original=hint.textContent
        submitButton.disabled=true
        submitButton.textContent='Ожидаем MetaMask…'
        hint.textContent='Откройте MetaMask в панели расширений и подтвердите запрос на подключение.'
        const controller=new AbortController()
        const cancel=()=>controller.abort()
        dialog.addEventListener('close',cancel,{once:true})
        el.dataset.connecting='true'
        try{
          data.wallet_address=await Promise.race([
            account(),
            new Promise((_,reject)=>controller.signal.addEventListener('abort',()=>reject(controller.signal.reason),{once:true}))
          ])
        }catch(error){
          if(controller.signal.aborted)return
          throw error
        }finally{
          dialog.removeEventListener('close',cancel)
          delete el.dataset.connecting
          submitButton.disabled=false
          submitButton.textContent='Подключить кошелёк'
          hint.textContent=original
        }
        if(!dialog.open||!el.isConnected)return
      }
      sessionStorage.token=(await api('auth/'+action,data)).api_token
      dialog.close()
      return refresh()
    case 'logout':
      delete sessionStorage.token
      location.assign('/')
      return
    case 'close':return dialog.close()
    case 'profile':return modal(state.user.username,'<p class="description">'+esc(state.user.wallet_address)+'</p>'+button('logout',demo?'Выйти из демо':'Выйти','outline'))
    case 'notices':{
      const notices=demo?state.notices:await api('notifications')
      return modal('Уведомления',notices.map(n=>'<p class="line">'+esc(n.message)+'</p>').join('')||'<p>Новых уведомлений нет</p>')
    }
    case 'reconnect':{
      const info=$('#connection')
      const address=state.user.wallet_address
      info.textContent='Выберите в MetaMask адрес '+short(address)+' и подтвердите доступ к сети.'
      el.disabled=true
      let timeout
      try{
        await Promise.race([reconnect(address,Number(el.dataset.chain)),new Promise((_,reject)=>{
          timeout=setTimeout(()=>reject(Error('Проверьте открытые запросы в MetaMask.')),45000)
        })])
        info.textContent='Доступ к адресу '+short(address)+' подтверждён. Можно повторить покупку.'
      }catch(e){
        info.textContent=Number(e.code)===4001?'Подключение отменено.':
          'Проверьте в MetaMask разрешения для '+location.origin+' и адрес '+short(address)+'. '+(Number(e.code)===-32002?'Запрос уже открыт.':e.message)
      }finally{clearTimeout(timeout);el.disabled=false}
      return
    }
    case 'fundLocal':{
      if(demo||!state.user||route!=='wallet')return
      el.disabled=true
      try{
        const balance=await fundLocal(state.user.wallet_address)
        notify('Пополнение подтверждено. Баланс '+balance+' ETH')
        return refresh()
      }finally{el.disabled=false}
    }
    case 'refresh':return refresh()
    case 'select':
      selected=Number(el.dataset.id)
      results()
      if(innerWidth<701)$('article').scrollIntoView()
      return
    case 'filter':return modal('Сортировка',button('new','Сначала новые','outline wide')+button('price','Сначала дорогие','outline wide'))
    case 'new':case 'price':sort=action;dialog.close();return results()
    case 'detail':location.hash='task/'+el.dataset.id;return
    case 'submitPrompt':case 'revisionPrompt':case 'disputePrompt':case 'resolvePrompt':return workflowForm(action.slice(0,-6))
    case 'pay':return payment()
    case 'cancelPrompt':return modal('Отменить заказ?',`<p>Вам вернётся ${money(amount(current))}.</p><div class="pair">${button('close','Назад','outline')}${button('cancel','Отменить заказ','red')}</div>`)
    default:return operate(action,data||{})
  }
}
async function run(fn){
  if(busy)return
  busy=true
  document.body.setAttribute('aria-busy','true')
  if(dialog.open)$('.error').textContent=''
  try{await fn()}
  catch(e){
    const message=/insufficient funds/i.test(e.message)
      ?'Не хватает ETH на сумму и комиссию. В кошельке нажмите «Получить 10 тестовых ETH».'
      :e.code===4001?'Действие отменено в кошельке':e.message
    if(dialog.open){notify('');$('.error').textContent=message}
    else notify(message)
  }finally{busy=false;document.body.removeAttribute('aria-busy')}
}
document.onclick=e=>{
  if(busy){
    if(e.target.closest('.close')&&dialog.querySelector('[data-connecting]'))dialog.close()
    e.preventDefault()
    return
  }
  const el=e.target.closest('button[data-action]')
  if(el)run(()=>handle(el.dataset.action,el))
}
document.onsubmit=e=>{
  e.preventDefault()
  const form=e.target
  run(()=>handle(form.dataset.action,form,Object.fromEntries(new FormData(form))))
}
dialog.oncancel=e=>{if(busy&&!dialog.querySelector('[data-connecting]'))e.preventDefault()}
window.onhashchange=()=>{
  dialog.close()
  window.scrollTo(0,0)
  run(refresh)
}
run(refresh)



