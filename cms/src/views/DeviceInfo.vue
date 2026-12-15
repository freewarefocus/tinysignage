<template>
  <div>
    <div class="page-header">
      <h2>Devices</h2>
      <div class="header-right">
        <span class="refresh-hint" v-if="lastRefresh">Updated {{ relativeTime(lastRefresh) }}</span>
      </div>
    </div>

    <!-- Pre-flight warning dialog -->
    <div v-if="showPreflightDialog" class="dialog-overlay" @click.self="cancelPreflight">
      <div class="dialog">
        <h3>Pre-Flight Check</h3>
        <p v-if="preflightResult.overall === 'fail'" class="preflight-fail">
          This playlist may not work correctly on this device:
        </p>
        <p v-else class="preflight-warn">
          Some checks returned warnings:
        </p>
        <div class="preflight-checks">
          <div
            v-for="c in preflightResult.checks.filter(c => c.status !== 'pass' && c.status !== 'not_applicable')"
            :key="c.check"
            :class="'preflight-item preflight-' + c.status"
          >
            <span class="preflight-check-name">{{ c.check }}</span>
            <span>{{ c.message }}</span>
          </div>
        </div>
        <div class="dialog-actions">
          <button class="btn-warning" @click="confirmPreflight">Assign Anyway</button>
          <button class="btn-secondary" @click="cancelPreflight">Cancel</button>
        </div>
      </div>
    </div>

    <!-- Device detail panel -->
    <div v-if="selectedDevice" class="dialog-overlay" @click.self="closeDetail">
      <div class="dialog detail-dialog">
        <div class="detail-header">
          <div>
            <div v-if="editingName" class="edit-row">
              <input
                v-model="nameInput"
                @keydown.enter="saveName"
                @keydown.escape="editingName = false"
                ref="nameEditInput"
                class="name-edit-input"
              />
              <button class="btn-primary btn-sm" @click="saveName">Save</button>
              <button class="btn-secondary btn-sm" @click="editingName = false">Cancel</button>
            </div>
            <h3 v-else class="editable-name" @click="startEditName">
              {{ selectedDevice.name }}
              <i class="pi pi-pencil edit-icon"></i>
            </h3>
          </div>
          <button class="btn-icon" @click="closeDetail"><i class="pi pi-times"></i></button>
        </div>

        <div class="detail-fields">
          <div class="detail-field">
            <label>Status</label>
            <span :class="'status-badge status-' + selectedDevice.status"
              v-tooltip="selectedDevice.status === 'online' ? 'Device checked in recently and is receiving content'
                : selectedDevice.status === 'offline' ? 'Device has not checked in — may be powered off or disconnected'
                : 'Device has never checked in'">{{ selectedDevice.status }}</span>
          </div>
          <div class="detail-field">
            <label>Last Seen</label>
            <span>{{ selectedDevice.last_seen ? relativeTime(selectedDevice.last_seen) : 'Never' }}</span>
          </div>
          <div class="detail-field">
            <label>IP Address</label>
            <span class="mono">{{ selectedDevice.ip_address || 'Unknown' }}</span>
          </div>
          <div class="detail-field">
            <label>Device ID</label>
            <span class="mono small">{{ selectedDevice.id }}</span>
          </div>
          <div class="detail-field">
            <label>Created</label>
            <span>{{ selectedDevice.created_at ? parseUTC(selectedDevice.created_at).toLocaleDateString() : '—' }}</span>
          </div>
        </div>

        <!-- Device Mode Toggle -->
        <div class="detail-section">
          <label>Device Mode</label>
          <div class="mode-toggle">
            <button
              class="mode-btn"
              :class="{ active: detailMode === 'playlist' }"
              @click="setMode('playlist')"
            >
              <i class="pi pi-list"></i> Playlist
            </button>
            <button
              class="mode-btn"
              :class="{ active: detailMode === 'webapp' }"
              @click="setMode('webapp')"
            >
              <i class="pi pi-globe"></i> Web App
            </button>
          </div>
          <p v-if="detailMode === 'webapp'" class="mode-hint">
            Loads a web app full-screen instead of a playlist. Upload a ZIP containing an index.html in Media Library.
          </p>
        </div>

        <!-- Webapp picker (only in webapp mode) -->
        <div v-if="detailMode === 'webapp'" class="detail-section">
          <label>Assigned Web App</label>
          <select v-model="detailWebappAssetId" @change="assignWebapp" class="select-input full">
            <option value="">None</option>
            <option v-for="wa in webappAssets" :key="wa.id" :value="wa.id">
              {{ wa.name }}
            </option>
          </select>
        </div>

        <!-- Playlist assignment (only in playlist mode) -->
        <div v-if="detailMode === 'playlist'" class="detail-section">
          <label>Assigned Playlist</label>
          <select v-model="detailPlaylistId" @change="assignPlaylist" class="select-input full">
            <option value="">None</option>
            <option v-for="pl in playlists" :key="pl.id" :value="pl.id">
              {{ pl.name }}{{ pl.is_default ? ' (default)' : '' }}
            </option>
          </select>
        </div>

        <!-- Layout assignment (only in playlist mode) -->
        <div v-if="detailMode === 'playlist'" class="detail-section">
          <label>Layout (Split-Screen)</label>
          <select v-model="detailLayoutId" @change="assignLayout" class="select-input full">
            <option value="">None (single zone)</option>
            <option v-for="l in layouts" :key="l.id" :value="l.id">
              {{ l.name }} ({{ l.zone_count }} zone{{ l.zone_count !== 1 ? 's' : '' }})
            </option>
          </select>
        </div>

        <!-- MRSS Feed URL -->
        <div v-if="selectedDevice.status !== 'pending'" class="detail-section">
          <label>MRSS Feed URL</label>
          <div class="mrss-row">
            <input
              :value="mrssFeedUrl"
              readonly
              class="mrss-url-input"
              @click="$event.target.select()"
            />
            <button class="btn-secondary btn-sm" @click="copyMrssUrl">
              {{ mrssCopied ? 'Copied' : 'Copy' }}
            </button>
          </div>
          <p class="mrss-hint">Use this URL in BrightSign or any MRSS-compatible player. Images and videos only.</p>
        </div>

        <!-- Hardware info -->
        <div v-if="deviceHealth" class="detail-section">
          <label>Hardware</label>
          <div class="health-fields">
            <div class="health-item">
              <span class="health-label">Player Type</span>
              <span>
                {{ deviceHealth.player_type || '—' }}
                <span v-if="deviceHealth.player_type === 'brightsign'" class="brightsign-badge">BrightSign</span>
              </span>
            </div>
            <div class="health-item">
              <span class="health-label">Resolution</span>
              <span :class="signalColor('resolution')">{{ deviceHealth.resolution_detected || '—' }}</span>
            </div>
            <div class="health-item">
              <span class="health-label">RAM</span>
              <span :class="signalColor('ram')">{{ deviceHealth.ram_mb != null ? deviceHealth.ram_mb + ' MB' : '—' }}</span>
            </div>
            <div class="health-item">
              <span class="health-label">Storage</span>
              <span :class="signalColor('storage')">
                <template v-if="deviceHealth.storage_free_mb != null">
                  {{ deviceHealth.storage_free_mb }} MB free
                  <template v-if="deviceHealth.storage_total_mb"> / {{ deviceHealth.storage_total_mb }} MB</template>
                </template>
                <template v-else>—</template>
              </span>
            </div>
            <div class="health-item">
              <span class="health-label">Capabilities Updated</span>
              <span>{{ deviceHealth.capabilities_updated_at ? relativeTime(deviceHealth.capabilities_updated_at) : '—' }}</span>
            </div>
          </div>
        </div>

        <!-- Health info -->
        <div v-if="deviceHealth" class="detail-section">
          <label>Health</label>
          <div class="health-fields">
            <div class="health-item">
              <span class="health-label">Player Version</span>
              <span>{{ deviceHealth.player_version || '—' }}</span>
            </div>
            <div class="health-item">
              <span class="health-label">Timezone</span>
              <span>{{ deviceHealth.player_timezone || '—' }}</span>
            </div>
            <div class="health-item">
              <span class="health-label">Clock Drift</span>
              <span :class="{ 'drift-warn': deviceHealth.clock_drift_seconds != null && Math.abs(deviceHealth.clock_drift_seconds) > 30 }">
                {{ deviceHealth.clock_drift_seconds != null ? deviceHealth.clock_drift_seconds + 's' : '—' }}
              </span>
            </div>
            <div class="health-item">
              <span class="health-label">JS Heap</span>
              <span>
                <template v-if="deviceHealth.js_heap_used_mb != null">
                  {{ deviceHealth.js_heap_used_mb }} MB{{ deviceHealth.js_heap_total_mb != null ? ' / ' + deviceHealth.js_heap_total_mb + ' MB' : '' }}
                </template>
                <template v-else-if="deviceHealth.last_heartbeat">N/A</template>
                <template v-else>—</template>
              </span>
            </div>
            <div class="health-item">
              <span class="health-label">Player Uptime</span>
              <span>{{ formatUptime(deviceHealth.uptime_seconds) }}</span>
            </div>
            <div class="health-item">
              <span class="health-label">DOM Responsive</span>
              <span :class="signalColor('responsiveness')">
                {{ deviceHealth.dom_responsive === true ? 'Yes' : deviceHealth.dom_responsive === false ? 'No' : '—' }}
              </span>
            </div>
            <div v-if="deviceHealth.warnings?.length" class="health-item full-width">
              <span class="health-label">Warnings</span>
              <span class="health-warnings">{{ deviceHealth.warnings.join(', ') }}</span>
            </div>
          </div>
        </div>

        <!-- Restart player -->
        <div v-if="selectedDevice.status !== 'pending'" class="detail-section">
          <button class="btn-restart" @click="restartPlayer" :disabled="restarting">
            <i class="pi pi-refresh"></i>
            {{ restarting ? 'Restart queued...' : 'Restart Player' }}
          </button>
          <span class="hint-text">Reloads the player browser on next heartbeat (up to 60s)</span>
        </div>

        <!-- Delete -->
        <div class="detail-section detail-danger">
          <button class="btn-danger" @click="confirmDeleteDevice">
            <i class="pi pi-trash"></i> Delete Device
          </button>
        </div>
      </div>
    </div>

    <!-- Delete device confirmation -->
    <div v-if="deleteTarget" class="dialog-overlay" @click.self="deleteTarget = null">
      <div class="dialog">
        <h3>Delete Device</h3>
        <p>Delete <strong>{{ deleteTarget.name }}</strong>? This will remove all associated schedules, tokens, and overrides. The device will stop receiving content immediately.</p>
        <div class="dialog-actions">
          <button class="btn-secondary" @click="deleteTarget = null">Cancel</button>
          <button class="btn-danger" @click="doDeleteDevice">Delete</button>
        </div>
      </div>
    </div>

    <!-- Pending devices section -->
    <div v-if="pendingDevices.length > 0" class="pending-section">
      <h3 class="pending-title">Pending Approval</h3>
      <div class="pending-grid">
        <div v-for="d in pendingDevices" :key="d.id" class="pending-card">
          <div class="pending-card-header">
            <span class="card-name">{{ d.name }}</span>
            <span class="pending-badge">PENDING</span>
          </div>
          <div class="pending-card-body">
            <div class="card-field" v-if="d.ip_address">
              <i class="pi pi-globe"></i>
              <span class="mono">{{ d.ip_address }}</span>
            </div>
            <div class="card-field">
              <i class="pi pi-clock"></i>
              <span>Registered {{ d.created_at ? relativeTime(d.created_at) : 'just now' }}</span>
            </div>
          </div>
          <div class="pending-actions">
            <button class="btn-approve" @click.stop="approveDevice(d)">
              <i class="pi pi-check"></i> Approve
            </button>
            <button class="btn-reject" @click.stop="confirmRejectDevice(d)">
              <i class="pi pi-times"></i> Reject
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- Reject confirmation dialog -->
    <div v-if="rejectTarget" class="dialog-overlay" @click.self="rejectTarget = null">
      <div class="dialog">
        <h3>Reject Device</h3>
        <p>Reject <strong>{{ rejectTarget.name }}</strong>? This device will be deleted and must re-register.</p>
        <div class="dialog-actions">
          <button class="btn-secondary" @click="rejectTarget = null">Cancel</button>
          <button class="btn-danger" @click="doRejectDevice">Reject</button>
        </div>
      </div>
    </div>

    <!-- BrightSign setup bundle -->
    <div class="brightsign-setup">
      <button class="btn-secondary" @click="downloadBrightSignBundle">
        <i class="pi pi-download"></i> Download BrightSign Setup
      </button>
      <span class="setup-hint">Extract ZIP to SD card to connect a BrightSign player</span>
    </div>

    <div v-if="loading" class="loading">Loading devices...</div>

    <div v-else-if="activeDevices.length === 0 && pendingDevices.length === 0" class="empty">
      No devices registered. Open <strong>/player</strong> on a display, enter this server's URL and a name, then approve the device here.
    </div>

    <div v-else-if="activeDevices.length > 0" class="device-grid">
      <div
        v-for="d in activeDevices"
        :key="d.id"
        class="device-card"
        @click="openDevice(d)"
      >
        <div class="card-header">
          <span class="card-name">{{ d.name }}</span>
          <div class="card-signals">
            <template v-if="healthMap[d.id]">
              <span v-for="(sig, key) in healthMap[d.id].signals" :key="key"
                :class="'signal-dot signal-' + sig.level"
                v-tooltip="key + ': ' + (sig.message || 'OK')"></span>
            </template>
            <span :class="'status-dot status-' + d.status"
              v-tooltip="d.status === 'online' ? 'Device checked in recently and is receiving content'
                : d.status === 'offline' ? 'Device has not checked in — may be powered off or disconnected'
                : 'Device has never checked in'"></span>
          </div>
        </div>
        <div class="card-body">
          <div class="card-field" v-if="d.mode === 'webapp'">
            <i class="pi pi-globe"></i>
            <span class="webapp-card-badge">Web App{{ webappName(d.webapp_asset_id) ? ': ' + webappName(d.webapp_asset_id) : '' }}</span>
          </div>
          <div class="card-field" v-else>
            <i class="pi pi-list"></i>
            <span>{{ playlistName(d.playlist_id) }}</span>
          </div>
          <div class="card-field" v-if="layoutName(d.layout_id)">
            <i class="pi pi-objects-column"></i>
            <span>{{ layoutName(d.layout_id) }}</span>
          </div>
          <div class="card-field">
            <i class="pi pi-clock"></i>
            <span>{{ d.last_seen ? relativeTime(d.last_seen) : 'Never seen' }}</span>
          </div>
          <div v-if="d.ip_address" class="card-field">
            <i class="pi pi-globe"></i>
            <span class="mono">{{ d.ip_address }}</span>
          </div>
          <div class="card-summary" v-if="healthMap[d.id]">
            <span v-if="healthMap[d.id].player_type">{{ healthMap[d.id].player_type }}</span>
            <span v-if="healthMap[d.id].ram_mb">{{ healthMap[d.id].ram_mb }} MB</span>
            <span v-if="healthMap[d.id].storage_free_mb != null">{{ healthMap[d.id].storage_free_mb }} MB free</span>
            <span v-if="healthMap[d.id].resolution_detected">{{ healthMap[d.id].resolution_detected }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, nextTick } from 'vue'
