// Read-only synthetic API for the topology preview. This middleware runs only
// in this loopback Vite server; unknown API routes never reach a real backend.
import { createServer } from 'vite'

const sites = ['Berlin', 'Frankfurt', 'Köln', 'Hamburg', 'Leipzig']
const sensorNames = ['wlan-auth', 'internet-speed', 'iperf3']
const observed = new Date().toISOString()
const system = {
  site: { nats_endpoint: 'nats.example.test:23561', prtg_core_ip: '192.0.2.20', is_configured: true },
  nats: { available: true, healthy: true, version: '2.15.2', uptime: '24d 6h', connections: 4, slow_consumers: 0, server_name: 'demo-hub', jetstream: null },
  containers: [], certificates: [], runtime_missing: [], capabilities: { docker: false, runtime_state: 'initialised', dev_auth: false },
}
const principal = { user_id: 'topology-demo', display_name: 'Demo · Beispieldaten', username: 'demo', roles: ['viewer'], locale: 'de', permissions: ['system.read', 'probe.read', 'sensor_log.read', 'sensor.read', 'job.read', 'iperf.read', 'overlay.read', 'certificate.read', 'audit.read'], is_development: false, must_change_password: false }

function fixture(i) {
  const id = `site-${String(i + 1).padStart(3, '0')}`
  const direct = i % 4 === 0 || i % 4 === 3
  const offline = i > 5 && i % 19 === 0
  const pending = i > 5 && i % 23 === 0
  const stale = i > 5 && i % 33 === 0
  const warning = i % 11 === 3
  const name = sites[i] ?? `Standort ${i + 1}`
  const prtg = { source: 'api', state: pending ? 'pending_approval' : offline ? 'disconnected' : 'connected', last_attempt: 'ok', checked_at: observed, stale, object_id: String(2000 + i) }
  return { id, nats_username: id, display_name: name, probe_name: name, host: `192.0.2.${30 + i}`, package_version: direct ? '4.1.0-1' : '3.11.0-1',
    status: pending ? 'pending' : offline ? 'unreachable' : warning ? 'degraded' : 'healthy', stale, sensor_count: 3, deviation_count: Number(warning),
    prtg, nats_connection: direct ? 'not_used' : offline ? 'disconnected' : pending ? 'unknown' : 'connected', observed_at: observed,
    service: 'active', ca_state: 'ok', helper_version: 26, helper_outdated: false, prtg_registered: true, managed_over_tunnel: false }
}
const probes = Array.from({ length: 120 }, (_, i) => fixture(i))

function sensorHistory(probe) {
  const start = Date.parse(observed) - 86400000
  const buckets = Array.from({ length: 24 }, (_, i) => {
    const error = probe.deviation_count && i >= 16 && i <= 18 ? 2 : 0
    return { start: new Date(start + i * 3600000).toISOString(), ok: 12 - error, error, state: error ? 'outlier' : 'ok' }
  })
  const error = buckets.reduce((sum, b) => sum + b.error, 0)
  return { probe: probe.id, bucket_seconds: 3600, start: buckets[0].start, until: observed, retained_since: buckets[0].start, streams: [{ sensor: sensorNames[0], stream: 'demo', ssid: null, buckets, ok: 288 - error, error, success_rate: (288 - error) / 288 }] }
}

