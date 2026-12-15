import { useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import { useFrame, useThree } from '@react-three/fiber'
import { Line } from '@react-three/drei/core/Line.js'
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js'
import * as THREE from 'three'
import type { ProbeStatus, ProbeSummary } from '@/api/types'
import { clusterRings, ringGap, ringRadius, type Point, type TopologyNode } from './layout'
import type { SceneColors, SceneProps } from './TopologyScene'
import type { Rate } from './traffic'

// A node-link graph and nothing more. Probes lie on the ground around the
// peer they talk to and the two peers hang above them, so the links of an
// outer ring pass over the inner rings instead of through their nodes. That
// is all the third dimension is used for.

const hubSize = 0.44

type Props = Pick<SceneProps, 'nodes' | 'selected' | 'hover' | 'rates' | 'trace' | 'colors' | 'onSelect' | 'onHover'> & { motion: boolean }

/** Slightly larger with more sensors, on a log scale so 3 and 300 both stay
 * readable. */
const probeRadius = (p: ProbeSummary) => Math.min(0.36, 0.2 + 0.022 * Math.log2(1 + p.sensor_count))

function mix(a: string, b: string, t: number) {
  return `#${new THREE.Color(a).lerp(new THREE.Color(b), t).getHexString()}`
}

/** The status as the list reports it. An observation that is out of date
 * keeps its status and turns pale: cached is shown as cached. */
function tone(p: ProbeSummary, c: SceneColors) {
  const status: ProbeStatus = p.status
  const full = status === 'pending' ? c.neutral : status === 'enrolled' ? c.accent : c.fill[status]
  return p.stale ? mix(full, c.ground, 0.55) : full
}

/** A hull pushed out in screen space: the contour keeps one width in pixels
 * at any zoom, like a hairline in the interface. */
function useScreenContour(color: string, pixels: number) {
  const size = useThree((s) => s.size)
  const pixel = useMemo(() => ({ value: new THREE.Vector2() }), [])
  useEffect(() => { pixel.value.set(2 * pixels / size.width, 2 * pixels / size.height) }, [pixel, pixels, size])
  const material = useMemo(() => {
    const m = new THREE.MeshBasicMaterial({ color, side: THREE.BackSide })
    m.onBeforeCompile = (shader) => {
      shader.uniforms.uPixel = pixel
      shader.vertexShader = 'uniform vec2 uPixel;\n' + shader.vertexShader.replace('#include <project_vertex>', `#include <project_vertex>
        vec4 edge = projectionMatrix * vec4(normalize(normalMatrix * normal), 0.0);
        if (length(edge.xy) > 1e-5) gl_Position.xy += normalize(edge.xy) * uPixel * gl_Position.w;`)
    }
    return m
  }, [color, pixel])
  useEffect(() => () => material.dispose(), [material])
  return material
}

// Lit, but not tone mapped: the lit side of a node shows its tone as the
// rest of the interface does.
const matte = { roughness: 0.62, metalness: 0, toneMapped: false }

/** A soft dot under every node. It is what puts the graph on a ground. */
function Shadows({ nodes, dark }: { nodes: TopologyNode[]; dark: boolean }) {
  const texture = useMemo(() => {
    const size = 64, data = new Uint8Array(size * size * 4)
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
      const fade = Math.max(0, 1 - Math.hypot((x + 0.5) / size * 2 - 1, (y + 0.5) / size * 2 - 1))
      data[(y * size + x) * 4 + 3] = fade * fade * 255
    }
    const t = new THREE.DataTexture(data, size, size)
    t.magFilter = t.minFilter = THREE.LinearFilter
    t.needsUpdate = true
    return t
  }, [])
  useEffect(() => () => texture.dispose(), [texture])
  const mesh = useRef<THREE.InstancedMesh>(null)
  useLayoutEffect(() => {
    if (!mesh.current) return
    const o = new THREE.Object3D()
    o.rotation.x = -Math.PI / 2
    nodes.forEach((n, i) => {
      o.position.set(n.position[0], 0.003, n.position[2])
      o.scale.setScalar(n.probe ? probeRadius(n.probe) * 4.2 : 1.9)
      o.updateMatrix()
      mesh.current!.setMatrixAt(i, o.matrix)
    })
    mesh.current.instanceMatrix.needsUpdate = true
    mesh.current.computeBoundingSphere()
  }, [nodes])
  return <instancedMesh key={nodes.length} ref={mesh} args={[undefined, undefined, nodes.length]} raycast={() => null}>
    <planeGeometry /><meshBasicMaterial map={texture} transparent opacity={dark ? 0.6 : 0.2} depthWrite={false} toneMapped={false} />
  </instancedMesh>
}

/** All probes in two instanced draws: the ball in its status colour and its
 * hairline. */