import { useToast } from 'primevue/usetoast'
import { api } from '../api/client.js'
import { relativeTime, parseUTC } from '../utils/date.js'

const toast = useToast()
const devices = ref([])
const playlists = ref([])
const layouts = ref([])
const loading = ref(true)
const lastRefresh = ref(null)
const restarting = ref(false)
let refreshInterval = null

// Health dashboard data
const healthData = ref([])
const healthMap = computed(() => {
  const map = {}
  for (const h of healthData.value) {
    map[h.id] = h
  }
  return map
})

// Split pending vs active devices
const pendingDevices = computed(() =>
  devices.value.filter(d => d.status === 'pending')
)

const activeDevices = computed(() => {
  const order = { red: 0, yellow: 1, green: 2 }
  return devices.value
    .filter(d => d.status !== 'pending')
    .sort((a, b) => {
      const aLevel = healthMap.value[a.id]?.overall || 'green'
      const bLevel = healthMap.value[b.id]?.overall || 'green'
      return (order[aLevel] ?? 2) - (order[bLevel] ?? 2)
    })
})

// Keep sortedDevices as alias for activeDevices (used in template)
const sortedDevices = activeDevices

// Detail panel
const selectedDevice = ref(null)
const editingName = ref(false)
const nameInput = ref('')
const nameEditInput = ref(null)
const detailPlaylistId = ref('')
const detailLayoutId = ref('')
const detailMode = ref('playlist')
const detailWebappAssetId = ref('')
const webappAssets = ref([])
const deviceHealth = ref(null)
const deleteTarget = ref(null)
const rejectTarget = ref(null)

