import {units,decimal} from './api.js'
const day=86400
export function sample(){
  const titles=['Дизайн мобильного банка','Разработка Telegram-бота','Вёрстка лендинга','Логотип для кофейни','Дизайн мобильного банка','Разработка Telegram-бота','Вёрстка лендинга','Оформление афиши']
  const descriptions=[
    'Нужно спроектировать три экрана мобильного банка в Figma. Главный экран, история операций и перевод средств. Подготовить светлую и тёмную темы.',
    'Создать бота для записи на занятия. Добавить выбор даты и напоминание за час до начала.',
    'Сверстать адаптивную страницу по макету. Подготовить мобильное меню и форму заявки.',
    'Разработать знак и шрифтовой логотип. Подготовить версии для стаканов и вывески.'
  ]
  const demo = {
    user:{id:1,username:'Владимир',balance:'2450',wallet_address:'Демо-кошелёк'},
    notices:[{message:'Анна Волкова приняла задание «Дизайн мобильного банка»'}],
    tasks:titles.map((title,i)=>({
      id:i+1,on_chain_id:i+1,title,description:descriptions[i%4],
      customer_id:i>=4&&i<=6?1:2,customer_wallet:'Алексей Смирнов',
      amount_formatted:['1200','850','600','350'][i%4],
      status:['in_progress','open','completed','in_progress'][i-4]||'open',
      freelancer_wallet:i===7?'Демо-кошелёк':i===4?'Анна Волкова':null,
      created_at:new Date(Date.now()-[15,36,60,120,7200,720,9000,9000][i]*60000).toISOString(),
      on_chain:{deliveryPeriod:[7,5,3,4][i%4]*day,acceptedAt:Math.floor(Date.now()/1000)-4*day}
    }))
  }
  demo.tasks[7].on_chain.acceptedAt=Math.floor(Date.now()/1000)-day
  demo.tasks[7].description='Подготовить афишу выставки для печати в формате А3.'
  const submitted=demo.tasks[4]
  submitted.status='submitted'
  submitted.history=[{stage:'submitted',actor:'Анна Волкова',note:'Готовы все три экрана. Добавила светлую и тёмную темы.'}]
  submitted.on_chain.deadline=Math.floor(Date.now()/1000)+2*day
  demo.tasks.push({...submitted,id:9,on_chain_id:9,title:'Иллюстрации для каталога',
    description:'Подготовить четыре иллюстрации для печати.',customer_id:2,status:'disputed',
    history:[{stage:'submitted',actor:'Анна Волкова',note:'Передала три иллюстрации в печать.'},
      {stage:'disputed',actor:'Алексей Смирнов',note:'Получены три работы из четырёх. Прошу вернуть четверть бюджета.'}]})
  return demo
}

export function simulate(state,action,task,data){
  let balance=units(state.user.balance)
  if(action==='buy') balance+=units(data.eth_amount)*10000n
  if(action==='create'){
    balance-=units(data.amount)
    if(balance<0n) throw Error('Недостаточно COLLAB')
    const id=state.tasks.length+1
    state.tasks.unshift({...data,id,on_chain_id:id,customer_id:1,status:'open',amount_formatted:data.amount,
      created_at:new Date().toISOString(),on_chain:{deliveryPeriod:data.delivery_period_days*day}})
  }
  if(action==='accept'){
    task.status='in_progress'
    task.freelancer_wallet=state.user.wallet_address
    task.on_chain.acceptedAt=Math.floor(Date.now()/1000)
  }
  const stage={submit:'submitted',revision:'revision',dispute:'disputed',resolve:'completed'}[action]
  if(stage){
    task.history??=[]
    task.history.push({stage,actor:action==='resolve'?'Арбитр':state.user.username,note:data.note})
    task.status=stage
    task.on_chain.deadline=Math.floor(Date.now()/1000)+2*day
  }
  if(['approve','cancel','claim','resolve'].includes(action)){
    task.status=action==='cancel'?'cancelled':'completed'
    const budget=units(task.amount_formatted)
    const paid=action==='cancel'?0n:action==='resolve'?units(data.pay_amount):budget
    task.paid=decimal(paid)
    task.refund=decimal(budget-paid)
    if(task.customer_id===state.user.id)balance+=budget-paid
    if(task.freelancer_wallet===state.user.wallet_address)balance+=paid
  }
  state.user.balance=decimal(balance)
}
