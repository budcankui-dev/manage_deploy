export const ADMIN_ROUTE_NAMES = new Set([
  'Nodes',
  'Templates',
  'TemplateNew',
  'TemplateDetail',
  'DevInstances',
  'InstanceDetail',
  'BusinessTasksHub',
  'AdminConsole',
  'Users',
  'Benchmark',
  'IntentEvaluation',
  'SystemSettings',
])

export const USER_ROUTE_NAMES = new Set([
  'IntentChat',
  'MyOrders',
])

export const TOPOLOGY_INTEGRATION_PATH = '/topo/'

export function homePathForRole(role) {
  return role === 'admin' ? '/business-tasks' : '/intent-chat'
}

export function resolveRootTarget({ isAuthenticated, role, lastRoute }) {
  if (!isAuthenticated) return '/login'
  if (role === 'admin') return TOPOLOGY_INTEGRATION_PATH
  return lastRoute || homePathForRole(role)
}

function isTopologyIntegrationTarget(target) {
  if (typeof target !== 'string' || !target.startsWith('/') || target.startsWith('//')) {
    return false
  }

  try {
    const parsed = new URL(target, 'https://manage-deploy.local')
    return parsed.origin === 'https://manage-deploy.local'
      && (parsed.pathname === '/topo' || parsed.pathname === TOPOLOGY_INTEGRATION_PATH)
  } catch {
    return false
  }
}

export function resolvePostLoginTarget(router, rawRedirect, role) {
  const homePath = homePathForRole(role)
  const redirect = Array.isArray(rawRedirect) ? rawRedirect[0] : rawRedirect
  const target = redirect || (role === 'admin' ? TOPOLOGY_INTEGRATION_PATH : getLastRoute(role))
  if (!target || typeof target !== 'string') return homePath

  if (role === 'admin' && isTopologyIntegrationTarget(target)) {
    return TOPOLOGY_INTEGRATION_PATH
  }

  const resolved = router.resolve(target)
  if (!resolved.name || resolved.name === 'Login' || resolved.name === 'Register') {
    return homePath
  }

  if (role === 'admin' && USER_ROUTE_NAMES.has(resolved.name)) {
    return homePath
  }

  if (role !== 'admin' && ADMIN_ROUTE_NAMES.has(resolved.name)) {
    return homePath
  }

  return resolved.fullPath || homePath
}
import { getLastRoute } from './sessionState.js'