// MRSS
const mrssCopied = ref(false)

const mrssFeedUrl = computed(() => {
  if (!selectedDevice.value) return ''
  const base = window.location.origin
  const token = localStorage.getItem('tinysignage_token') || localStorage.getItem('tinysignage_admin_token') || ''
  return `${base}/api/devices/${selectedDevice.value.id}/mrss?token=${encodeURIComponent(token)}`
})

// Pre-flight
const showPreflightDialog = ref(false)
const preflightResult = ref(null)
let pendingPlaylistAssign = null

function playlistName(playlistId) {
  if (!playlistId) return 'No playlist'
  const pl = playlists.value.find(p => p.id === playlistId)
  return pl ? pl.name : 'Unknown'
}

function layoutName(layoutId) {
  if (!layoutId) return null
  const l = layouts.value.find(l => l.id === layoutId)
  return l ? l.name : 'Unknown'
}

function webappName(assetId) {
  if (!assetId) return null
  const wa = webappAssets.value.find(a => a.id === assetId)
  return wa ? wa.name : null
}

function signalColor(signalName) {
  if (!deviceHealth.value?.signals?.[signalName]) return ''
  const level = deviceHealth.value.signals[signalName].level
  if (level === 'red') return 'text-red'
  if (level === 'yellow') return 'text-yellow'
  return ''
}

