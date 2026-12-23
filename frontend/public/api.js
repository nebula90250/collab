export function units(value, decimals=18){
  const str = String(value).trim().replace(',','.')
  const [whole,fraction=''] = str.split('.')
  if(!/^\d+(\.\d+)?$/.test(str)||fraction.length>decimals) throw Error('Проверьте сумму и количество знаков после запятой')
  return BigInt(whole+fraction.padEnd(decimals,'0'))
}

export function decimal(value, decimals=18){
  const base = 10n**BigInt(decimals)
  const fraction = String(value%base).padStart(decimals,'0').replace(/0+$/,'')
  return String(value/base)+(fraction?'.'+fraction:'')
}

export async function api(path,body){
  const response = await fetch('/api/'+path,{
    method:body?'POST':'GET',
    headers:{'Content-Type':'application/json','X-API-Token':sessionStorage.token||''},
    body:JSON.stringify(body)
  })
  const data = await response.json().catch(()=>({}))
  if(!response.ok) throw Error(data.error||data.detail?.[0]?.msg||'Ошибка сервера '+response.status)
  return data
}

export async function list(){
  const tasks=[]
  while(true){
    const page=await api('tasks?limit=200&offset='+tasks.length)
    tasks.push(...page)
    if(page.length<200) return tasks
  }
}

// Discover extensions separately when the browser also injects a wallet.
let announced
if(typeof window!=='undefined'){
  window.addEventListener('eip6963:announceProvider',({detail})=>{
    if(detail?.info?.rdns==='io.metamask' && typeof detail.provider?.request==='function'){
      announced=detail.provider
    }
  })
  window.dispatchEvent(new Event('eip6963:requestProvider'))
}

export function metaMask(){
  if(announced)return announced
  const root=window.ethereum
  const candidates=Array.isArray(root?.providers)?root.providers:[root]
  return candidates.find(p=>p?.isMetaMask&&!p.isOpera&&!p.isBraveWallet&&!p.isRabby&&typeof p.request==='function')
}

export function account(provider=metaMask()){
  if(!provider)return Promise.reject(Error('MetaMask не обнаружен на этой странице. Проверьте доступ расширения к сайту и обновите вкладку.'))
  if(connecting)return connecting
  connecting=new Promise((resolve,reject)=>{
    let stopped=false, polling=false
    const finish=(error,address)=>{
      if(stopped)return
      stopped=true
      clearTimeout(limit)
      clearInterval(check)
      provider.removeListener?.('accountsChanged',changed)
      if(error)reject(error)
      else resolve(address.toLowerCase())
    }
    const changed=addresses=>{if(addresses?.[0])finish(null,addresses[0])}
    const read=async()=>{
      if(polling||stopped)return
      polling=true
      try{changed(await provider.request({method:'eth_accounts'}))}
      catch{/* The extension may be locked. */}
      finally{polling=false}
    }
    const limit=setTimeout(()=>finish(Error('MetaMask не ответил за 25 секунд. Проверьте окно расширения через Alt + Tab. Если запроса нет, попробуйте другой браузер с MetaMask.')),25000)
    const check=setInterval(read,1000)
    provider.on?.('accountsChanged',changed)
    ;(async()=>{
      try{
        changed(await provider.request({method:'eth_accounts'}))
        if(stopped)return
        const accounts=await provider.request({method:'eth_requestAccounts'})
        if(!accounts?.length)throw Error('Выберите аккаунт в MetaMask')
        changed(accounts)
      }catch(error){
        if(Number(error.code)===-32002||/already pending/i.test(error.message))await read()
        else finish(error)
      }
    })()
  }).finally(()=>{connecting=null})
  return connecting
}
let connecting

const hex = n=>'0x'+BigInt(n).toString(16)
function walletClient(provider){
  return async(method,params=[])=>{
    try{return await provider.request({method,params})}
    catch(e){
      if(Number(e.code)===4100||Number(e.data?.originalError?.code)===4100||/not been authorized/i.test(e.message)){
        const stage=method==='eth_sendTransaction'?'отправку транзакции':'доступ к сети или аккаунту'
        throw Error('MetaMask не разрешил '+stage+'. Откройте «Кошелёк» и нажмите «Переподключить MetaMask».')
      }
      throw e
    }
  }
}

async function checkAddress(wallet,address){
  const accounts=await wallet('eth_accounts')
  if(accounts[0]?.toLowerCase()!==address.toLowerCase()){
    throw Error('В кошельке нажмите «Переподключить MetaMask» и выберите '+address.slice(0,7)+'…'+address.slice(-5))
  }
}

