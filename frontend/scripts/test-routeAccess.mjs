import assert from 'node:assert/strict'
import {
  resolvePostLoginTarget,
  resolveRootTarget,
  TOPOLOGY_INTEGRATION_PATH,
} from '../src/utils/routeAccess.js'

const routes = new Map([
  ['/business-tasks', { name: 'BusinessTasksHub', fullPath: '/business-tasks' }],
  ['/intent-chat', { name: 'IntentChat', fullPath: '/intent-chat' }],
  ['/login', { name: 'Login', fullPath: '/login' }],
])
const router = {
  resolve: (target) => routes.get(target) || { name: undefined, fullPath: target },
}

assert.equal(
  resolvePostLoginTarget(router, '/topo/', 'admin'),
  TOPOLOGY_INTEGRATION_PATH,
)
assert.equal(
  resolvePostLoginTarget(router, '/topo?view=live', 'admin'),
  TOPOLOGY_INTEGRATION_PATH,
)
assert.equal(resolvePostLoginTarget(router, null, 'admin'), TOPOLOGY_INTEGRATION_PATH)
assert.equal(resolvePostLoginTarget(router, '/topo/', 'user'), '/intent-chat')
assert.equal(resolvePostLoginTarget(router, '//evil.example/topo/', 'admin'), '/business-tasks')
assert.equal(resolvePostLoginTarget(router, 'https://evil.example/topo/', 'admin'), '/business-tasks')
assert.equal(resolvePostLoginTarget(router, '/login', 'admin'), '/business-tasks')
assert.equal(resolvePostLoginTarget(router, '/intent-chat', 'admin'), '/business-tasks')

assert.equal(
  resolveRootTarget({
    isAuthenticated: true,
    role: 'admin',
    lastRoute: '/business-tasks',
  }),
  TOPOLOGY_INTEGRATION_PATH,
)
assert.equal(
  resolveRootTarget({
    isAuthenticated: true,
    role: 'user',
    lastRoute: '/my-orders',
  }),
  '/my-orders',
)
assert.equal(resolveRootTarget({ isAuthenticated: false, role: '', lastRoute: null }), '/login')

console.log('route access integration checks passed')