async function loadDevices() {
  try {
    devices.value = await api.get('/devices')
    lastRefresh.value = new Date()
  } finally {
    loading.value = false
  }
}

async function loadHealthDashboard() {
  try {
    const dashboard = await api.get('/health/dashboard')
    healthData.value = dashboard.devices || []
  } catch (err) { console.warn('[DeviceInfo] Health dashboard load failed:', err) }
}

async function loadPlaylists() {
  playlists.value = await api.get('/playlists')
}

async function loadLayouts() {
  layouts.value = await api.get('/layouts')
}

async function loadWebappAssets() {
  try {
    const all = await api.get('/assets')
    webappAssets.value = all.filter(a => a.asset_type === 'webapp')
  } catch (err) { console.warn('[DeviceInfo] Webapp assets load failed:', err) }
}

async function openDevice(d) {
  selectedDevice.value = d
  detailPlaylistId.value = d.playlist_id || ''
  detailLayoutId.value = d.layout_id || ''
  detailMode.value = d.mode || 'playlist'
  detailWebappAssetId.value = d.webapp_asset_id || ''
  deviceHealth.value = null
  editingName.value = false
  loadWebappAssets()
  // Use cached health data
  deviceHealth.value = healthMap.value[d.id] || null
  // Also refresh from server
  try {
    const dashboard = await api.get('/health/dashboard')
    healthData.value = dashboard.devices || []
    deviceHealth.value = healthMap.value[d.id] || null
  } catch (err) { console.warn('[DeviceInfo] Health refresh failed:', err) }
}

