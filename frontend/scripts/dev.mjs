// Local HMR only. The production export is served directly by FastAPI.
import { createServer, request as upstream } from 'node:http'
import next from 'next'
const host = '127.0.0.1'
const port = Number(process.env.PORT || 3000)
const backend = Number(process.env.FDG_PORT || 8417)
if (backend === port) throw Error('开发端口不能与后端相同')
const app = next({ dev: true, webpack: true, hostname: host, port })
await app.prepare()
const handle = app.getRequestHandler()
const server = createServer((req, res) => {
  const authority = req.headers.host
  if (![host + ':' + port, 'localhost:' + port].includes(authority)) return res.writeHead(400).end()
  if (!req.url.startsWith('/api/') && !req.url.startsWith('/assets/')) return handle(req, res)
  const origin = req.headers.origin
  if (origin && origin !== 'http://' + authority) return res.writeHead(403).end()
  const headers = { ...req.headers, host: host + ':' + backend }
  if (origin) headers.origin = 'http://' + headers.host
  const proxy = upstream({ host, port: backend, path: req.url, method: req.method, headers }, (result) => {
    res.writeHead(result.statusCode, result.headers)
    result.pipe(res)
  })
  proxy.on('error', () => res.writeHead(502).end())
  req.pipe(proxy)
})
server.on('upgrade', app.getUpgradeHandler())
server.listen(port, host, () => console.log('FDG 开发环境 http://' + host + ':' + port))
