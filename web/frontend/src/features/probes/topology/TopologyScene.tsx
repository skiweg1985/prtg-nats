import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { CameraControls } from '@react-three/drei/core/CameraControls.js'
import { useEffect, useLayoutEffect, useMemo, useRef, type RefObject } from 'react'
import * as THREE from 'three'
import { TopologyGraph } from './TopologyGraph'
import type { Rate } from './traffic'
import type { TopologyNode } from './layout'

export type CameraAction = 'in' | 'out' | 'fit' | 'reset' | 'select' | 'focus'
export interface CameraRequest { action: CameraAction; id?: string }
/** The app's tokens as sRGB, which is all WebGL takes. */
export interface SceneColors {
  dark: boolean
  ground: string; card: string; inset: string; ink: string; line: string; rule: string
  accent: string; neutral: string
  /** Status tones for a filled, lit face. */
  fill: { healthy: string; degraded: string; unreachable: string }
}
export interface SceneProps {
  nodes: TopologyNode[]
  selected: string | null
  hover: string | null
  labels: RefObject<Map<string, HTMLButtonElement>>
  onSelect: (id: string, focus?: boolean) => void
  onHover: (id: string | null) => void
  command: CameraRequest
  rates?: Map<string, Rate>
  trace: { id: string; sequence: number } | null
  colors: SceneColors
  reduced: boolean
  visible: boolean
  onFailure: () => void
}

// A long lens flattens the graph towards a diagram.
const fov = 20

