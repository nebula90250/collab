import test from 'node:test'
import assert from 'node:assert/strict'
import {units,decimal,transact} from './public/api.js'
import {sample,simulate} from './public/demo.js'

test('fractional COLLAB amounts stay exact',()=>{
  assert.equal(decimal(units('1200')-units('899,999999999999999999')),'300.000000000000000001')
  for(const n of ['-1','1e2','0.0000000000000000001'])assert.throws(()=>units(n))
})

test('demo publication and refund',()=>{
  const state=sample()
  simulate(state,'create',null,{amount:'100',delivery_period_days:3})
  assert.equal(state.user.balance,'2350')
  simulate(state,'cancel',state.tasks[0],{})
  assert.equal(state.user.balance,'2450')
  assert.equal(state.tasks[0].status,'cancelled')
})

test('demo acceptance, review and payment',()=>{
  const state=sample()
  simulate(state,'accept',state.tasks[0],{})
  assert.equal(state.tasks[0].freelancer_wallet,state.user.wallet_address)
  simulate(state,'submit',state.tasks[0],{note:'Готово'})
  assert.equal(state.tasks[0].status,'submitted')
  simulate(state,'revision',state.tasks[4],{note:'Исправить'})
  assert.equal(state.tasks[4].status,'revision')
  simulate(state,'submit',state.tasks[4],{note:'Готово'})
  simulate(state,'approve',state.tasks[4],{})
  assert.equal(state.tasks[4].status,'completed')
  assert.equal(state.user.balance,'2450')
  const dispute=state.tasks.at(-1)
  simulate(state,'resolve',dispute,{pay_amount:'900',note:'Частичная выплата'})
  assert.equal(dispute.refund,'300')
  assert.equal(dispute.paid,'900')
})

test('token approval is mined before requesting createTask',async t=>{
  const calls=[]
  const user={wallet_address:'0xabc'}
  const tx={from:'0xabc',chainId:31337,value:'0',gas:'52000',data:'0x1234'}
  const responses=[
    {chain:{chain_id:31337},contracts:{token:'0xtoken',escrow:'0xescrow'}},
    {steps:[{step:'approve',transaction:{...tx,to:'0xtoken'}}]},
    {},{transaction:{...tx,to:'0xescrow'}},{}
  ]
  globalThis.sessionStorage={}
  globalThis.window={ethereum:{isMetaMask:true,request:async({method,params})=>{
    if(method==='eth_accounts')return ['0xabc']
    if(method==='eth_chainId')return '0x7a69'
    assert.equal(method,'eth_sendTransaction')
    calls.push(params[0].to)
    return '0x'+'1'.repeat(64)
  }}}
  t.mock.method(globalThis,'fetch',async path=>{
    calls.push(path)
    return Response.json(responses.shift())
  })
  await transact(user,'tasks',{amount:'12'},()=>{})
  assert.deepEqual(calls,['/api/info','/api/tasks','0xtoken','/api/tasks/confirm','/api/tasks','0xescrow','/api/tasks/confirm'])
})

test('concurrent wallet connections share one permission request',async()=>{
  const {account}=await import('./public/api.js')
  const methods=[]
  globalThis.window={ethereum:{isMetaMask:true,request:async({method})=>{
    methods.push(method)
    return method==='eth_accounts'?[]:['0xABC']
  }}}
  assert.deepEqual(await Promise.all([account(),account()]),['0xabc','0xabc'])
  assert.deepEqual(methods,['eth_accounts','eth_requestAccounts'])
})

test('pending permission from another tab is recovered by reading the account',async()=>{
  const {account}=await import('./public/api.js')
  let reads=0,requests=0
  globalThis.window={ethereum:{isMetaMask:true,request:async({method})=>{
    if(method==='eth_accounts')return ++reads===1?[]:['0xABC']
    requests++
    throw Object.assign(Error('already pending'),{code:-32002})
  }}}
  assert.equal(await account(),'0xabc')
  assert.equal(requests,1)
})

test('rejecting permission clears the shared connection attempt',async()=>{
  const {account}=await import('./public/api.js')
  let rejected=false
  globalThis.window={ethereum:{isMetaMask:true,request:async({method})=>{
    if(method==='eth_accounts')return rejected?['0xDEF']:[]
    rejected=true
    throw Object.assign(Error('rejected'),{code:4001})
  }}}
  await assert.rejects(account(),{code:4001})
  assert.equal(await account(),'0xdef')
})

test('MetaMask is selected over a competing Opera wallet',async()=>{
  const {account,metaMask}=await import('./public/api.js')
  const opera={isMetaMask:true,isOpera:true,request:()=>assert.fail('wrong provider')}
  globalThis.window={ethereum:opera}
  assert.equal(metaMask(),undefined)
  opera.providers=[opera,{isMetaMask:true,request:async()=>['0xABC']}]
  assert.equal(await account(),'0xabc')
})