function response(url, fleet) {
  const path = url.pathname.slice('/api/v1'.length)
  if (path === '/auth/state') return { authenticated: true, setup_required: false, principal }
  if (path === '/system') return system
  if (path === '/system/capabilities') return system.capabilities
  if (path === '/overlay') return { enabled: false, endpoint: null, endpoint_host: null, port: 0, subnet: '', hub_address: '', hub_public_key: null, default_mode: 'off', interface_up: null, peers: [] }
  if (path === '/prtg/probe-names') return { state: 'ok', names: [] }
  if (path === '/probes') return fleet
  if (path === '/probes/traffic') {
    const elapsed = (Date.now() - Date.parse(observed)) / 1000
    return fleet.filter((p) => p.nats_connection === 'connected').map((p) => {
      const index = Number(p.id.slice(-3))
      return { account: p.nats_username, session: `fixture-${p.id}`, to_hub: Math.floor(elapsed * (index % 7 + 1)), from_hub: Math.floor(elapsed * (index % 3 + 0.4)) }
    })
  }
  if (['/sensors', '/jobs', '/certificates', '/iperf-endpoints', '/audit-events'].includes(path)) return []
  const p = fleet.find((p) => p.id === (url.searchParams.get('probe') ?? path.split('/')[2]))
  if (!p) return undefined
  if (path === '/sensor-logs/timeline') return sensorHistory(p)
  const hostname = `${p.id}.example.test`
  const sensors = sensorNames.map((name, i) => ({ name, status: !i && p.deviation_count ? 'outdated' : 'current', installed_version: '1', desired_version: '1', interfaces: [] }))
  if (path === `/probes/${p.id}`) return { summary: p, prtg: p.prtg, inventory: { ssh_host: p.host, ssh_port: 22, probe_name: p.probe_name, probe_id: p.id, assigned_sensors: sensorNames, known_iperf_endpoints: [] }, observed: { ...p, hostname, reachable: p.status !== 'unreachable' }, sensors, deviations: [], labels: {}, return_channel: null }
  if (path.endsWith('/prtg-name')) return { state: 'ok', name_in_prtg: p.probe_name, object_id: p.prtg.object_id, differs: false }
  if (path.endsWith('/wireless-interfaces')) return []
  if (path.endsWith('/status') && p.status !== 'unreachable') return {
    measured_at: observed,
    path: { kind: p.nats_connection === 'not_used' ? 'core' : 'nats', host: p.nats_connection === 'not_used' ? system.site.prtg_core_ip : 'nats.example.test', reachable: true, rtt_ms: 8 + Number(p.id.slice(-3)), overlay_mode: 'off', protocol: p.nats_connection === 'not_used' ? 'QUIC' : 'TLS' },
    system: { hostname, addresses: [p.host], uptime_seconds: 2102400, load: [0.12, 0.18, 0.15], cpus: 4, memory_total_kb: 4194304, memory_available_kb: 2883584 },
    service: { state: 'active', journal: [], core_session: p.nats_connection === 'not_used' ? 'up' : null, package_version: p.package_version },
  }
}

const server = await createServer({
  server: { host: '127.0.0.1', port: Number(process.env.PORT ?? 5483), strictPort: true },
  plugins: [{
    name: 'topology-demo',
    transformIndexHtml() {
      return [{ tag: 'script', injectTo: 'head-prepend', children: `if (!localStorage.getItem('prtg-nats-theme')) localStorage.setItem('prtg-nats-theme','dark'); if (!localStorage.getItem('prtg-nats-language')) localStorage.setItem('prtg-nats-language','de');` }]
    },
    configureServer(vite) {
      vite.middlewares.use((req, res, next) => {
        const url = new URL(req.url, 'http://localhost')
        if (!url.pathname.startsWith('/api/')) return next()
        const params = new URL(req.headers.referer ?? 'http://localhost').searchParams
        const size = Number(params.get('fleet'))
        const count = [20, 50, 100, 120].includes(size) ? size : 5
        const fleet = probes.slice(0, count)
        const phase = Math.floor((Date.now() - Date.parse(observed)) / 1000) % 40
        if (params.get('scenario') === 'outage' && phase >= 18) {
          fleet[1] = { ...fleet[1], status: 'unreachable', nats_connection: 'disconnected', prtg: { ...fleet[1].prtg, state: 'disconnected' } }
        }
        const data = req.method === 'GET' ? response(url, fleet) : undefined
        const offline = fleet.some((p) => p.status === 'unreachable' && url.pathname === `/api/v1/probes/${p.id}/status`)
        if (offline) {
          res.writeHead(502, { 'Content-Type': 'application/json' })
          res.end(JSON.stringify({ error: { code: 'probe.unreachable', message_key: 'errors.probe.unreachable', params: {}, retryable: true } }))
          return
        }
        res.writeHead(data === undefined ? 404 : 200, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify(data ?? {}))
      })
    },
  }],
})
await server.listen()
server.printUrls()