function Rig({ nodes, selected, hover, command, labels, reduced, onFailure }: SceneProps) {
  const controls = useRef<CameraControls>(null)
  const { size, gl, invalidate } = useThree()
  const last = useRef<CameraRequest | null>(null)
  const scratch = useMemo(() => new THREE.Vector3(), [])
  const extent = Math.max(4.5, ...nodes.map((n) => Math.hypot(n.position[0], n.position[2]) + (n.reach ?? 0)))
  // The two clusters lie side by side, so the graph is framed by its width.
  const distance = Math.max(extent * 1.3, (extent + 0.7) * 3.45 * size.height / size.width) * 1.734
  const homeDistance = useRef(distance)
  homeDistance.current = distance
  const currentNodes = useRef(nodes)
  currentNodes.current = nodes
  // Read when a command arrives. Pausing must not run the last one again.
  const still = useRef(reduced)
  still.current = reduced
  useEffect(() => {
    const canvas = gl.domElement
    canvas.addEventListener('webglcontextlost', onFailure)
    return () => canvas.removeEventListener('webglcontextlost', onFailure)
  }, [gl, onFailure])
  useEffect(() => {
    const c = controls.current
    if (!c) return
    const initial = last.current === null
    const repeated = command === last.current
    last.current = command
    const smooth = !still.current && !initial
    const d = homeDistance.current
    const n = currentNodes.current.find((entry) => entry.id === command.id)
    if (command.action === 'reset' || (initial && !n)) {
      void c.setLookAt(0, d * 0.74, d * 0.67, 0, 0.5, 0.2, smooth)
    } else if (command.action === 'fit') {
      void c.moveTo(0, 0.5, 0.2, smooth)
      void c.dollyTo(d, smooth)
    } else if (n && command.action === 'focus') {
      void c.moveTo(...n.position, smooth)
      void c.dollyTo(Math.max(5, d * 0.42), smooth)
    } else if (command.action === 'select') {
      // Selecting marks the node and its link and leaves the view alone: the
      // graph stays where the user has put it.
    } else if (!repeated) {
      void c.dolly(c.distance * (command.action === 'in' ? 0.22 : -0.25), smooth)
    }
    invalidate()
  }, [command, invalidate])
  // A canvas that changes its shape, as when the panel opens beside it, keeps
  // its framing: the camera backs off by as much as the home view does.
  const framed = useRef(distance)
  useEffect(() => {
    const c = controls.current
    if (c && framed.current !== distance) void c.dollyTo(c.distance * distance / framed.current, false)
    framed.current = distance
    invalidate()
  }, [distance, invalidate])

  // Place names in screen space; the chosen node and warnings get space first.
  const ordered = useMemo(() => {
    const priority = (n: TopologyNode) => n.id === selected || n.id === hover ? 0 : !n.probe ? 1 : n.probe.status !== 'healthy' ? 2 : 3
    return [...nodes].sort((a, b) => priority(a) - priority(b))
  }, [nodes, selected, hover])
  const priorProjection = useRef(new THREE.Matrix4())
  const projection = useMemo(() => new THREE.Matrix4(), [])
  const dirty = useRef(true)
  useLayoutEffect(() => { dirty.current = true }, [ordered, size])
  useFrame(({ camera }) => {
    projection.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse)
    if (!dirty.current && priorProjection.current.equals(projection)) return
    priorProjection.current.copy(projection)
    dirty.current = false
    const crowded = ordered.length > 12
    const zoom = distance / (controls.current?.distance ?? distance)
    const budget = Math.max(4, Math.floor(size.width / 80 * zoom))
    const scale = size.height / (2 * Math.tan(THREE.MathUtils.degToRad(fov / 2)))
    // Where every node is on screen, so a name can keep off the others.
    const bodies = ordered.map((n) => {
      const dist = scratch.set(...n.position).distanceTo(camera.position)
      scratch.project(camera)
      return { x: (scratch.x + 1) * size.width / 2, y: (1 - scratch.y) * size.height / 2, r: n.radius * scale / dist, depth: scratch.z, peer: !n.probe }
    })
    const names: { x: number; y: number; w: number }[] = []
    ordered.forEach((n, i) => {
      const el = labels.current.get(n.id)
      if (!el) return
      // In a large fleet a healthy probe is named on demand or once the view
      // is close enough; its colour already says it is fine.
      const quiet = crowded && zoom < 1.7 && n.probe?.status === 'healthy' && n.id !== selected && n.id !== hover
      if (quiet || (crowded && names.length >= budget)) {
        el.style.visibility = 'hidden'
        return
      }
      const { x, y, r, depth } = bodies[i]
      const w = el.offsetWidth
      const below = [x, y + r + 14], above = [x, y - r - 14], right = [x + r + w / 2 + 5, y], left = [x - r - w / 2 - 5, y]
      // A peer hangs over its links, so its name goes on top.
      const candidates = n.probe ? [below, above, right, left] : [above, right, left, below]
      const clear = ([cx, cy]: number[], peersOnly: boolean) => bodies.every((b, j) => j === i || (peersOnly && !b.peer) || Math.abs(b.x - cx) > b.r + w / 2 + 2 || Math.abs(b.y - cy) > b.r + 11)
      const free = candidates.filter(([cx, cy]) => depth > -1 && depth < 1 && cx > w / 2 + 3 && cx + w / 2 + 3 < size.width && cy > 12 && cy < size.height - 44
        && names.every((taken) => Math.abs(taken.x - cx) > (taken.w + w) / 2 + 5 || Math.abs(taken.y - cy) > 24))
      // Between dense rings no gap may be left. Then the name covers a probe
      // rather than go missing, but never a peer.
      const pos = free.find((c) => clear(c, false)) ?? free.find((c) => clear(c, true))
      el.style.visibility = pos ? 'visible' : 'hidden'
      if (pos) {
        el.style.transform = `translate(${pos[0]}px, ${pos[1]}px) translate(-50%, -50%)`
        names.push({ x: pos[0], y: pos[1], w })
      }
    })
  })
  return <CameraControls ref={controls} makeDefault minDistance={2.2} maxDistance={Math.max(45, distance * 2)} maxPolarAngle={Math.PI * 0.49} smoothTime={0.24} />
}

export default function TopologyScene(props: SceneProps) {
  const { colors } = props
  // Rendered on demand: the graph is still unless measured traffic, a status
  // change or the camera moves something, and those ask for their frames.
  return <Canvas camera={{ position: [0, 12, 11], fov, near: 0.1, far: 400 }} frameloop={props.visible ? 'demand' : 'never'} dpr={[1, 2]} gl={{ antialias: true, alpha: false }}>
    <color attach="background" args={[colors.ground]} />
    {/* On a white ground a deep shade reads as dirt, so the light theme fills
        the shaded side; on graphite the contrast gives the nodes their body. */}
    <hemisphereLight intensity={colors.dark ? 0.85 : 1.7} groundColor={colors.ground} />
    <directionalLight position={[-4, 9, 5]} intensity={colors.dark ? 2.1 : 1.45} />
    <TopologyGraph {...props} motion={props.visible && !props.reduced} />
    <Rig {...props} />
  </Canvas>
}