function closeDetail() {
  selectedDevice.value = null
  deviceHealth.value = null
}

function confirmDeleteDevice() {
  if (!selectedDevice.value) return
  deleteTarget.value = selectedDevice.value
}

async function doDeleteDevice() {
  if (!deleteTarget.value) return
  const id = deleteTarget.value.id
  deleteTarget.value = null
  await api.delete(`/devices/${id}`)
  closeDetail()
  await loadDevices()
}

async function approveDevice(d) {
  await api.post(`/devices/${d.id}/approve`)
  await loadDevices()
  await loadHealthDashboard()
}

function confirmRejectDevice(d) {
  rejectTarget.value = d
}

async function doRejectDevice() {
  if (!rejectTarget.value) return
  const id = rejectTarget.value.id
  rejectTarget.value = null
  await api.post(`/devices/${id}/reject`)
  await loadDevices()
}

function startEditName() {
  nameInput.value = selectedDevice.value.name
  editingName.value = true
  nextTick(() => nameEditInput.value?.focus())
}

async function saveName() {
  const name = nameInput.value.trim()
  if (name && name !== selectedDevice.value.name) {
    const updated = await api.patch(`/devices/${selectedDevice.value.id}`, { name })
    selectedDevice.value = updated
    await loadDevices()
  }
  editingName.value = false
}

async function assignPlaylist() {
  const playlistId = detailPlaylistId.value || null

  // Skip preflight when removing playlist
  if (!playlistId) {
    await doAssignPlaylist(playlistId)
    return
  }

  // Run pre-flight check
  try {
    const result = await api.get(`/devices/${selectedDevice.value.id}/preflight?playlist_id=${playlistId}`)
    if (result.overall === 'warn' || result.overall === 'fail') {
      preflightResult.value = result
      pendingPlaylistAssign = playlistId
      showPreflightDialog.value = true
      return
    }
  } catch (err) {
    console.warn('[DeviceInfo] Pre-flight check failed:', err)
    // Advisory, not a gate — proceed with assignment
  }

  await doAssignPlaylist(playlistId)
}

async function doAssignPlaylist(playlistId) {
  const updated = await api.patch(`/devices/${selectedDevice.value.id}`, { playlist_id: playlistId })
  selectedDevice.value = updated
  await loadDevices()
}

function confirmPreflight() {
  showPreflightDialog.value = false
  if (pendingPlaylistAssign !== null) {
    doAssignPlaylist(pendingPlaylistAssign)
    pendingPlaylistAssign = null
  }
}

function cancelPreflight() {
  showPreflightDialog.value = false
  pendingPlaylistAssign = null
  // Revert dropdown to original value
  detailPlaylistId.value = selectedDevice.value.playlist_id || ''
}

async function copyMrssUrl() {
  try {
    await navigator.clipboard.writeText(mrssFeedUrl.value)
    mrssCopied.value = true
    setTimeout(() => { mrssCopied.value = false }, 2000)
  } catch { /* clipboard API may fail in insecure context */ }
}

async function downloadBrightSignBundle() {
  try {
    const blob = await api.getBlob('/brightsign/setup-bundle')
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'tinysignage-brightsign.zip'
    a.click()
    URL.revokeObjectURL(url)
  } catch (err) {
    console.error('[DeviceInfo] BrightSign bundle download failed:', err)
  }
}

async function restartPlayer() {
  if (!selectedDevice.value) return
  restarting.value = true
  try {
    await api.post(`/devices/${selectedDevice.value.id}/restart`)
    toast.add({ severity: 'success', summary: 'Restart Queued', detail: 'Player will restart on next heartbeat (up to 60s).', life: 5000 })
  } catch (err) {
    toast.add({ severity: 'error', summary: 'Restart Failed', detail: err.message, life: 5000 })
  } finally {
    setTimeout(() => { restarting.value = false }, 3000)
  }
}