export async function reconnect(address,chainId,provider=metaMask()){
  if(!provider)throw Error('MetaMask не обнаружен')
  const wallet=walletClient(provider)
  await wallet('wallet_requestPermissions',[{eth_accounts:{}}])
  await ensureChain(wallet,hex(chainId),()=>{})
  await checkAddress(wallet,address)
}

export async function transact(user,path,body,progress){
  const provider=metaMask()
  const wallet=walletClient(provider)
  const from=await account(provider)
  if(from!==user.wallet_address.toLowerCase()) throw Error('Выберите в кошельке адрес '+user.wallet_address)
  const {chain,contracts}=await api('info')
  const chainId=hex(chain.chain_id)
  await ensureChain(wallet,chainId,progress)
  for(let step=0;step<2;step++){
    await checkAddress(wallet,from)
    const payload=await api(path,body)
    const approval=payload.steps?.[0]
    const tx=approval?.transaction||payload.transaction
    const token=approval||path==='tokens/buy'
    if(!tx||tx.from.toLowerCase()!==from||hex(tx.chainId)!==chainId||
      tx.to.toLowerCase()!==(token?contracts.token:contracts.escrow).toLowerCase()||
      BigInt(tx.value)!==(path==='tokens/buy'?units(body.eth_amount):0n)||
      await wallet('eth_chainId')!==chainId) throw Error('Проверьте сеть и параметры транзакции')
    progress(approval?'Разрешите списание COLLAB в кошельке':'Подтвердите операцию в кошельке')
    await checkAddress(wallet,from)
    const tx_hash=await wallet('eth_sendTransaction',[{from,to:tx.to,data:tx.data,value:hex(tx.value),gas:hex(tx.gas)}])
    progress('Ожидаем подтверждения в сети…')
    try{ await api('tasks/confirm',{tx_hash}) }
    catch(e){throw Error(e.message+' Проверьте транзакцию в кошельке перед повтором. '+tx_hash)}
    if(!approval) return
  }
  throw Error('Проверьте разрешение на списание токенов')
}

export async function ensureChain(wallet,chainId,progress){
  const active=async()=>hex(await wallet('eth_chainId'))===chainId
  if(await active())return
  const switchChain=()=>wallet('wallet_switchEthereumChain',[{chainId}])
  progress('Подтвердите смену сети в MetaMask')
  try{
    await switchChain()
  }catch(error){
    const cause=error.data?.originalError
    const unknown=[error,cause].some(e=>Number(e?.code)===4902||/unrecognized chain id/i.test(e?.message))
    if(!unknown||chainId!=='0x7a69'||Number(error.code)===4001)throw error
    progress('Разрешите добавить локальную сеть Collab Anvil в MetaMask')
    await wallet('wallet_addEthereumChain',[{
      chainId,
      chainName:'Collab Anvil',
      rpcUrls:['http://127.0.0.1:8545'],
      nativeCurrency:{name:'Ether',symbol:'ETH',decimals:18}
    }])
    if(!await active()){
      progress('Переключитесь на Collab Anvil в MetaMask')
      await switchChain()
    }
  }
  if(!await active())throw Error('Сеть не переключилась. Выберите нужную сеть в MetaMask и повторите действие.')
}

async function localRpc(method,params=[]){
  const response=await fetch('http://127.0.0.1:8545',{
    method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({jsonrpc:'2.0',id:1,method,params}),
    signal:AbortSignal.timeout(5000)
  })
  const {result,error}=await response.json()
  if(error||result==null)throw Error(error?.message||'Нет ответа от Anvil')
  return result
}

export async function localBalance(address){
  if(!/^0x[0-9a-f]{40}$/i.test(address)||BigInt(address)===0n)throw Error('Неверный адрес')
  const [id,client]=await Promise.all([localRpc('eth_chainId'),localRpc('web3_clientVersion')])
  if(id!=='0x7a69'||!/^anvil\//i.test(client))throw Error('Доступно только для локального Anvil 31337')
  return decimal(BigInt(await localRpc('eth_getBalance',[address,'latest'])))
}

// Only call the loopback development node. Never send this request to a wallet.
export async function fundLocal(address){
  await localBalance(address)
  const accounts=await localRpc('eth_accounts')
  const from=accounts.find(a=>a.toLowerCase()!==address.toLowerCase())
  if(!from)throw Error('Нет тестового отправителя Anvil')
  const hash=await localRpc('eth_sendTransaction',[{from,to:address,value:hex(units('10')),gas:'0x5208'}])
  const receipt=await localRpc('eth_getTransactionReceipt',[hash])
  if(receipt.status!=='0x1')throw Error('Пополнение не подтверждено. Проверьте баланс.')
  return localBalance(address)
}
