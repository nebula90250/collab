import {createServer} from 'node:http'
import {readFile} from 'node:fs/promises'
import {extname} from 'node:path'

const port = Number(process.env.PORT || 5173)
const host = process.env.COLLAB_HOST || '127.0.0.1'
const backend = new URL(process.env.API_URL || 'http://127.0.0.1:8000')
const types = {'.html':'text/html','.js':'text/javascript','.css':'text/css','.jpg':'image/jpeg','.svg':'image/svg+xml'}
createServer(async (req,res)=>{
  try {
    const {pathname,search} = new URL(req.url,'http://localhost')
    if(pathname.startsWith('/api/')){
      const headers = {'Content-Type':'application/json','X-API-Token':req.headers['x-api-token'] || ''}
      const result = await fetch(backend.origin+pathname+search,{
        method:req.method, headers, body:req.method==='POST'?req:undefined, duplex:'half', redirect:'error'
      })
      res.writeHead(result.status,{'Content-Type':'application/json','Cache-Control':'no-store'})
      return res.end(await result.text())
    }
    const file = pathname==='/'?'/index.html':pathname
    if(!/^\/[\w.-]+$/.test(file)||!types[extname(file)]) return res.writeHead(404).end()
    const content = await readFile(new URL('./public'+file,import.meta.url))
    res.writeHead(200,{'Content-Type':types[extname(file)],'X-Content-Type-Options':'nosniff'})
    res.end(content)
  } catch(e) {
    if(e.code==='ENOENT') return res.writeHead(404).end()
    res.writeHead(502,{'Content-Type':'application/json'}).end(JSON.stringify({error:'Нет связи с API. Проверьте запуск бэкенда.'}))
  }
}).listen(port,host,()=>console.log('Collab http://127.0.0.1:'+port))