function Probes({ nodes, colors, contour, ball, onSelect, onHover }: Props & { contour: THREE.Material; ball: THREE.BufferGeometry }) {
  const probes = useMemo(() => nodes.filter((n) => n.probe), [nodes])
  const bodies = useRef<THREE.InstancedMesh>(null)
  const edges = useRef<THREE.InstancedMesh>(null)
  useLayoutEffect(() => {
    const o = new THREE.Object3D(), c = new THREE.Color()
    probes.forEach((n, i) => {
      o.position.set(...n.position); o.scale.setScalar(probeRadius(n.probe!)); o.updateMatrix()
      bodies.current?.setMatrixAt(i, o.matrix)
      edges.current?.setMatrixAt(i, o.matrix)
      bodies.current?.setColorAt(i, c.set(tone(n.probe!, colors)))
    })
    for (const m of [bodies.current, edges.current]) {
      if (!m) continue
      m.instanceMatrix.needsUpdate = true
      if (m.instanceColor) m.instanceColor.needsUpdate = true
      m.computeBoundingSphere()
    }
  }, [probes, colors])
  return <>
    <instancedMesh key={`b${probes.length}`} ref={bodies} args={[ball, undefined, probes.length]}
      onPointerMove={(e) => { e.stopPropagation(); if (e.instanceId !== undefined) onHover(probes[e.instanceId].id) }}
      onPointerOut={() => onHover(null)}
      onClick={(e) => { e.stopPropagation(); if (e.delta < 4 && e.instanceId !== undefined) onSelect(probes[e.instanceId].id) }}
      onDoubleClick={(e) => { e.stopPropagation(); if (e.instanceId !== undefined) onSelect(probes[e.instanceId].id, true) }}>
      <meshStandardMaterial {...matte} />
    </instancedMesh>
    <instancedMesh key={`o${probes.length}`} ref={edges} args={[ball, contour, probes.length]} raycast={() => null} />
    {probes.map((n) => <Ripple key={n.id} node={n} color={tone(n.probe!, colors)} />)}
  </>
}

/** A status or link change sends one ring across the ground, then rests. */
function Ripple({ node, color }: { node: TopologyNode; color: string }) {
  const ring = useRef<THREE.Mesh>(null)
  const material = useRef<THREE.MeshBasicMaterial>(null)
  const signature = `${node.probe!.status}/${node.edge}`
  const previous = useRef(signature)
  const changedAt = useRef(-Infinity)
  useLayoutEffect(() => {
    if (signature !== previous.current) changedAt.current = performance.now()
    previous.current = signature
  }, [signature])
  useFrame(({ invalidate }) => {
    if (!ring.current || !material.current) return
    const age = (performance.now() - changedAt.current) / 1500
    ring.current.visible = age < 1
    if (age < 1) { ring.current.scale.setScalar(1 + age * 1.6); material.current.opacity = 1 - age; invalidate() }
  })
  return <mesh ref={ring} visible={false} position={[node.position[0], 0.01, node.position[2]]} rotation-x={-Math.PI / 2}>
    <ringGeometry args={[0.44, 0.47, 64]} /><meshBasicMaterial ref={material} color={color} transparent depthWrite={false} toneMapped={false} />
  </mesh>
}

function Hub({ node, geometry, color, contour, colors, onSelect, onHover }: {
  node: TopologyNode; geometry: THREE.BufferGeometry; color: string; contour: THREE.Material; colors: SceneColors
  onSelect: Props['onSelect']; onHover: Props['onHover']
}) {
  const [x, y, z] = node.position
  // Each ring is drawn as far as it has seats: open at the back.
  const rings = useMemo(() => clusterRings(node.reach ?? 0).flatMap((ring) => {
    const r = ringRadius(ring), from = -Math.PI / 2 + ringGap(ring), sweep = 2 * Math.PI - 2 * ringGap(ring)
    const at = (i: number): Point => [x + Math.cos(from + sweep * i / 96) * r, 0.002, z + Math.sin(from + sweep * i / 96) * r]
    return Array.from({ length: 96 }, (_, i) => [at(i), at(i + 1)]).flat()
  }), [node.reach, x, z])
  return <>
    {rings.length > 0 && <Line segments points={rings} color={colors.rule} lineWidth={1} transparent opacity={0.5} depthWrite={false} />}
    <Line points={[[x, 0, z], [x, y, z]]} color={colors.rule} lineWidth={1} />
    <group position={node.position} onPointerOver={(e) => { e.stopPropagation(); onHover(node.id) }} onPointerOut={() => onHover(null)}
      onClick={(e) => { e.stopPropagation(); if (e.delta < 4) onSelect(node.id) }} onDoubleClick={() => onSelect(node.id, true)}>
      <mesh geometry={geometry}><meshStandardMaterial color={color} {...matte} /></mesh>
      <mesh geometry={geometry} material={contour} raycast={() => null} />
    </group>
  </>
}