function formatUptime(seconds) {
  if (seconds == null) return '—'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  if (h > 0) return h + 'h ' + m + 'm'
  return m + 'm'
}

async function assignLayout() {
  const layoutId = detailLayoutId.value || null
  const updated = await api.patch(`/devices/${selectedDevice.value.id}`, { layout_id: layoutId })
  selectedDevice.value = updated
  await loadDevices()
}

async function setMode(mode) {
  if (mode === detailMode.value) return
  detailMode.value = mode
  const patch = { mode }
  if (mode === 'playlist') {
    patch.webapp_asset_id = null
    detailWebappAssetId.value = ''
  }
  // For webapp mode, don't patch yet if no asset selected — just toggle the UI
  if (mode === 'webapp' && !detailWebappAssetId.value) return
  const updated = await api.patch(`/devices/${selectedDevice.value.id}`, patch)
  selectedDevice.value = updated
  await loadDevices()
}

async function assignWebapp() {
  const assetId = detailWebappAssetId.value || null
  if (!assetId) return
  const updated = await api.patch(`/devices/${selectedDevice.value.id}`, {
    mode: 'webapp',
    webapp_asset_id: assetId,
  })
  selectedDevice.value = updated
  await loadDevices()
}

onMounted(async () => {
  await Promise.all([loadDevices(), loadPlaylists(), loadLayouts(), loadHealthDashboard(), loadWebappAssets()])
  // Auto-refresh every 30 seconds
  refreshInterval = setInterval(() => {
    loadDevices()
    loadHealthDashboard()
  }, 30000)
})

onUnmounted(() => {
  if (refreshInterval) clearInterval(refreshInterval)
})
</script>

<style scoped>
h2 { color: var(--text-primary); }
h3 { color: var(--text-primary); margin-bottom: 0.5rem; }

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 1.5rem;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 1rem;
}

.refresh-hint {
  color: var(--text-faint);
  font-size: 0.8rem;
}

.btn-primary {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  background: var(--accent);
  color: #fff;
  border: none;
  padding: 0.5rem 1rem;
  border-radius: 6px;
  cursor: pointer;
  font-size: 0.85rem;
  transition: background 0.15s;
}

.btn-primary:hover { background: var(--accent-hover); }
.btn-primary:disabled { opacity: 0.5; cursor: default; }
.btn-primary.btn-sm { padding: 0.35rem 0.75rem; font-size: 0.8rem; }

.btn-secondary {
  background: var(--border-strong);
  color: var(--text-secondary);
  border: none;
  padding: 0.5rem 1rem;
  border-radius: 6px;
  cursor: pointer;
  font-size: 0.85rem;
}

.btn-secondary.btn-sm { padding: 0.35rem 0.75rem; font-size: 0.8rem; }

.btn-warning {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  background: #8a6d00;
  color: #fff;
  border: none;
  padding: 0.5rem 1rem;
  border-radius: 6px;
  cursor: pointer;
  font-size: 0.85rem;
  transition: background 0.15s;
}

.btn-warning:hover { background: #a08000; }

.btn-icon {
  background: none;
  border: none;
  color: var(--text-muted);
  cursor: pointer;
  padding: 0.3rem;
  border-radius: 4px;
  transition: color 0.15s;
}

.btn-icon:hover { color: var(--text-primary); }

.loading, .empty {
  text-align: center;
  padding: 3rem;
  color: var(--text-faint);
}

.empty strong { color: var(--accent); }

/* Device Grid */
.device-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 1rem;
}

.device-card {
  background: var(--bg-surface);
  border-radius: 8px;
  padding: 1rem 1.2rem;
  cursor: pointer;
  transition: box-shadow 0.15s, background 0.15s;
  border: 1px solid transparent;
}

.device-card:hover {
  border-color: var(--accent);
  background: var(--border);
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 0.6rem;
}

.card-name {
  font-size: 1rem;
  font-weight: 500;
  color: var(--text-primary);
}

.card-signals {
  display: flex;
  align-items: center;
  gap: 4px;
}

.card-summary {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
  margin-top: 0.25rem;
  font-size: 0.75rem;
  color: var(--text-faint);
}

.card-summary span {
  background: var(--bg-page);
  padding: 0.1rem 0.4rem;
  border-radius: 3px;
}

.status-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  flex-shrink: 0;
}

