import axios from 'axios'
import { ElMessage } from 'element-plus'
import { handleAuthExpired } from '@/utils/authExpired'
import { extractErrorMessage } from '@/utils/errorMessage'

const api = axios.create({
  baseURL: '/api',
  timeout: 30000,
  headers: {
    'Content-Type': 'application/json'
  }
})

const LONG_RUNNING_TIMEOUT = 180000
const BENCHMARK_FLOW_TIMEOUT = 600000

function withTimeout(ms) {
  return { timeout: ms }
}

function safeLocalStorage() {
  try {
    return window.localStorage
  } catch {
    return null
  }
}

function isAuthEndpoint(url = '') {
  return [
    '/auth/login',
    '/auth/register',
    '/auth/bootstrap',
  ].some((path) => url.includes(path))
}

api.interceptors.request.use(config => {
  const token = safeLocalStorage()?.getItem('access_token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

api.interceptors.response.use(
  response => response,
  error => {
    if (error.response?.status === 401 && !isAuthEndpoint(error.config?.url) && !error.config?.skipAuthExpired) {
      handleAuthExpired()
      error.__authExpired = true
      if (!error.response.data || typeof error.response.data !== 'object') {
        error.response.data = { detail: '登录已过期，请重新登录' }
      } else {
        error.response.data.detail = '登录已过期，请重新登录'
      }
      return Promise.reject(error)
    }
    if (error.config?.silentError) {
      return Promise.reject(error)
    }
    if (error.__authExpired) {
      return Promise.reject(error)
    }
    const message = error.response?.status === 401
      ? '登录失败，请检查用户名或密码'
      : extractErrorMessage(error, '请求失败')
    ElMessage.error(message)
    return Promise.reject(error)
  }
)

export const nodesApi = {
  list: (params = {}) => api.get('/nodes', { params }),
  get: (id) => api.get(`/nodes/${id}`),
  create: (data) => api.post('/nodes', data),
  update: (id, data) => api.put(`/nodes/${id}`, data),
  delete: (id) => api.delete(`/nodes/${id}`),
  syncResources: (id) => api.post(`/nodes/${id}/sync-resources`),
  listOrphans: (id) => api.get(`/nodes/${id}/orphans`),
  cleanupOrphans: (id, containerNames = []) => api.post(`/nodes/${id}/orphans/cleanup`, { container_names: containerNames })
}

export const templatesApi = {
  list: () => api.get('/templates'),
  get: (id) => api.get(`/templates/${id}`),
  create: (data) => api.post('/templates', data),
  update: (id, data) => api.put(`/templates/${id}`, data),
  delete: (id, config = {}) => api.delete(`/templates/${id}`, config)
}

export const instancesApi = {
  list: (params = {}) => api.get('/instances', { params }),
  get: (id) => api.get(`/instances/${id}`),
  preflight: (data) => api.post('/instances/preflight', data),
  create: (data) => api.post('/instances', data),
  update: (id, data) => api.put(`/instances/${id}`, data),
  delete: (id) => api.delete(`/instances/${id}`, withTimeout(LONG_RUNNING_TIMEOUT)),
  start: (id) => api.post(`/instances/${id}/start`, null, withTimeout(LONG_RUNNING_TIMEOUT)),
  stop: (id) => api.post(`/instances/${id}/stop`, null, withTimeout(LONG_RUNNING_TIMEOUT)),
  restart: (id) => api.post(`/instances/${id}/restart`, null, withTimeout(LONG_RUNNING_TIMEOUT)),
  schedule: (id, data) => api.put(`/instances/${id}/schedule`, data),
  getEvents: (id) => api.get(`/instances/${id}/events`),
  getNodeLogs: (instanceId, nodeId) => api.get(`/instances/${instanceId}/nodes/${nodeId}/logs`),
  batchStart: (ids) => api.post('/instances/batch/start', { instance_ids: ids }, withTimeout(LONG_RUNNING_TIMEOUT)),
  batchStop: (ids) => api.post('/instances/batch/stop', { instance_ids: ids }, withTimeout(LONG_RUNNING_TIMEOUT)),
  batchDelete: (ids) => api.post('/instances/batch/delete', { instance_ids: ids }, withTimeout(LONG_RUNNING_TIMEOUT)),
  reportMetric: (id, data) => api.post(`/instances/${id}/metrics`, data),
  templateMetricSummary: (templateId) =>
    api.get('/instances/metrics/template-summary', { params: templateId ? { template_id: templateId } : {} })
}

export const ordersApi = {
  list: (params = {}) => api.get('/orders', { params }),
  listBenchmarkRuns: (params = {}) => api.get('/orders/benchmark/runs', { params }),
  get: (id, config = {}) => api.get(`/orders/${id}`, config),
  create: (data) => api.post('/orders', data),
  delete: (id, config = {}) => api.delete(`/orders/${id}`, { ...withTimeout(LONG_RUNNING_TIMEOUT), ...config }),
  stopRuntime: (id, config = {}) => api.post(`/orders/${id}/stop-runtime`, null, { ...withTimeout(LONG_RUNNING_TIMEOUT), ...config }),
  batchDelete: (payload, config = {}) => api.post(
    '/orders/batch/delete',
    Array.isArray(payload) ? { order_ids: payload } : payload,
    { ...withTimeout(LONG_RUNNING_TIMEOUT), ...config }
  ),
  materialize: (id) => api.post(`/orders/${id}/materialize`),
  materializePending: () => api.post('/orders/materialize/pending'),
  cancel: (id, config = {}) => api.post(`/orders/${id}/cancel`, null, config),
  batchBenchmark: (data) => api.post('/orders/batch-benchmark', data),
  batchAutoRoute: (data = {}) => api.post('/orders/batch-auto-route', data),
  startAllRouted: (data = {}) => api.post('/orders/start-all-routed', data),
  startControlledRouted: (data = {}, config = {}) => api.post(
    '/orders/start-controlled-routed',
    data,
    { ...withTimeout(BENCHMARK_FLOW_TIMEOUT), ...config }
  ),
  startManagedBenchmarkRun: (data = {}, config = {}) => api.post(
    '/orders/benchmark/managed-run',
    data,
    { ...withTimeout(LONG_RUNNING_TIMEOUT), ...config }
  ),
  managedBenchmarkRunStatus: (params = {}, config = {}) => api.get(
    '/orders/benchmark/managed-run/status',
    { params, ...config }
  ),
  stopBenchmarkRun: (data = {}, config = {}) => api.post(
    '/orders/benchmark/stop',
    data,
    { ...withTimeout(LONG_RUNNING_TIMEOUT), ...config }
  ),
  recalculateBenchmark: (data = {}) => api.post('/orders/benchmark/recalculate', data, withTimeout(LONG_RUNNING_TIMEOUT)),
  cleanupInstances: (payload, config = {}) => api.post(
    '/orders/batch/cleanup-instances',
    Array.isArray(payload) ? { order_ids: payload } : payload,
    { ...withTimeout(LONG_RUNNING_TIMEOUT), ...config }
  ),
}

export const routingOrdersApi = {
  claim: (id) => api.patch(`/routing-orders/${id}/claim`, null, withTimeout(LONG_RUNNING_TIMEOUT)),
  submitResult: (id, data) => api.post(`/routing-orders/${id}/result`, data, withTimeout(BENCHMARK_FLOW_TIMEOUT)),
  networkReady: (id, data = {}) => api.post(`/routing-orders/${id}/network-ready`, data, withTimeout(LONG_RUNNING_TIMEOUT))
}

export const businessApi = {
  submit: (data) => api.post('/business-tasks', data),
  list: (params = {}) => api.get('/business-tasks', { params }),
  summary: (params = {}) => api.get('/business-tasks/summary', { params }),
  evaluation: (instanceId, config = {}) => api.get(`/business-tasks/${instanceId}/evaluation`, config),
  results: (instanceId, config = {}) => api.get(`/business-tasks/${instanceId}/results`, config),
  resultObjectContent: (instanceId, objectId, config = {}) => api.get(
    `/business-tasks/${instanceId}/results/${objectId}/content`,
    { responseType: 'blob', ...config }
  ),
  catalog: () => api.get('/business-template-catalog'),
  createCatalog: (data) => api.post('/business-template-catalog', data)
}

export const baselinesApi = {
  list: (params = {}) => api.get('/baselines', { params }),
  create: (data) => api.post('/baselines', data),
  update: (id, data) => api.put(`/baselines/${id}`, data),
  delete: (id) => api.delete(`/baselines/${id}`),
  run: (data) => api.post('/baselines/run', data, { timeout: 360000 }),
  batchRun: (data) => api.post('/baselines/batch-run', data, { timeout: 900000 }),
}

export const authApi = {
  bootstrap: (data) => api.post('/auth/bootstrap', data),
  register: (data) => api.post('/auth/register', data),
  login: (data) => api.post('/auth/login', data),
  me: (config = {}) => api.get('/auth/me', config),
  createUser: (data) => api.post('/auth/users', data)
}

export const conversationApi = {
  create: (data) => api.post('/conversations', data),
  list: () => api.get('/conversations'),
  get: (id) => api.get(`/conversations/${id}`),
  delete: (id) => api.delete(`/conversations/${id}`),
  sendMessage: (id, data) => api.post(`/conversations/${id}/messages`, data),
  updateDraft: (id, data) => api.patch(`/conversations/${id}/draft`, data),
  confirmIntent: (id) => api.post(`/conversations/${id}/confirm-intent`),
  demoRoute: (id) => api.post(`/conversations/${id}/demo-route`, null, withTimeout(BENCHMARK_FLOW_TIMEOUT)),
  cancel: (id) => api.post(`/conversations/${id}/cancel`),
  submit: (id, params = {}) =>
    api.post(`/conversations/${id}/submit`, null, {
      params: { auto_start: params.auto_start ?? false }
    }),
}

export const adminApi = {
  getSystemSettings: () => api.get('/admin/system-settings'),
  updateSystemSettings: (data) => api.put('/admin/system-settings', data),
  activateSystemSettingsProfile: (environmentMode) => api.post(
    '/admin/system-settings/activate-profile',
    { environment_mode: environmentMode }
  ),
  listUsers: () => api.get('/admin/users'),
  getUser: (id) => api.get(`/admin/users/${id}`),
  createUser: (data) => api.post('/admin/users', data),
  updateUser: (id, data) => api.put(`/admin/users/${id}`, data),
  deleteUser: (id) => api.delete(`/admin/users/${id}`),
  listConversations: (params = {}) => api.get('/admin/conversations', { params }),
  getConversation: (id) => api.get(`/admin/conversations/${id}`),
  listRoutingAuditRecords: (params = {}) => api.get('/admin/routing-requests', { params }),
  listOrders: (params = {}) => api.get('/admin/orders', { params }),
  parseOne: (data) => api.post('/admin/intent-parser/parse-one', data),
  intentEvalLatest: () => api.get('/admin/intent-parser/evaluations/latest'),
  intentEvalReport: (type) => api.get(`/admin/intent-parser/evaluations/reports/${type}`),
  downloadIntentEvalFile: (type) => api.get(`/admin/intent-parser/evaluations/files/${type}`, { responseType: 'blob', timeout: 180000 }),
  runIntentEvalRule: () => api.post('/admin/intent-parser/evaluations/rule/run', null, { timeout: 180000 }),
  runIntentEvalOnline: (data = {}) => api.post('/admin/intent-parser/evaluations/llm-online/run', data, { timeout: 900000 }),
  intentEvalOnlineStatus: () => api.get('/admin/intent-parser/evaluations/llm-online/status'),
  submitIntentEvalBatch: (data = {}) => api.post('/admin/intent-parser/evaluations/llm-batch/submit', data, { timeout: 180000 }),
  refreshIntentEvalBatch: () => api.post('/admin/intent-parser/evaluations/llm-batch/refresh', null, { timeout: 180000 }),
  cancelIntentEvalBatch: () => api.post('/admin/intent-parser/evaluations/llm-batch/cancel', null, { timeout: 180000 }),
}

export default api