type Link = { node: TopologyNode; curve: THREE.LineCurve3 }

/** Straight from the surface of the probe into the body of its peer. */
function edge(node: TopologyNode, hub: TopologyNode) {
  const from = new THREE.Vector3(...node.position), to = new THREE.Vector3(...hub.position)
  const dir = to.clone().sub(from).normalize()
  return new THREE.LineCurve3(from.addScaledVector(dir, probeRadius(node.probe!)), to.addScaledVector(dir, -hubSize * 0.7))
}

const span = (curve: THREE.Curve<THREE.Vector3>, a: number, b: number) => [curve.getPoint(a), curve.getPoint(b)]

function Links({ links, active, colors }: { links: Link[]; active: string | null; colors: SceneColors }) {
  const isLit = (n: TopologyNode) => n.id === active || n.target === active
  const merged = useMemo(() => {
    const rest: THREE.Vector3[] = [], lit: THREE.Vector3[] = []
    for (const { node, curve } of links) {
      if (node.edge === 'connected') (node.id === active || node.target === active ? lit : rest).push(curve.v1, curve.v2)
    }
    return { rest, lit }
  }, [links, active])
  const single = links.some(({ node }) => node.id === active)
  return <>
    {merged.rest.length > 0 && <Line segments points={merged.rest} color={colors.line} lineWidth={1.2} transparent opacity={active ? 0.25 : links.length > 60 ? 0.5 : 0.85} depthWrite={false} />}
    {merged.lit.length > 0 && <Line segments points={merged.lit} color={colors.accent} lineWidth={single ? 2.6 : 1.5} />}
    {links.filter(({ node }) => node.edge !== 'connected').map(({ node, curve }) => {
      const broken = node.edge === 'disconnected'
      const style = { dashed: true, dashSize: broken ? 0.16 : 0.09, gapSize: broken ? 0.11 : 0.1, color: broken ? colors.fill.unreachable : colors.neutral, lineWidth: isLit(node) ? 2.4 : broken ? 1.7 : 1.1, transparent: true, opacity: active && !isLit(node) ? 0.35 : 1 }
      // A confirmed break shows as a gap; an unverified link stays whole but
      // dashed, because nothing says it is down.
      return <group key={node.id}>
        {broken ? <>
          <Line points={span(curve, 0, 0.42)} {...style} /><Line points={span(curve, 0.58, 1)} {...style} />
          {[0.42, 0.58].map((u) => <mesh key={u} position={curve.getPoint(u)}><sphereGeometry args={[0.055, 16, 12]} /><meshBasicMaterial color={style.color} toneMapped={false} /></mesh>)}
        </> : <Line points={span(curve, 0, 1)} {...style} />}
      </group>
    })}
  </>
}

/** Dots ride on measured message rates only: blue towards NATS, neutral back.
 * Direct Core links have no counters, so nothing moves on them. */
function Flow({ links, rates, motion, colors }: { links: Link[]; rates?: Map<string, Rate>; motion: boolean; colors: SceneColors }) {
  const mesh = useRef<THREE.InstancedMesh>(null)
  const riders = useMemo(() => {
    const list: { curve: THREE.Curve<THREE.Vector3>; out: boolean; offset: number; speed: number }[] = []
    for (const { node, curve } of links) {
      if (node.edge !== 'connected' || node.target !== 'nats') continue
      const rate = rates?.get(node.probe!.nats_username)
      if (!rate) continue
      const phase = [...node.id].reduce((v, c) => (v * 31 + c.charCodeAt(0)) % 997, 0) / 997
      const length = curve.getLength()
      for (const [out, value] of [[true, rate.tx], [false, rate.rx]] as const) {
        const n = value > 0 ? Math.min(3, Math.ceil(Math.log2(1 + value))) : 0
        for (let i = 0; i < n; i++) list.push({ curve, out, offset: (phase + i / n + (out ? 0 : 0.5 / n)) % 1, speed: (0.5 + Math.min(0.45, n * 0.11)) / length })
      }
    }
    return list
  }, [links, rates])
  const scratch = useMemo(() => ({ o: new THREE.Object3D(), c: new THREE.Color() }), [])
  const clock = useRef(0)
  useLayoutEffect(() => {
    if (!mesh.current) return
    riders.forEach((r, i) => mesh.current!.setColorAt(i, scratch.c.set(r.out ? colors.accent : colors.line)))
    if (mesh.current.instanceColor) mesh.current.instanceColor.needsUpdate = true
  }, [riders, scratch, colors])
  useFrame(({ invalidate }, dt) => {
    if (!mesh.current || !riders.length) return
    if (motion) { clock.current += Math.min(dt, 0.08); invalidate() }
    riders.forEach((r, i) => {
      const raw = (r.offset + clock.current * r.speed) % 1
      r.curve.getPoint(r.out ? raw : 1 - raw, scratch.o.position)
      scratch.o.updateMatrix()
      mesh.current!.setMatrixAt(i, scratch.o.matrix)
    })
    mesh.current.instanceMatrix.needsUpdate = true
  })
  if (!riders.length) return null
  return <instancedMesh key={riders.length} ref={mesh} args={[undefined, undefined, riders.length]} frustumCulled={false}>
    <sphereGeometry args={[0.05, 14, 10]} /><meshBasicMaterial toneMapped={false} />
  </instancedMesh>
}