.status-dot.status-online { background: #4caf50; box-shadow: 0 0 6px rgba(76, 175, 80, 0.5); }
.status-dot.status-offline { background: #f44336; }
.status-dot.status-pending { background: #f0ad4e; box-shadow: 0 0 6px rgba(240, 173, 78, 0.5); }
.status-dot.status-unknown { background: var(--text-faint); }

/* Signal dots */
.signal-dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
.signal-green { background: #4caf50; }
.signal-yellow { background: #f0ad4e; }
.signal-red { background: #f44336; }
.signal-grey { background: #9e9e9e; }
.signal-unknown { background: var(--text-faint); }

.card-body {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}

.card-field {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  color: var(--text-tertiary);
  font-size: 0.85rem;
}

.card-field i { font-size: 0.75rem; width: 1rem; text-align: center; color: var(--text-faint); }

.mono { font-family: monospace; font-size: 0.82rem; }

/* Dialog */
.dialog-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.6);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
}

.dialog {
  background: var(--bg-surface);
  border-radius: 10px;
  padding: 1.5rem;
  width: 420px;
  max-width: 90vw;
  border: 1px solid var(--border);
}

.detail-dialog {
  width: 500px;
  max-height: 80vh;
  overflow-y: auto;
}

.dialog input {
  width: 100%;
  background: var(--bg-page);
  border: 1px solid var(--border-strong);
  color: var(--text);
  padding: 0.5rem 0.75rem;
  border-radius: 6px;
  outline: none;
  font-size: 0.9rem;
  margin-bottom: 0.75rem;
}

.dialog input:focus { border-color: var(--accent); }

.dialog p {
  color: var(--text-secondary);
  font-size: 0.9rem;
  margin-bottom: 0.75rem;
  line-height: 1.5;
}

.dialog-actions {
  display: flex;
  gap: 0.5rem;
  justify-content: flex-end;
}

/* Detail panel */
.detail-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 1rem;
  padding-bottom: 0.75rem;
  border-bottom: 1px solid var(--border);
}

.editable-name {
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.edit-icon {
  font-size: 0.7rem;
  color: var(--text-ghost);
}

.editable-name:hover .edit-icon { color: var(--accent); }

.edit-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}

.name-edit-input {
  margin-bottom: 0 !important;
  width: auto !important;
  flex: 1;
}

.detail-fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.8rem;
  margin-bottom: 1.2rem;
}

.detail-field label {
  display: block;
  font-size: 0.75rem;
  color: var(--text-faint);
  text-transform: uppercase;
  letter-spacing: 0.5px;
  margin-bottom: 0.2rem;
}

.detail-field span {
  color: var(--text);
  font-size: 0.9rem;
}

.detail-field .small { font-size: 0.75rem; color: var(--text-muted); }

.status-badge {
  text-transform: uppercase;
  font-size: 0.8rem;
  font-weight: 600;
}

.status-badge.status-online { color: #4caf50; }
.status-badge.status-offline { color: #f44336; }
.status-badge.status-pending { color: #f0ad4e; }
.status-badge.status-unknown { color: var(--text-faint); }

.detail-section {
  margin-bottom: 1.2rem;
}

.detail-section > label {
  display: block;
  font-size: 0.8rem;
  color: var(--text-muted);
  margin-bottom: 0.4rem;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.select-input {
  background: var(--bg-page);
  border: 1px solid var(--border-strong);
  color: var(--text);
  padding: 0.4rem 0.6rem;
  border-radius: 4px;
  outline: none;
  font-size: 0.85rem;
  cursor: pointer;
}

.select-input.full { width: 100%; }
.select-input:focus { border-color: var(--accent); }

/* Health */
.health-fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.5rem;
}

.health-item {
  display: flex;
  flex-direction: column;
  gap: 0.1rem;
}

.health-item.full-width { grid-column: 1 / -1; }

.health-label {
  font-size: 0.7rem;
  color: var(--text-faint);
  text-transform: uppercase;
  letter-spacing: 0.3px;
}

.health-item span:not(.health-label):not(.health-warnings) {
  color: var(--text-secondary);
  font-size: 0.85rem;
}

.text-red { color: #f44336 !important; }
.text-yellow { color: #f0ad4e !important; }

.drift-warn { color: #f0ad4e !important; }

.health-warnings {
  color: #f0ad4e;
  font-size: 0.8rem;
}

/* Pre-flight dialog */
.preflight-fail { color: #f44336 !important; }
.preflight-warn { color: #f0ad4e !important; }

.preflight-checks {
  margin-bottom: 1rem;
}

.preflight-item {
  display: flex;
  gap: 0.5rem;
  padding: 0.4rem 0.6rem;
  border-radius: 4px;
  margin-bottom: 0.4rem;
  font-size: 0.85rem;
  color: var(--text-secondary);
  background: var(--bg-page);
}

.preflight-item.preflight-fail { border-left: 3px solid #f44336; }
.preflight-item.preflight-warn { border-left: 3px solid #f0ad4e; }
.preflight-item.preflight-unknown { border-left: 3px solid var(--text-faint); }

.preflight-check-name {
  font-weight: 600;
  text-transform: uppercase;
  font-size: 0.75rem;
  min-width: 60px;
  color: var(--text-muted);
}

/* Restart */
.btn-restart {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  background: #2a3a5a;
  color: #8ac;
  border: none;
  padding: 0.5rem 1rem;
  border-radius: 6px;
  cursor: pointer;
  font-size: 0.85rem;
  transition: background 0.15s;
}

.btn-restart:hover { background: #3a4a6a; }
.btn-restart:disabled { opacity: 0.6; cursor: not-allowed; }

.hint-text {
  display: block;
  font-size: 0.75rem;
  color: var(--text-faint);
  margin-top: 0.3rem;
}

/* Delete */
.detail-danger {
  border-top: 1px solid var(--border);
  padding-top: 1rem;
}

.btn-danger {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  background: #5a2030;
  color: #f88;
  border: none;
  padding: 0.5rem 1rem;
  border-radius: 6px;
  cursor: pointer;
  font-size: 0.85rem;
  transition: background 0.15s;
}

.btn-danger:hover { background: #7a2840; }

/* Pending section */
.pending-section {
  margin-bottom: 2rem;
  padding: 1rem;
  background: rgba(240, 173, 78, 0.05);
  border: 1px solid rgba(240, 173, 78, 0.2);
  border-radius: 8px;
}

.pending-title {
  color: #f0ad4e;
  font-size: 0.9rem;
  text-transform: uppercase;
  letter-spacing: 0.5px;
  margin-bottom: 0.8rem;
}

.pending-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 0.8rem;
}

.pending-card {
  background: var(--bg-surface);
  border-radius: 8px;
  padding: 1rem 1.2rem;
  border: 1px solid rgba(240, 173, 78, 0.3);
}

.pending-card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 0.5rem;
}

.pending-badge {
  font-size: 0.7rem;
  font-weight: 600;
  text-transform: uppercase;
  color: #f0ad4e;
  background: rgba(240, 173, 78, 0.15);
  padding: 0.15rem 0.5rem;
  border-radius: 3px;
  letter-spacing: 0.5px;
}

.pending-card-body {
  margin-bottom: 0.8rem;
}

.pending-actions {
  display: flex;
  gap: 0.5rem;
}

.btn-approve {
  display: flex;
  align-items: center;
  gap: 0.3rem;
  background: #2d6a2e;
  color: #8f8;
  border: none;
  padding: 0.4rem 0.8rem;
  border-radius: 5px;
  cursor: pointer;
  font-size: 0.8rem;
  transition: background 0.15s;
}

.btn-approve:hover { background: #3a8a3c; }

.btn-reject {
  display: flex;
  align-items: center;
  gap: 0.3rem;
  background: #5a2030;
  color: #f88;
  border: none;
  padding: 0.4rem 0.8rem;
  border-radius: 5px;
  cursor: pointer;
  font-size: 0.8rem;
  transition: background 0.15s;
}

.btn-reject:hover { background: #7a2840; }

/* BrightSign badge */
.brightsign-badge {
  display: inline-block;
  background: #6d28d9;
  color: #fff;
  font-size: 0.65rem;
  font-weight: 600;
  padding: 0.1rem 0.4rem;
  border-radius: 3px;
  text-transform: uppercase;
  letter-spacing: 0.5px;
  margin-left: 0.4rem;
  vertical-align: middle;
}

/* MRSS feed URL */
.mrss-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}

.mrss-url-input {
  flex: 1;
  font-family: monospace;
  font-size: 0.78rem;
  background: var(--bg-page);
  border: 1px solid var(--border-strong);
  color: var(--text-secondary);
  padding: 0.35rem 0.6rem;
  border-radius: 4px;
  outline: none;
  cursor: text;
  margin-bottom: 0 !important;
}

.mrss-url-input:focus { border-color: var(--accent); }

.mrss-hint {
  font-size: 0.75rem;
  color: var(--text-ghost);
  margin-top: 0.3rem;
  margin-bottom: 0 !important;
}

/* BrightSign setup bundle */
.brightsign-setup {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  margin-bottom: 1.2rem;
}

.setup-hint {
  font-size: 0.8rem;
  color: var(--text-faint);
}

/* Device mode toggle */
.mode-toggle {
  display: flex;
  gap: 0;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  overflow: hidden;
}

.mode-btn {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 0.4rem;
  background: var(--bg-page);
  color: var(--text-muted);
  border: none;
  padding: 0.5rem 0.75rem;
  font-size: 0.85rem;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.mode-btn + .mode-btn { border-left: 1px solid var(--border-strong); }
.mode-btn:hover { background: var(--border); }
.mode-btn.active { background: var(--accent); color: #fff; }

.mode-hint {
  font-size: 0.75rem;
  color: var(--text-faint);
  margin-top: 0.4rem;
  margin-bottom: 0;
  line-height: 1.4;
}

.webapp-card-badge {
  color: #42a5f5;
}
</style>