test('stalled permission can finish via accountsChanged',async()=>{
  const {account}=await import('./public/api.js')
  let handle
  const provider={
    on:(name,cb)=>{handle=cb},
    removeListener:()=>{handle=null},
    request:async({method})=>{
      if(method==='eth_accounts')return []
      queueMicrotask(()=>handle(['0xDEF']))
      return new Promise(()=>{})
    }
  }
  assert.equal(await account(provider),'0xdef')
  assert.equal(handle,null)
})

test('unresponsive provider times out and releases the form',async t=>{
  const {account}=await import('./public/api.js')
  t.mock.timers.enable({apis:['setTimeout']})
  const pending=account({request:()=>new Promise(()=>{})})
  t.mock.timers.tick(25001)
  await assert.rejects(pending,/25/)
  assert.equal(await account({request:async()=>['0xABC']}),'0xabc')
})

test('unknown Anvil network is added with a browser-accessible RPC',async()=>{
  const {ensureChain}=await import('./public/api.js')
  for(const automatic of [true,false]){
    let id='0x1',added=false
    await ensureChain(async(method,[arg]=[])=>{
      if(method==='eth_chainId')return id
      if(method==='wallet_switchEthereumChain'){
        if(!added)throw {code:-32603,data:{originalError:{code:4902}}}
        id=arg.chainId
        return
      }
      assert.equal(method,'wallet_addEthereumChain')
      assert.equal(arg.chainId,'0x7a69')
      assert.deepEqual(arg.rpcUrls,['http://127.0.0.1:8545'])
      added=true
      if(automatic)id=arg.chainId
    },'0x7a69',()=>{})
    assert.equal(id,'0x7a69')
  }
})

test('rejection or unrelated chain never triggers network addition',async()=>{
  const {ensureChain}=await import('./public/api.js')
  for(const [id,code] of [['0x7a69',4001],['0x2',4902]]){
    const calls=[]
    await assert.rejects(ensureChain(async method=>{
      calls.push(method)
      if(method==='eth_chainId')return '0x1'
      throw {code}
    },id,()=>{}),e=>e.code===code)
    assert.deepEqual(calls,['eth_chainId','wallet_switchEthereumChain'])
  }
})

test('faucet refuses other networks and clients',async t=>{
  const {fundLocal}=await import('./public/api.js')
  let id='0x1',client='anvil/v1.1.0'
  const methods=[]
  t.mock.method(globalThis,'fetch',async(url,{body})=>{
    const {method}=JSON.parse(body)
    methods.push(method)
    return Response.json({result:method==='eth_chainId'?id:client})
  })
  const address='0x'+'a'.repeat(40)
  await assert.rejects(fundLocal(address),/Anvil/)
  id='0x7a69'
  client='Other'
  await assert.rejects(fundLocal(address),/Anvil/)
  assert.ok(!methods.includes('eth_sendTransaction'))
})

test('local faucet sends ten test ETH to the selected address',async t=>{
  const {fundLocal}=await import('./public/api.js')
  const address='0x'+'b'.repeat(40)
  let amount='0x0'
  t.mock.method(globalThis,'fetch',async(url,{body})=>{
    assert.equal(url,'http://127.0.0.1:8545')
    const {method,params}=JSON.parse(body)
    if(method==='eth_sendTransaction'){
      assert.equal(params[0].to,address)
      amount=params[0].value
    }
    return Response.json({result:{eth_chainId:'0x7a69',web3_clientVersion:'anvil/v1',
      eth_accounts:['0x'+'a'.repeat(40)],eth_getBalance:amount,eth_sendTransaction:'0xabc',
      eth_getTransactionReceipt:{status:'0x1'}}[method]})
  })
  assert.equal(await fundLocal(address),'10')
})

test('reconnect requests account access only and checks the linked address',async()=>{
  const {reconnect}=await import('./public/api.js')
  let selected='0xABC'
  const provider={request:async({method,params})=>{
    if(method==='wallet_requestPermissions'){assert.deepEqual(params,[{eth_accounts:{}}]);return []}
    if(method==='eth_chainId')return '0x7a69'
    assert.equal(method,'eth_accounts')
    return [selected]
  }}
  await reconnect('0xabc',31337,provider)
  selected='0xdef'
  await assert.rejects(reconnect('0xabc',31337,provider),/Переподключить/)
})

test('unauthorized account is reported without sending a transaction',async()=>{
  const {reconnect}=await import('./public/api.js')
  let count=0
  await assert.rejects(reconnect('0xabc',31337,{request:async()=>{
    count++
    throw {code:4100}
  }}),/MetaMask не разрешил/)
  assert.equal(count,1)
})