/** One marker travels the selected link once, in the tone of the link: it
 * stops at a break and stays grey where nothing confirms the connection. */
function Tracer({ link, motion, color }: { link: Link; motion: boolean; color: string }) {
  const ref = useRef<THREE.Mesh>(null)
  const born = useRef(performance.now())
  const stop = link.node.edge === 'disconnected' ? 0.42 : 1
  useFrame(({ invalidate }) => {
    if (!ref.current) return
    const age = (performance.now() - born.current) / 2000
    ref.current.visible = age < 1.6
    link.curve.getPoint(motion ? Math.min(stop, age * stop) : stop, ref.current.position)
    if (age < 1.6) invalidate()
  })
  return <mesh ref={ref}><sphereGeometry args={[0.095, 20, 14]} /><meshBasicMaterial color={color} toneMapped={false} /></mesh>
}

export function TopologyGraph(props: Props) {
  const { nodes, hover, selected, rates, motion, trace, colors } = props
  const active = hover ?? selected
  const contour = useScreenContour(colors.dark ? mix(colors.ground, '#000000', 0.35) : mix(colors.line, colors.ink, 0.4), 1.2)
  const halo = useScreenContour(colors.accent, 3.4)
  // NATS is a ball, the Core a block: told apart by outline alone.
  const shapes = useMemo(() => ({
    ball: new THREE.SphereGeometry(1, 36, 24),
    nats: new THREE.SphereGeometry(hubSize, 48, 32),
    core: new RoundedBoxGeometry(hubSize * 1.65, hubSize * 1.65, hubSize * 1.65, 5, 0.13),
  }), [])
  useEffect(() => () => { for (const g of Object.values(shapes)) g.dispose() }, [shapes])
  // Neither peer reports a state of its own, so both stay neutral.
  const hubTone = colors.dark ? mix(colors.ink, colors.inset, 0.42) : mix(colors.ink, colors.card, 0.28)
  const hubs = useMemo(() => nodes.filter((n) => !n.probe), [nodes])
  const links = useMemo(() => nodes.flatMap((node) => {
    const hub = node.probe && hubs.find((h) => h.id === node.target)
    return hub ? [{ node, curve: edge(node, hub) }] : []
  }), [nodes, hubs])
  const traced = trace && links.find(({ node }) => node.id === trace.id)
  const nats = hubs.find((h) => h.id === 'nats'), core = hubs.find((h) => h.id === 'core')
  // The Core's own subscription to NATS. No state or counter exists for it,
  // so it is drawn like any other unverified link.
  const trunk = useMemo(() => {
    if (!nats || !core || !links.some(({ node }) => node.target === 'nats')) return null
    const a = new THREE.Vector3(...nats.position), b = new THREE.Vector3(...core.position)
    const dir = b.clone().sub(a).normalize()
    return [a.addScaledVector(dir, hubSize * 0.7), b.addScaledVector(dir, -hubSize * 0.7)]
  }, [nats, core, links])
  const peer = active && nodes.find((n) => n.id === active)?.target
  return <>
    <Shadows nodes={nodes} dark={colors.dark} />
    {hubs.map((hub) => <Hub key={hub.id} node={hub} geometry={hub.id === 'nats' ? shapes.nats : shapes.core} color={hubTone} contour={contour} colors={colors} onSelect={props.onSelect} onHover={props.onHover} />)}
    <Probes {...props} contour={contour} ball={shapes.ball} />
    {trunk && <Line points={trunk} dashed dashSize={0.16} gapSize={0.11} color={colors.line} lineWidth={1.6} />}
    <Links links={links} active={active} colors={colors} />
    <Flow links={links} rates={rates} motion={motion} colors={colors} />
    {traced && <Tracer key={trace.sequence} link={traced} motion={motion}
      color={traced.node.edge === 'connected' ? colors.accent : traced.node.edge === 'disconnected' ? colors.fill.unreachable : colors.neutral} />}
    {nodes.filter((n) => n.id === active || n.id === peer).map((n) => <mesh key={n.id} position={n.position} scale={n.probe ? probeRadius(n.probe) : 1}
      geometry={n.probe ? shapes.ball : n.id === 'nats' ? shapes.nats : shapes.core} material={halo} raycast={() => null} />)}
  </>
}
