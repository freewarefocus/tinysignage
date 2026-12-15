/**
 * TinySignage Player — Polling Architecture with Multi-Zone Support
 *
 * Polls the server for playlist updates, caches playlist JSON in localStorage,
 * relies on browser HTTP cache for media files. Owns its own playback timer.
 * Survives indefinitely without a network connection.
 *
 * When a layout with zones is assigned, each zone runs its own independent
 * playback loop with its own dual-layer crossfade engine.
 */

(function () {
    'use strict';

    // --- Configuration ---
    const POLL_INTERVAL = 30000;      // 30s between polls
    const HEARTBEAT_INTERVAL = 60000; // 60s between heartbeats
    const MAX_VIDEO_DURATION = 300;   // 5 min cap for videos with duration=0
    const PRELOAD_AHEAD = 1;          // Number of assets to preload ahead
    const PLAYER_VERSION = '0.9.1';
    const CAPABILITY_REPORT_INTERVAL = 3600000; // 60 min
    const HEALTH_CHECK_INTERVAL = 30000;        // 30s between health checks
    const FETCH_TIMEOUT = 5000;                  // 5s timeout for server requests
    const RAF_STALE_THRESHOLD = 10000;           // 10s = DOM frozen
    const MEMORY_GRACE_PERIOD = 300000;          // 5 min after reload, skip memory checks
    const MIN_UPTIME_FOR_SCHEDULED_RESTART = 3600000; // 1hr

    // --- Persistent Player Log (ring buffer in localStorage) ---
    const LOG_STORAGE_KEY = 'tinysignage_player_log';
    const LOG_MAX_ENTRIES = 200;

    const PlayerLog = {
        _buffer: null,

        _load() {
            if (this._buffer !== null) return this._buffer;
            try {
                const raw = localStorage.getItem(LOG_STORAGE_KEY);
                this._buffer = raw ? JSON.parse(raw) : [];
            } catch {
                this._buffer = [];
            }
            return this._buffer;
        },

        _save() {
            try {
                localStorage.setItem(LOG_STORAGE_KEY, JSON.stringify(this._buffer));
            } catch {
                // Storage full — drop oldest half and retry
                if (this._buffer && this._buffer.length > 10) {
                    this._buffer = this._buffer.slice(Math.floor(this._buffer.length / 2));
                    try { localStorage.setItem(LOG_STORAGE_KEY, JSON.stringify(this._buffer)); } catch { /* give up */ }
                }
            }
        },

        _append(level, message) {
            const buf = this._load();
            buf.push({
                t: new Date().toISOString(),
                l: level,
                m: message,
            });
            // Trim to ring buffer size
            while (buf.length > LOG_MAX_ENTRIES) buf.shift();
            this._save();
        },

        info(msg) {
            console.log('[Player]', msg);
            this._append('info', msg);
        },

        warn(msg) {
            console.warn('[Player]', msg);
            this._append('warn', msg);
        },

        error(msg) {
            console.error('[Player]', msg);
            this._append('error', msg);
        },

        /** Return all entries (newest last) */
        getAll() {
            return this._load().slice();
        },

        /** Return entries as formatted text for the debug overlay */
        toText() {
            const entries = this._load();
            return entries.map(e => {
                const lvl = e.l.toUpperCase().padEnd(5);
                return `${e.t} [${lvl}] ${e.m}`;
            }).join('\n');
        },

        /** Clear the log */
        clear() {
            this._buffer = [];
            try { localStorage.removeItem(LOG_STORAGE_KEY); } catch { /* ok */ }
        },
    };

    // Base URL for split deployment — read from <meta name="server-url"> or localStorage
    function _isLoopbackUrl(url) {
        try {
            const h = new URL(url).hostname;
            return h === 'localhost' || h === '::1' || h.startsWith('127.');
        } catch { return false; }
    }
    const serverMeta = document.querySelector('meta[name="server-url"]');
    let metaUrl = (serverMeta ? serverMeta.content : '').replace(/\/+$/, '');
    // If the CMS injected a loopback server-url but we loaded from a remote
    // host, the meta tag is stale — ignore it and use our actual origin.
    if (metaUrl && _isLoopbackUrl(metaUrl) && !_isLoopbackUrl(window.location.origin)) {
        PlayerLog.warn('Ignoring loopback meta server-url on remote player: ' + metaUrl);
        metaUrl = '';
    }
    const baseUrl = metaUrl || (localStorage.getItem('tinysignage_server_url') || '').replace(/\/+$/, '');

    function apiUrl(path) {
        return baseUrl + path;
    }

    // --- State ---
    let currentLayer = 'a';
    let currentTransitionType = 'fade';
    // Per-layer in-flight transition cleanup state — lets cleanupLayer()
    // cancel a pending transitionend listener + fallback timer when a new
    // loadAsset() is called on a layer that is still mid-fade (e.g. because
    // a trigger fired mid-transition). Keys are layer element ids.
    const layerTxCleanup = {};  // { 'layer-a': { el, listener, fallbackTimer }, ... }
    let playlist = [];                // Active playlist items (main/fallback)
    let playlistHash = '';
    let currentIndex = -1;
    let settings = {};
    let pollTimer = null;
    let playbackTimer = null;
    let online = false;
    let deviceId = '';
    let deviceToken = '';
    let deviceName = localStorage.getItem('tinysignage_device_name') || '';
    let playerIp = localStorage.getItem('tinysignage_player_ip') || '';
    let startTime = Date.now();
    let heartbeatTimer = null;
    let activeOverride = null;
    let overrideExpiryTimer = null;
    let registrationBound = false;

    // --- Transition playlist state ---
    let transitionPlaylist = null;    // Bumper content between schedule changes
    let playingTransition = false;    // Whether we're currently playing a transition playlist
    let transitionIndex = -1;
    let pendingPlaylist = null;       // Main playlist to switch to after transition
    let pendingHash = '';
    let pendingSettings = {};

    // --- Web app mode state ---
    let webappMode = false;
    let webappData = null;
    let webappHash = '';
    let webappMessageHandler = null;

    // --- Multi-zone state ---
    let activeZones = [];             // Array of zone playback controllers
    let zonesActive = false;          // Whether we're in multi-zone mode

    // --- Trigger engine state ---
    let triggerFlow = null;           // Current trigger flow data from server
    let currentSourcePlaylistId = ''; // Which playlist is currently active in the flow
    let loopCount = 0;               // How many times the current playlist has looped
    let shuffleAdvanceCount = 0;     // Track advances in shuffle mode for loop detection
    let triggerTimeoutTimer = null;   // Timeout trigger timer
    let triggerKeydownHandler = null; // Reference to keydown handler for cleanup

    // --- GPIO / Joystick bridge state ---
    let gpioWebSocket = null;         // WebSocket connection to GPIO bridge
    let gpioReconnectTimer = null;    // Auto-reconnect timer
    let activeGpioBranches = [];      // Current GPIO branches for onmessage matching
    let activeJoystickBranches = [];  // Current joystick branches for onmessage matching
    const GPIO_BRIDGE_URL = (location.protocol === 'https:' ? 'wss' : 'ws') + '://localhost:8765';

    // --- Health monitor state ---
    let healthCheckTimer = null;
    let lastRafTime = Date.now();
    let rafResponsive = true;
    let serverRestartHour = null;
    let preloadImg = null;
    let rafProbeRunning = false;
    let pollInProgress = false;
    let pendingDoTxTimer = null;
    let pendingVideoTimeout = null;
    let loadGeneration = 0;           // Bumped each loadAsset; stale callbacks exit early

    // --- Video element reuse cache (Fix 2: avoid GStreamer pipeline churn) ---
    const layerVideoCache = {};       // { layerId: HTMLVideoElement }

    // --- Image element reuse cache (avoid WebKit CachedImage decode leak) ---
    const layerImageCache = {};       // { layerId: HTMLImageElement }

    // --- Webhook trigger state ---
    let lastSeenWebhookFires = {};    // { branchId: isoTimestamp } — tracks last processed webhook fire

    // --- Auth ---
    function authHeaders() {
        const headers = { 'Content-Type': 'application/json' };
        if (deviceToken) {
            headers['Authorization'] = 'Bearer ' + deviceToken;
        }
        return headers;
    }

    function timedFetch(url, options = {}, timeout = FETCH_TIMEOUT) {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), timeout);
        if (!options.signal) options.signal = controller.signal;
        return fetch(url, options).finally(() => clearTimeout(timeoutId));
    }

    function authFetch(url, options = {}) {
        if (deviceToken) {
            options.headers = options.headers || {};
            options.headers['Authorization'] = 'Bearer ' + deviceToken;
        }
        return timedFetch(url, options);
    }

    function storeCredentials(id, token, name) {
        deviceId = id;
        deviceToken = token;
        localStorage.setItem('tinysignage_device_id', id);
        localStorage.setItem('tinysignage_device_token', token);
        if (name) {
            deviceName = name;
            localStorage.setItem('tinysignage_device_name', name);
        }
    }

    function cleanUrl() {
        const url = new URL(window.location);
        url.search = '';
        history.replaceState(null, '', url);
    }

    // --- Registration ---
    function getStoredServerUrl() {
        return (localStorage.getItem('tinysignage_server_url') || '').replace(/\/+$/, '');
    }

    function storeServerUrl(url) {
        localStorage.setItem('tinysignage_server_url', url.replace(/\/+$/, ''));
    }

    function registrationApiUrl(serverUrl, path) {
        return serverUrl.replace(/\/+$/, '') + path;
    }

    function showRegistrationOverlay() {
        const overlay = document.getElementById('registration-overlay');
        overlay.classList.remove('hidden');

        const form = document.getElementById('registration-form');
        const serverInput = document.getElementById('reg-server-url');
        const nameInput = document.getElementById('reg-display-name');
        const errorEl = document.getElementById('registration-error');

        // Pre-fill server URL: stored > meta tag > current origin
        const storedUrl = getStoredServerUrl();
        serverInput.value = storedUrl || baseUrl || window.location.origin;
        // Pre-fill display name from ?name= URL param (set by launcher.py)
        const urlName = new URLSearchParams(window.location.search).get('name');
        if (urlName) nameInput.value = urlName;
        nameInput.focus();

        if (registrationBound) return;
        registrationBound = true;

        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            const serverUrl = serverInput.value.trim().replace(/\/+$/, '');
            const name = nameInput.value.trim() || 'New Display';

            if (!serverUrl) {
                errorEl.textContent = 'Server URL is required';
                errorEl.classList.remove('hidden');
                return;
            }

            errorEl.classList.add('hidden');
            const btn = form.querySelector('button');
            btn.disabled = true;
            btn.textContent = 'Registering...';

            try {
                const resp = await fetch(registrationApiUrl(serverUrl, '/api/devices/register'), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ name: name }),
                });
                if (!resp.ok) {
                    const err = await resp.json().catch(() => ({}));
                    throw new Error(err.detail || 'Registration failed');
                }
                const data = await resp.json();
                storeServerUrl(serverUrl);
                storeCredentials(data.device_id, data.token, data.device_name || name);
                cleanUrl();
                if (data.status === 'pending') {
                    hideRegistrationOverlay();
                    showPendingOverlay(data.device_name || name);
                    startPlayer();
                } else {
                    showRegistrationSuccess(data.device_name || name);
                }
            } catch (err) {
                PlayerLog.error('Registration failed: ' + err.message);
                errorEl.textContent = err.message;
                errorEl.classList.remove('hidden');
                btn.disabled = false;
                btn.textContent = 'Register Display';
            }
        });
    }

    function showRegistrationSuccess(deviceName) {
        const overlay = document.getElementById('registration-overlay');
        const inner = overlay.querySelector('.registration-card') || overlay;
        inner.innerHTML = '<div style="text-align:center;padding:2rem;">' +
            '<div style="font-size:2rem;margin-bottom:0.5rem;">&#10003;</div>' +
            '<div style="font-size:1.2rem;color:#fff;">Registered as ' +
            deviceName.replace(/</g, '&lt;').replace(/>/g, '&gt;') +
            '!</div></div>';
        overlay.classList.remove('hidden');
        setTimeout(function () {
            overlay.classList.add('hidden');
            startPlayer();
        }, 2000);
    }

    function hideRegistrationOverlay() {
        document.getElementById('registration-overlay').classList.add('hidden');
    }

    // --- Pending Overlay ---
    function showPendingOverlay(deviceName) {
        const overlay = document.getElementById('pending-overlay');
        const nameEl = document.getElementById('pending-device-name');
        if (nameEl && deviceName) {
            nameEl.textContent = deviceName;
        }
        overlay.classList.remove('hidden');
    }

    function hidePendingOverlay() {
        document.getElementById('pending-overlay').classList.add('hidden');
    }

    // --- Local bootstrap ---
    async function tryLocalBootstrap() {
        // Ask the local server for credentials for the default device (seeded
        // from config.yaml during install). Always targets localhost to satisfy
        // the server's localhost-only security check, regardless of what
        // server_url is configured (which may resolve to a network IP via mDNS).
        try {
            const localOrigin = window.location.origin;  // e.g. http://localhost:8080
            const resp = await timedFetch(localOrigin + '/api/player/bootstrap', { method: 'POST' });
            if (!resp.ok) return false;
            const data = await resp.json();
            if (data.device_id && data.token) {
                PlayerLog.info('Local bootstrap: paired as ' + (data.device_name || data.device_id));
                storeCredentials(data.device_id, data.token, data.device_name);
                return true;
            }
        } catch (e) {
            PlayerLog.warn('Local bootstrap unavailable: ' + e.message);
        }
        return false;
    }

    // --- Startup ---
    async function init() {
        const params = new URLSearchParams(window.location.search);

        const urlToken = params.get('token');
        const urlDevice = params.get('device');
        if (urlToken && urlDevice) {
            storeCredentials(urlDevice, urlToken);
            cleanUrl();
            startPlayer();
            return;
        }

        // Check stored credentials FIRST — prevents ?name= from re-registering
        // on every boot after the initial registration has already succeeded.
        const storedId = localStorage.getItem('tinysignage_device_id');
        const storedToken = localStorage.getItem('tinysignage_device_token');
        if (storedId && storedToken) {
            deviceId = storedId;
            deviceToken = storedToken;
            cleanUrl();
            startPlayer();
            return;
        }

        // Headless auto-registration: ?name= param (used by BrightSign autorun
        // and launcher.py for player-only Pi installs)
        const autoName = params.get('name');
        if (autoName) {
            const serverUrl = baseUrl || window.location.origin;
            try {
                const resp = await timedFetch(registrationApiUrl(serverUrl, '/api/devices/register'), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ name: autoName }),
                });
                if (resp.ok) {
                    const data = await resp.json();
                    storeServerUrl(serverUrl);
                    storeCredentials(data.device_id, data.token, data.device_name || autoName);
                    cleanUrl();
                    startPlayer();
                    return;
                }
            } catch (e) {
                PlayerLog.warn('Auto-registration failed: ' + e.message);
            }
            // Fall through to existing flow on failure
        }

        // Try local bootstrap before showing registration overlay
        if (await tryLocalBootstrap()) {
            startPlayer();
            return;
        }

        showRegistrationOverlay();
    }

    function startPlayer() {
        hideRegistrationOverlay();
        // One-time cleanup: remove stale trigger-state key from older builds
        localStorage.removeItem('tinysignage_trigger_state');
        loadCachedPlaylist();

        // Check for cached webapp mode
        const cachedMode = localStorage.getItem('tinysignage_mode');
        if (cachedMode === 'webapp') {
            try {
                const cachedWebapp = localStorage.getItem('tinysignage_webapp');
                if (cachedWebapp) {
                    const data = JSON.parse(cachedWebapp);
                    webappData = data.webapp;
                    webappHash = data.hash || '';
                    showWebapp(webappData);
                }
            } catch (e) {
                PlayerLog.warn('Failed to load cached webapp: ' + e);
            }
        }

        poll();
        schedulePoll();
        scheduleHeartbeat();
        scheduleCapabilityReport();
        startHealthMonitor();

        if (!webappMode && playlist.length > 0) {
            currentIndex = 0;
            playCurrentAsset();
        }
    }

    // --- Cache ---
    function loadCachedPlaylist() {
        try {
            const cached = localStorage.getItem('tinysignage_playlist');
            if (cached) {
                const data = JSON.parse(cached);
                playlist = data.items || [];
                playlistHash = data.hash || '';
                settings = data.settings || {};
                applySettings(settings);

                if (data.trigger_flow) {
                    initTriggerEngine(data.trigger_flow, data.trigger_flow.source_playlist_id, 0);
                }
            }
        } catch (e) {
            PlayerLog.warn('Failed to load cached playlist: ' + e);
        }
    }

    function cachePlaylist(data) {
        try {
            localStorage.setItem('tinysignage_playlist', JSON.stringify(data));
        } catch (e) {
            PlayerLog.warn('Failed to cache playlist: ' + e);
        }
    }

    function cacheMediaInSW(data) {
        if (!navigator.serviceWorker || !navigator.serviceWorker.controller) return;
        var mediaUrls = [];
        function extractUrls(items) {
            (items || []).forEach(function (i) {
                if (i.asset && i.asset.uri && i.asset.asset_type !== 'url') {
                    mediaUrls.push('/media/' + i.asset.uri);
                }
            });
        }
        extractUrls(data.items);
        if (data.zones) {
            data.zones.forEach(function (z) { extractUrls(z.items); });
        }
        if (mediaUrls.length > 0) {
            navigator.serviceWorker.controller.postMessage({ type: 'CACHE_MEDIA', urls: mediaUrls });
            navigator.serviceWorker.controller.postMessage({ type: 'CLEANUP_MEDIA', urls: mediaUrls });
        }
    }

    // --- Polling ---
    function schedulePoll() {
        if (pollTimer) clearTimeout(pollTimer);
        pollTimer = setTimeout(() => {
            poll();
            schedulePoll();
        }, POLL_INTERVAL);
    }

    async function poll() {
        if (pollInProgress) return;
        if (!deviceId) {
            setOnlineStatus(false);
            return;
        }

        pollInProgress = true;
        try {
            const resp = await authFetch(apiUrl(`/api/devices/${deviceId}/playlist`));
            if (resp.status === 401) {
                PlayerLog.warn('Token rejected (401), attempting re-bootstrap');
                if (await tryLocalBootstrap()) {
                    PlayerLog.info('Re-bootstrap succeeded, retrying poll');
                    return;  // Next scheduled poll will use the new token
                }
                // Remote device: keep credentials and retry on next poll.
                // A transient 401 (server restart, migration) will resolve
                // on its own; wiping credentials would brick the device
                // since there's no local bootstrap to recover from.
                if (baseUrl) {
                    PlayerLog.warn('Remote device — keeping credentials, will retry');
                    setOnlineStatus(false);
                    return;
                }
                localStorage.removeItem('tinysignage_device_id');
                localStorage.removeItem('tinysignage_device_token');
                deviceId = '';
                deviceToken = '';
                cancelPlayback();
                teardownZones();
                teardownTriggerEngine();
                showRegistrationOverlay();
                return;
            }
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const data = await resp.json();
            setOnlineStatus(true);

            // Update device name and player IP from poll
            if (data.device_name) {
                deviceName = data.device_name;
                localStorage.setItem('tinysignage_device_name', data.device_name);
            }
            if (data.player_ip) {
                playerIp = data.player_ip;
                localStorage.setItem('tinysignage_player_ip', data.player_ip);
            }

            // --- Pending approval gate ---
            if (data.status === 'pending') {
                showPendingOverlay();
                return;
            }
            // Device was approved — hide pending overlay if it was showing
            hidePendingOverlay();

            // --- Emergency override handling ---
            if (data.override) {
                if (data.override.type === 'message') {
                    showEmergencyMessage(data.override);
                    activeOverride = data.override;
                    scheduleOverrideExpiry(data.override);
                    playlistHash = data.hash;
                    cachePlaylist(data);
                    teardownZones();
                    // Hide webapp during override
                    if (webappMode) {
                        document.getElementById('webapp-container').classList.add('hidden');
                        notifyWebappOverride('override-start');
                    }
                    return;
                }
                activeOverride = data.override;
                scheduleOverrideExpiry(data.override);
            } else if (activeOverride) {
                PlayerLog.info('Override ended, resuming normal playback');
                activeOverride = null;
                if (overrideExpiryTimer) { clearTimeout(overrideExpiryTimer); overrideExpiryTimer = null; }
                hideEmergencyMessage();
                // Restore webapp if in webapp mode
                if (webappMode) {
                    document.getElementById('webapp-container').classList.remove('hidden');
                    notifyWebappOverride('override-end');
                } else if (playlist.length > 0) {
                    playCurrentAsset();
                } else {
                    showSplash();
                }
            }

            // --- Web app mode handling ---
            if (data.mode === 'webapp' && data.webapp) {
                if (data.hash !== webappHash) {
                    PlayerLog.info('Webapp updated: ' + data.hash);
                    webappHash = data.hash;
                    webappData = data.webapp;
                    // Cache webapp files via SW
                    cacheWebappInSW(data.webapp.files || []);
                    // Store in localStorage for offline
                    localStorage.setItem('tinysignage_mode', 'webapp');
                    localStorage.setItem('tinysignage_webapp', JSON.stringify(data));
                    // Tear down playlist if needed
                    if (!webappMode) {
                        cancelPlayback();
                        teardownZones();
                        teardownTriggerEngine();
                    }
                    showWebapp(data.webapp);
                }
                return;
            } else if (webappMode) {
                // Server returned playlist mode — exit webapp
                PlayerLog.info('Exiting webapp mode, resuming playlist');
                hideWebapp();
                localStorage.removeItem('tinysignage_mode');
                localStorage.removeItem('tinysignage_webapp');
                webappHash = '';
                webappData = null;
            }

            if (data.hash !== playlistHash) {
                PlayerLog.info('Playlist updated: ' + data.hash);
                const wasEmpty = playlist.length === 0;
                const hadContent = playlist.length > 0;

                hideEmergencyMessage();

                // --- Transition playlist: play bumper before switching ---
                if (hadContent && !playingTransition && data.transition_playlist
                    && data.transition_playlist.items && data.transition_playlist.items.length > 0) {
                    PlayerLog.info('Playing transition playlist before switch');
                    pendingPlaylist = data.items || [];
                    pendingHash = data.hash;
                    pendingSettings = data.settings || {};
                    transitionPlaylist = data.transition_playlist.items;
                    playingTransition = true;
                    transitionIndex = 0;
                    cancelPlayback();
                    teardownZones();
                    cachePlaylist(data);
                    playTransitionAsset();
                    return;
                }

                playlist = data.items || [];
                playlistHash = data.hash;
                settings = data.settings || {};
                applySettings(settings);
                cachePlaylist(data);
                cacheMediaInSW(data);

                // --- Multi-zone handling ---
                if (data.zones && data.zones.length > 0) {
                    setupZones(data.zones, data.items);
                    return;
                } else {
                    teardownZones();
                }

                // --- Trigger engine integration ---
                if (data.trigger_flow) {
                    initTriggerEngine(data.trigger_flow, data.trigger_flow.source_playlist_id, 0);
                    checkWebhookTriggers();
                } else if (triggerFlow) {
                    teardownTriggerEngine();
                }

                preloadAssets();

                if (wasEmpty && playlist.length > 0) {
                    currentIndex = 0;
                    playCurrentAsset();
                } else if (playlist.length === 0) {
                    showSplash();
                    cancelPlayback();
                }
            }
        } catch (e) {
            PlayerLog.warn('Poll failed: ' + e.message);
            setOnlineStatus(false);
            if (playlist.length === 0) {
                const server = baseUrl || window.location.origin;
                updateSplashStatus(
                    'Could not reach server at ' + server + '\nWill keep trying every ' + (POLL_INTERVAL / 1000) + ' seconds.'
                );
            }
        } finally {
            pollInProgress = false;
        }
    }

    // --- Settings ---
    function applySettings(s) {
        if (s.transition_duration != null) {
            document.documentElement.style.setProperty(
                '--transition-duration', s.transition_duration + 's'
            );
        }
        if (s.transition_type) {
            currentTransitionType = s.transition_type;
        }
    }

    // ===================================================================
    // WEB APP MODE
    // ===================================================================

    function cacheWebappInSW(fileUrls) {
        if (!navigator.serviceWorker || !navigator.serviceWorker.controller) return;
        if (!fileUrls || fileUrls.length === 0) return;
        navigator.serviceWorker.controller.postMessage({ type: 'CACHE_MEDIA', urls: fileUrls });
        navigator.serviceWorker.controller.postMessage({ type: 'CLEANUP_MEDIA', urls: fileUrls });
    }

    function showWebapp(webapp) {
        if (!webapp || !webapp.entry_url) return;
        webappMode = true;

        // Hide playlist layers
        const layerA = document.getElementById('layer-a');
        const layerB = document.getElementById('layer-b');
        layerA.classList.remove('active');
        layerB.classList.remove('active');
        layerA.style.display = 'none';
        layerB.style.display = 'none';
        cancelPlayback();
        teardownZones();
        hideSplash();

        // Load webapp in iframe
        const container = document.getElementById('webapp-container');
        const frame = document.getElementById('webapp-frame');
        frame.src = baseUrl + webapp.entry_url;
        container.classList.remove('hidden');

        setupWebappMessaging();
        PlayerLog.info('Webapp loaded: ' + webapp.name);
    }

    function hideWebapp() {
        webappMode = false;
        const container = document.getElementById('webapp-container');
        const frame = document.getElementById('webapp-frame');
        container.classList.add('hidden');
        frame.src = 'about:blank';

        teardownWebappMessaging();

        // Restore single-mode layers
        const layerA = document.getElementById('layer-a');
        const layerB = document.getElementById('layer-b');
        layerA.style.display = '';
        layerB.style.display = '';

        if (playlist.length > 0) {
            currentIndex = 0;
            playCurrentAsset();
        } else {
            showSplash();
        }
    }

    function setupWebappMessaging() {
        teardownWebappMessaging();
        webappMessageHandler = function (event) {
            if (!event.data || event.data.type !== 'tinysignage') return;
            switch (event.data.action) {
                case 'activity':
                    // Reset any idle timer (future feature hook)
                    break;
                case 'reload':
                    PlayerLog.info('Webapp requested reload');
                    var frame = document.getElementById('webapp-frame');
                    if (frame && webappData) frame.src = baseUrl + webappData.entry_url;
                    break;
                case 'log':
                    if (event.data.message) PlayerLog.info('Webapp: ' + event.data.message);
                    break;
            }
        };
        window.addEventListener('message', webappMessageHandler);
    }

    function teardownWebappMessaging() {
        if (webappMessageHandler) {
            window.removeEventListener('message', webappMessageHandler);
            webappMessageHandler = null;
        }
    }

    function notifyWebappOverride(action) {
        try {
            var frame = document.getElementById('webapp-frame');
            if (frame && frame.contentWindow) {
                frame.contentWindow.postMessage({ type: 'tinysignage', action: action }, '*');
            }
        } catch (e) { /* cross-origin — ok */ }
    }

    // ===================================================================
    // MULTI-ZONE ENGINE
    // Each zone gets its own dual-layer container and independent playback
    // ===================================================================

    function setupZones(zonesData, mainItems) {
        teardownZones();
        zonesActive = true;

        // Hide single-mode layers
        const layerA = document.getElementById('layer-a');
        const layerB = document.getElementById('layer-b');
        layerA.classList.remove('active');
        layerB.classList.remove('active');
        layerA.style.display = 'none';
        layerB.style.display = 'none';
        cancelPlayback();
        hideSplash();

        const container = document.getElementById('zones-container');
        container.classList.remove('hidden');
        container.innerHTML = '';

        zonesData.forEach(zone => {
            const items = zone.items && zone.items.length > 0 ? zone.items : [];
            const zoneSettings = zone.settings || settings;

            const zoneEl = document.createElement('div');
            zoneEl.className = 'zone';
            zoneEl.style.left = zone.x_percent + '%';
            zoneEl.style.top = zone.y_percent + '%';
            zoneEl.style.width = zone.width_percent + '%';
            zoneEl.style.height = zone.height_percent + '%';
            zoneEl.style.zIndex = zone.z_index || 0;
            zoneEl.dataset.zoneId = zone.id;
            zoneEl.dataset.zoneName = zone.name;

            // Dual-layer crossfade per zone
            const layerAEl = document.createElement('div');
            layerAEl.className = 'zone-layer';
            const layerBEl = document.createElement('div');
            layerBEl.className = 'zone-layer';

            zoneEl.appendChild(layerAEl);
            zoneEl.appendChild(layerBEl);
            container.appendChild(zoneEl);

            // Zone controller
            const ctrl = {
                id: zone.id,
                name: zone.name,
                el: zoneEl,
                layerA: layerAEl,
                layerB: layerBEl,
                currentLayer: 'a',
                items: items,
                currentIndex: -1,
                settings: zoneSettings,
                timer: null,
                transitionType: zoneSettings.transition_type || 'fade',
                loadGeneration: 0,
            };

            activeZones.push(ctrl);

            if (items.length > 0) {
                ctrl.currentIndex = 0;
                zonePlayAsset(ctrl);
            }
        });

        PlayerLog.info('Multi-zone mode active with ' + activeZones.length + ' zones');
    }

    function teardownZones() {
        if (!zonesActive) return;

        activeZones.forEach(ctrl => {
            if (ctrl.timer) clearTimeout(ctrl.timer);
            if (ctrl.txFallbackTimer) clearTimeout(ctrl.txFallbackTimer);
            zoneCleanupLayer(ctrl.layerA);
            zoneCleanupLayer(ctrl.layerB);
            destroyCachedVideo(ctrl.layerA);
            destroyCachedVideo(ctrl.layerB);
            destroyCachedImage(ctrl.layerA);
            destroyCachedImage(ctrl.layerB);
        });
        activeZones = [];
        zonesActive = false;

        const container = document.getElementById('zones-container');
        container.classList.add('hidden');
        container.innerHTML = '';

        // Restore single-mode layers
        const layerA = document.getElementById('layer-a');
        const layerB = document.getElementById('layer-b');
        layerA.style.display = '';
        layerB.style.display = '';
    }

    function zonePlayAsset(ctrl) {
        if (ctrl.items.length === 0) return;

        if (ctrl.currentIndex >= ctrl.items.length) ctrl.currentIndex = 0;
        if (ctrl.currentIndex < 0) ctrl.currentIndex = ctrl.items.length - 1;

        const item = ctrl.items[ctrl.currentIndex];
        const asset = item.asset;
        if (!asset) {
            zoneAdvance(ctrl);
            return;
        }

        zoneLoadAsset(ctrl, item);

        const duration = zoneGetDuration(ctrl, item);
        if (ctrl.timer) clearTimeout(ctrl.timer);
        ctrl.timer = setTimeout(() => zoneAdvance(ctrl), duration * 1000);
    }

    function zoneGetDuration(ctrl, item) {
        const asset = item.asset || item;
        if (item.duration != null && item.duration > 0) {
            return item.duration;
        }
        if (asset.duration === 0 && asset.asset_type === 'video') {
            return MAX_VIDEO_DURATION;
        }
        return asset.duration || ctrl.settings.default_duration || settings.default_duration || 10;
    }

    function zoneAdvance(ctrl) {
        if (ctrl.timer) { clearTimeout(ctrl.timer); ctrl.timer = null; }
        if (ctrl.settings.shuffle && ctrl.items.length > 1) {
            let next;
            do { next = Math.floor(Math.random() * ctrl.items.length); } while (next === ctrl.currentIndex);
            ctrl.currentIndex = next;
        } else {
            ctrl.currentIndex++;
            if (ctrl.currentIndex >= ctrl.items.length) ctrl.currentIndex = 0;
        }
        zonePlayAsset(ctrl);
    }

    function zoneLoadAsset(ctrl, item) {
        const asset = item.asset || item;
        const gen = ++ctrl.loadGeneration;
        const isLayerA = ctrl.currentLayer === 'a';
        const nextLayer = isLayerA ? ctrl.layerB : ctrl.layerA;
        const outLayer = isLayerA ? ctrl.layerA : ctrl.layerB;

        zoneCleanupLayer(nextLayer);
        nextLayer.style.visibility = 'visible';
        nextLayer.style.transform = '';

        const transition = getEffectiveTransition(item);
        const doTx = () => zoneDoTransition(ctrl, nextLayer, outLayer, isLayerA ? 'b' : 'a', transition);

        let element;
        if (asset.asset_type === 'image') {
            element = getOrCreateImage(nextLayer);
            element.onload = () => { if (gen !== ctrl.loadGeneration) return; nextLayer._doTxTimer = setTimeout(doTx, 300); };
            element.onerror = () => { if (gen !== ctrl.loadGeneration) return; nextLayer._doTxTimer = setTimeout(doTx, 300); };
            element.src = `${baseUrl}/media/${asset.uri}`;
        } else if (asset.asset_type === 'video') {
            element = getOrCreateVideo(nextLayer);
            element.autoplay = true;
            element.muted = false;
            element.playsInline = true;
            element.loop = false;
            const videoLoadTimeout = setTimeout(() => {
                if (gen !== ctrl.loadGeneration) return;
                if (element.readyState < 2) {
                    PlayerLog.warn('Video load timeout (zone): ' + asset.uri);
                    element.oncanplay = null;
                    element.onerror = null;
                    element.onended = null;
                    zoneAdvance(ctrl);
                }
            }, 10000);
            nextLayer._videoLoadTimer = videoLoadTimeout;
            element.oncanplay = () => {
                if (gen !== ctrl.loadGeneration) return;
                element.oncanplay = null;
                clearTimeout(videoLoadTimeout);
                nextLayer._doTxTimer = setTimeout(doTx, 300);
            };
            element.onerror = () => { if (gen !== ctrl.loadGeneration) return; clearTimeout(videoLoadTimeout); zoneAdvance(ctrl); };
            element.onended = () => { if (gen !== ctrl.loadGeneration) return; zoneAdvance(ctrl); };
            element.src = `${baseUrl}/media/${asset.uri}`;
        } else if (asset.asset_type === 'html') {
            element = document.createElement('iframe');
            element.onload = () => { if (gen !== ctrl.loadGeneration) return; nextLayer._doTxTimer = setTimeout(doTx, 300); };
            element.src = `${baseUrl}/media/${asset.uri}`;
            element.sandbox = 'allow-scripts allow-same-origin';
        } else if (asset.asset_type === 'url') {
            element = document.createElement('iframe');
            element.onload = () => { if (gen !== ctrl.loadGeneration) return; nextLayer._doTxTimer = setTimeout(doTx, 500); };
            element.src = asset.uri;
            element.sandbox = 'allow-scripts allow-same-origin';
        }

        if (element) {
            if (element.tagName === 'IMG' || element.tagName === 'VIDEO') {
                element.style.objectFit = getEffectiveObjectFit(item, ctrl.settings);
            }
            nextLayer.appendChild(element);
            applyZoneEffect(nextLayer, item, ctrl);
        }
    }

    function zoneDoTransition(ctrl, inLayer, outLayer, newCurrentId, transition) {
        const inContent = inLayer.querySelector('video, img, iframe');
        const outContent = outLayer.querySelector('video, img, iframe');
        const isVideoToVideo = inContent?.tagName === 'VIDEO' && outContent?.tagName === 'VIDEO';

        const txType = transition ? transition.type : ctrl.transitionType;
        const txDuration = transition ? transition.duration : null;
        const useCut = txType === 'cut' || isVideoToVideo;

        if (useCut) {
            inLayer.style.transition = 'none';
            outLayer.style.transition = 'none';
            inLayer.classList.add('active');
            outLayer.classList.remove('active');
            zoneCleanupLayer(outLayer);
            requestAnimationFrame(() => {
                inLayer.style.transition = '';
                outLayer.style.transition = '';
            });
        } else if (txType === 'slide') {
            const dur = txDuration != null ? txDuration : 1;
            inLayer.classList.add('slide-transition', 'slide-ready');
            outLayer.classList.add('slide-transition');
            if (txDuration != null) {
                inLayer.style.setProperty('--transition-duration', txDuration + 's');
                outLayer.style.setProperty('--transition-duration', txDuration + 's');
            }
            void inLayer.offsetWidth;
            inLayer.classList.remove('slide-ready');
            inLayer.classList.add('slide-in');
            outLayer.classList.add('slide-out');
            const cleanSlide = () => {
                outLayer.removeEventListener('transitionend', cleanSlide);
                if (ctrl.txFallbackTimer) { clearTimeout(ctrl.txFallbackTimer); ctrl.txFallbackTimer = null; }
                outLayer._txCleanup = null;
                inLayer.classList.remove('slide-transition', 'slide-in');
                outLayer.classList.remove('slide-transition', 'slide-out');
                inLayer.style.removeProperty('--transition-duration');
                outLayer.style.removeProperty('--transition-duration');
                inLayer.classList.add('active');
                outLayer.classList.remove('active');
                zoneCleanupLayer(outLayer);
            };
            outLayer.addEventListener('transitionend', cleanSlide);
            if (ctrl.txFallbackTimer) clearTimeout(ctrl.txFallbackTimer);
            ctrl.txFallbackTimer = setTimeout(cleanSlide, (dur + 0.5) * 1000);
            outLayer._txCleanup = { listener: cleanSlide, fallbackTimer: ctrl.txFallbackTimer };
        } else {
            if (txDuration != null) {
                inLayer.style.transitionDuration = txDuration + 's';
                outLayer.style.transitionDuration = txDuration + 's';
            }
            inLayer.classList.add('active');
            outLayer.classList.remove('active');
            const onEnd = () => {
                outLayer.removeEventListener('transitionend', onEnd);
                if (ctrl.txFallbackTimer) { clearTimeout(ctrl.txFallbackTimer); ctrl.txFallbackTimer = null; }
                outLayer._txCleanup = null;
                zoneCleanupLayer(outLayer);
                inLayer.style.transitionDuration = '';
                outLayer.style.transitionDuration = '';
            };
            outLayer.addEventListener('transitionend', onEnd);
            const dur = txDuration != null ? txDuration : 1;
            if (ctrl.txFallbackTimer) clearTimeout(ctrl.txFallbackTimer);
            ctrl.txFallbackTimer = setTimeout(() => {
                outLayer.removeEventListener('transitionend', onEnd);
                outLayer._txCleanup = null;
                zoneCleanupLayer(outLayer);
                inLayer.style.transitionDuration = '';
                outLayer.style.transitionDuration = '';
            }, (dur + 0.5) * 1000);
            outLayer._txCleanup = { listener: onEnd, fallbackTimer: ctrl.txFallbackTimer };
        }

        ctrl.currentLayer = newCurrentId;
    }

    function zoneCleanupLayer(layer) {
        if (layer._doTxTimer) { clearTimeout(layer._doTxTimer); layer._doTxTimer = null; }
        if (layer._videoLoadTimer) { clearTimeout(layer._videoLoadTimer); layer._videoLoadTimer = null; }
        // Cancel any in-flight transition cleanup on this layer so a stale
        // transitionend (or fallback timer) from a previous crossfade cannot
        // fire after new content has been loaded — mirrors single-mode
        // layerTxCleanup logic.
        if (layer._txCleanup) {
            layer.removeEventListener('transitionend', layer._txCleanup.listener);
            clearTimeout(layer._txCleanup.fallbackTimer);
            layer._txCleanup = null;
        }
        releaseVideoFromLayer(layer);
        releaseImageFromLayer(layer);
        const iframe = layer.querySelector('iframe');
        if (iframe) {
            iframe.onload = null;
            iframe.src = 'about:blank';
            iframe.srcdoc = '';
        }
        layer.innerHTML = '';
        layer.style.visibility = 'hidden';
        layer.style.transform = 'none';
    }

    // ===================================================================
    // SINGLE-MODE PLAYBACK (original dual-layer engine)
    // ===================================================================

    function playCurrentAsset() {
        if (playlist.length === 0) {
            showSplash();
            return;
        }

        if (currentIndex >= playlist.length) currentIndex = 0;
        if (currentIndex < 0) currentIndex = playlist.length - 1;

        const item = playlist[currentIndex];
        const asset = item.asset;
        if (!asset) {
            advance();
            return;
        }

        loadAsset(item);

        const duration = getAssetDuration(item);
        cancelPlayback();
        playbackTimer = setTimeout(() => advance(), duration * 1000);
    }

    function getAssetDuration(item) {
        const asset = item.asset || item;
        // Item-level duration override takes precedence
        if (item.duration != null && item.duration > 0) {
            return item.duration;
        }
        if (asset.duration === 0 && asset.asset_type === 'video') {
            return MAX_VIDEO_DURATION;
        }
        return asset.duration || settings.default_duration || 10;
    }

    function advance() {
        cancelPlayback();
        if (settings.shuffle && playlist.length > 1) {
            let next;
            do { next = Math.floor(Math.random() * playlist.length); } while (next === currentIndex);
            currentIndex = next;
            // Track shuffle advances to detect logical loop completion
            if (triggerFlow && playlist.length > 0) {
                shuffleAdvanceCount++;
                if (shuffleAdvanceCount >= playlist.length) {
                    shuffleAdvanceCount = 0;
                    if (checkLoopCount()) return;
                }
            }
        } else {
            currentIndex++;
            if (currentIndex >= playlist.length) {
                currentIndex = 0;
                // Playlist wrapped — check loop count triggers
                if (triggerFlow && checkLoopCount()) return;
            }
        }
        playCurrentAsset();
    }

    function cancelPlayback() {
        if (playbackTimer) {
            clearTimeout(playbackTimer);
            playbackTimer = null;
        }
    }

    // --- Per-item → per-playlist → global object-fit cascade ---
    function getEffectiveObjectFit(item, zoneSettings) {
        if (item.object_fit) return item.object_fit;
        const s = zoneSettings || settings;
        if (s.object_fit) return s.object_fit;
        return 'contain';
    }

    // --- Per-item → per-asset → global transition cascade ---
    function getEffectiveTransition(item) {
        const asset = item.asset || item;
        const type = item.transition_type || asset.transition_type || currentTransitionType;
        const duration = (item.transition_duration != null)
            ? item.transition_duration
            : (asset.transition_duration != null)
                ? asset.transition_duration
                : (settings.transition_duration != null ? settings.transition_duration : 1);
        return { type, duration };
    }

    // --- Motion Effects (Ken Burns) ---
    const EFFECT_PRESETS = ['zoom-in', 'zoom-out', 'pan-left', 'pan-right', 'pan-up', 'pan-down'];

    function getEffectiveEffect(item, zoneSettings) {
        if (item.effect) return item.effect;
        const s = zoneSettings || settings;
        if (s.effect) return s.effect;
        return 'none';
    }

    function resolveEffect(name) {
        if (name === 'random') {
            return EFFECT_PRESETS[Math.floor(Math.random() * EFFECT_PRESETS.length)];
        }
        return name;
    }

    function applyEffect(layer, item, zoneSettings) {
        const asset = item.asset || item;
        if (asset.asset_type !== 'image') return;

        const effectName = getEffectiveEffect(item, zoneSettings);
        if (!effectName || effectName === 'none') return;

        const resolved = resolveEffect(effectName);
        const img = layer.querySelector('img');
        if (!img) return;

        const duration = getAssetDuration(item);
        img.classList.add('has-effect');
        img.style.animationName = 'fx-' + resolved;
        img.style.animationDuration = duration + 's';
    }

    function applyZoneEffect(layer, item, ctrl) {
        const asset = item.asset || item;
        if (asset.asset_type !== 'image') return;

        const effectName = getEffectiveEffect(item, ctrl.settings);
        if (!effectName || effectName === 'none') return;

        const resolved = resolveEffect(effectName);
        const img = layer.querySelector('img');
        if (!img) return;

        const duration = zoneGetDuration(ctrl, item);
        img.classList.add('has-effect');
        img.style.animationName = 'fx-' + resolved;
        img.style.animationDuration = duration + 's';
    }

    // --- Asset Loading ---
    function loadAsset(item) {
        const asset = item.asset || item;
        const gen = ++loadGeneration;
        const nextLayerId = currentLayer === 'a' ? 'b' : 'a';
        const nextLayer = document.getElementById(`layer-${nextLayerId}`);
        const currentLayerEl = document.getElementById(`layer-${currentLayer}`);

        cleanupLayer(nextLayer);
        nextLayer.style.visibility = 'visible';
        nextLayer.style.transform = '';

        const transition = getEffectiveTransition(item);
        const doTx = () => doTransition(nextLayer, currentLayerEl, nextLayerId, transition);

        let element;
        if (asset.asset_type === 'image') {
            element = getOrCreateImage(nextLayer);
            element.onload = () => { if (gen !== loadGeneration) return; pendingDoTxTimer = setTimeout(doTx, 300); };
            element.onerror = () => {
                if (gen !== loadGeneration) return;
                PlayerLog.error('Image load failed: ' + asset.uri);
                pendingDoTxTimer = setTimeout(doTx, 300);
            };
            element.src = `${baseUrl}/media/${asset.uri}`;
        } else if (asset.asset_type === 'video') {
            element = getOrCreateVideo(nextLayer);
            element.autoplay = true;
            element.muted = false;
            element.playsInline = true;
            element.loop = false;

            const videoLoadTimeout = setTimeout(() => {
                if (gen !== loadGeneration) return;
                if (element.readyState < 2) {
                    PlayerLog.error('Video load timeout: ' + asset.uri);
                    element.oncanplay = null;
                    element.onerror = null;
                    element.onended = null;
                    advance();
                }
            }, 10000);
            pendingVideoTimeout = videoLoadTimeout;

            element.oncanplay = () => {
                if (gen !== loadGeneration) return;
                element.oncanplay = null;
                clearTimeout(videoLoadTimeout);
                pendingDoTxTimer = setTimeout(doTx, 300);
            };

            element.onerror = () => {
                if (gen !== loadGeneration) return;
                clearTimeout(videoLoadTimeout);
                PlayerLog.error('Video load failed: ' + asset.uri);
                advance();
            };

            element.onended = () => {
                if (gen !== loadGeneration) return;
                advance();
            };

            element.src = `${baseUrl}/media/${asset.uri}`;
        } else if (asset.asset_type === 'html') {
            element = document.createElement('iframe');
            element.onload = () => { if (gen !== loadGeneration) return; pendingDoTxTimer = setTimeout(doTx, 300); };
            element.src = `${baseUrl}/media/${asset.uri}`;
            element.sandbox = 'allow-scripts allow-same-origin';
        } else if (asset.asset_type === 'url') {
            element = document.createElement('iframe');
            element.onload = () => { if (gen !== loadGeneration) return; pendingDoTxTimer = setTimeout(doTx, 500); };
            element.src = asset.uri;
            element.sandbox = 'allow-scripts allow-same-origin';
        }

        if (element) {
            if (element.tagName === 'IMG' || element.tagName === 'VIDEO') {
                element.style.objectFit = getEffectiveObjectFit(item);
            }
            nextLayer.appendChild(element);
            applyEffect(nextLayer, item);
        }
    }

    // --- Preloading ---
    function preloadAssets() {
        for (let i = 0; i < Math.min(PRELOAD_AHEAD, playlist.length); i++) {
            const idx = (currentIndex + 1 + i) % playlist.length;
            const asset = playlist[idx]?.asset;
            if (!asset) continue;

            if (asset.asset_type === 'image') {
                if (!preloadImg) preloadImg = new Image();
                preloadImg.src = '';                              // release previous decode buffer
                preloadImg.src = `${baseUrl}/media/${asset.uri}`;
            }
        }
    }

    // --- Transitions ---
    function doTransition(inLayer, outLayer, newCurrentId, transition) {
        hideSplash();

        const inContent = inLayer.querySelector('video, img, iframe');
        const outContent = outLayer.querySelector('video, img, iframe');

        const isVideoToVideo = (
            inContent?.tagName === 'VIDEO' &&
            outContent?.tagName === 'VIDEO'
        );

        const txType = transition ? transition.type : currentTransitionType;
        const txDuration = transition ? transition.duration : null;
        const useCut = txType === 'cut' || isVideoToVideo;

        if (useCut) {
            inLayer.style.transition = 'none';
            outLayer.style.transition = 'none';
            inLayer.classList.add('active');
            outLayer.classList.remove('active');
            cleanupLayer(outLayer);
            requestAnimationFrame(() => {
                inLayer.style.transition = '';
                outLayer.style.transition = '';
            });
        } else if (txType === 'slide') {
            const duration = txDuration != null
                ? txDuration
                : (parseFloat(
                    getComputedStyle(document.documentElement)
                        .getPropertyValue('--transition-duration')
                ) || 1);
            // Set up: incoming layer off-screen right, both visible
            inLayer.classList.add('slide-transition', 'slide-ready');
            outLayer.classList.add('slide-transition');
            if (txDuration != null) {
                inLayer.style.setProperty('--transition-duration', txDuration + 's');
                outLayer.style.setProperty('--transition-duration', txDuration + 's');
            }
            // Force layout so the starting position is applied before animating
            void inLayer.offsetWidth;
            // Animate: incoming slides in, outgoing slides out
            inLayer.classList.remove('slide-ready');
            inLayer.classList.add('slide-in');
            outLayer.classList.add('slide-out');
            const cleanSlide = () => {
                outLayer.removeEventListener('transitionend', cleanSlide);
                inLayer.classList.remove('slide-transition', 'slide-in');
                outLayer.classList.remove('slide-transition', 'slide-out');
                inLayer.style.removeProperty('--transition-duration');
                outLayer.style.removeProperty('--transition-duration');
                inLayer.classList.add('active');
                outLayer.classList.remove('active');
                cleanupLayer(outLayer);
            };
            outLayer.addEventListener('transitionend', cleanSlide);
            const slideFallbackTimer = setTimeout(() => {
                cleanSlide();
                delete layerTxCleanup[outLayer.id];
            }, (duration + 0.5) * 1000);
            layerTxCleanup[outLayer.id] = {
                el: outLayer,
                listener: cleanSlide,
                fallbackTimer: slideFallbackTimer,
            };
        } else {
            if (txDuration != null) {
                inLayer.style.transitionDuration = txDuration + 's';
                outLayer.style.transitionDuration = txDuration + 's';
            }

            inLayer.classList.add('active');
            outLayer.classList.remove('active');
            const onTransitionEnd = () => {
                outLayer.removeEventListener('transitionend', onTransitionEnd);
                cleanupLayer(outLayer);
                inLayer.style.transitionDuration = '';
                outLayer.style.transitionDuration = '';
            };
            outLayer.addEventListener('transitionend', onTransitionEnd);
            const duration = txDuration != null
                ? txDuration
                : (parseFloat(
                    getComputedStyle(document.documentElement)
                        .getPropertyValue('--transition-duration')
                ) || 1);
            const fadeFallbackTimer = setTimeout(() => {
                outLayer.removeEventListener('transitionend', onTransitionEnd);
                cleanupLayer(outLayer);
                inLayer.style.transitionDuration = '';
                outLayer.style.transitionDuration = '';
                delete layerTxCleanup[outLayer.id];
            }, (duration + 0.5) * 1000);
            layerTxCleanup[outLayer.id] = {
                el: outLayer,
                listener: onTransitionEnd,
                fallbackTimer: fadeFallbackTimer,
            };
        }

        currentLayer = newCurrentId;
    }

    // --- Cleanup ---
    function cleanupLayer(layer) {
        if (pendingDoTxTimer) { clearTimeout(pendingDoTxTimer); pendingDoTxTimer = null; }
        if (pendingVideoTimeout) { clearTimeout(pendingVideoTimeout); pendingVideoTimeout = null; }
        releaseVideoFromLayer(layer);
        releaseImageFromLayer(layer);
        const iframe = layer.querySelector('iframe');
        if (iframe) {
            iframe.onload = null;
            // Navigate to about:blank first to trigger proper context unload
            // and GC of the iframe's JS/DOM context.
            iframe.src = 'about:blank';
            iframe.srcdoc = '';
        }
        // Cancel any in-flight transition cleanup on this layer so a stale
        // transitionend (or fallback timer) from a previous crossfade cannot
        // fire after we have appended the next slide's element — the race
        // that caused blank-first-slide when a trigger fired mid-fade.
        const pending = layerTxCleanup[layer.id];
        if (pending) {
            layer.removeEventListener('transitionend', pending.listener);
            clearTimeout(pending.fallbackTimer);
            delete layerTxCleanup[layer.id];
        }
        // Reset inline transition state so a follow-up doTransition starts clean.
        // .active is intentionally NOT stripped — doTransition owns that class
        // and removing it here would visually blink the current content.
        layer.style.transitionDuration = '';
        layer.style.removeProperty('--transition-duration');
        layer.style.transform = 'none';
        layer.classList.remove('slide-transition', 'slide-in', 'slide-out', 'slide-ready');
        layer.innerHTML = '';
        layer.style.visibility = 'hidden';
    }

    // --- Element Reuse Helpers ---
    function _layerCacheKey(layer) {
        if (layer.id) return layer.id;
        if (!layer._cacheKey) layer._cacheKey = 'zone-' + Math.random().toString(36).slice(2, 10);
        return layer._cacheKey;
    }

    function getOrCreateVideo(layer) {
        const key = _layerCacheKey(layer);
        let video = layerVideoCache[key];
        if (video) {
            // Reset for reuse
            video.onended = null;
            video.onerror = null;
            video.oncanplay = null;
            video.pause();
            video.removeAttribute('src');
            video.srcObject = null;
            while (video.firstChild) video.removeChild(video.firstChild);
            video.load();  // Release any residual GStreamer pipeline before reuse
            // Detach from old parent if still in DOM
            if (video.parentNode) video.parentNode.removeChild(video);
            return video;
        }
        video = document.createElement('video');
        layerVideoCache[key] = video;
        return video;
    }

    function releaseVideoFromLayer(layer) {
        const key = _layerCacheKey(layer);
        const video = layerVideoCache[key];
        if (!video) {
            // Fallback: clean any non-cached video in the layer (e.g. from before cache existed)
            const orphan = layer.querySelector('video');
            if (orphan) {
                orphan.onended = null;
                orphan.onerror = null;
                orphan.oncanplay = null;
                orphan.pause();
                orphan.removeAttribute('src');
                orphan.srcObject = null;
                while (orphan.firstChild) orphan.removeChild(orphan.firstChild);
                orphan.load();
                orphan.remove();
            }
            return;
        }
        video.onended = null;
        video.onerror = null;
        video.oncanplay = null;
        video.pause();
        video.removeAttribute('src');
        video.srcObject = null;
        while (video.firstChild) video.removeChild(video.firstChild);
        video.load();  // Release GStreamer pipeline / decoded frame buffers
        if (video.parentNode) video.parentNode.removeChild(video);
    }

    function destroyCachedVideo(layer) {
        const key = _layerCacheKey(layer);
        const video = layerVideoCache[key];
        if (!video) return;
        video.onended = null;
        video.onerror = null;
        video.oncanplay = null;
        video.pause();
        video.removeAttribute('src');
        video.srcObject = null;
        while (video.firstChild) video.removeChild(video.firstChild);
        video.load();
        if (video.parentNode) video.parentNode.removeChild(video);
        delete layerVideoCache[key];
    }

    function getOrCreateImage(layer) {
        const key = _layerCacheKey(layer);
        let img = layerImageCache[key];
        if (img) {
            // Reset for reuse
            img.onload = null;
            img.onerror = null;
            img.classList.remove('has-effect');
            img.style.animationName = '';
            img.style.animationDuration = '';
            img.style.objectFit = '';
            img.src = '';
            // Detach from old parent if still in DOM
            if (img.parentNode) img.parentNode.removeChild(img);
            return img;
        }
        img = document.createElement('img');
        layerImageCache[key] = img;
        return img;
    }

    function releaseImageFromLayer(layer) {
        const key = _layerCacheKey(layer);
        const img = layerImageCache[key];
        if (!img) {
            // Fallback: clean any non-cached image in the layer
            const orphan = layer.querySelector('img');
            if (orphan) {
                orphan.onload = null;
                orphan.onerror = null;
                orphan.classList.remove('has-effect');
                orphan.style.animationName = '';
                orphan.src = '';
                orphan.remove();
            }
            return;
        }
        img.onload = null;
        img.onerror = null;
        img.classList.remove('has-effect');
        img.style.animationName = '';
        img.style.animationDuration = '';
        img.style.objectFit = '';
        img.src = '';
        if (img.parentNode) img.parentNode.removeChild(img);
    }

    function destroyCachedImage(layer) {
        const key = _layerCacheKey(layer);
        const img = layerImageCache[key];
        if (!img) return;
        img.onload = null;
        img.onerror = null;
        img.src = '';
        if (img.parentNode) img.parentNode.removeChild(img);
        delete layerImageCache[key];
    }

    // --- Status ---
    function setOnlineStatus(isOnline) {
        if (online !== isOnline) {
            PlayerLog.info(isOnline ? 'Connection restored' : 'Connection lost — playing from cache');
        }
        online = isOnline;
        const indicator = document.getElementById('status-indicator');
        if (indicator) {
            indicator.className = isOnline ? 'status-online' : 'status-offline';
            indicator.title = isOnline ? 'Connected' : 'Offline — playing from cache';
        }
    }

    function showSplash() {
        document.getElementById('splash').classList.remove('hidden');
        var nameEl = document.getElementById('splash-name');
        var ipEl = document.getElementById('splash-ip');
        if (nameEl) nameEl.textContent = deviceName || '';
        if (ipEl) ipEl.textContent = playerIp || '';
    }

    function updateSplashStatus(message) {
        var el = document.getElementById('splash-status');
        if (el) el.textContent = message;
    }

    function hideSplash() {
        document.getElementById('splash').classList.add('hidden');
    }

    // --- Health Monitor ---
    function startRafProbe() {
        if (rafProbeRunning) return;
        rafProbeRunning = true;
        function tick() {
            lastRafTime = Date.now();
            rafResponsive = true;
            setTimeout(() => requestAnimationFrame(tick), 1000);
        }
        requestAnimationFrame(tick);
    }

    function startHealthMonitor() {
        // Load cached health settings from localStorage
        try {
            const cachedHour = localStorage.getItem('tinysignage_restart_hour');
            if (cachedHour !== null) serverRestartHour = cachedHour === 'null' ? null : parseInt(cachedHour, 10);
        } catch { /* ok */ }

        startRafProbe();

        if (healthCheckTimer) clearInterval(healthCheckTimer);
        healthCheckTimer = setInterval(runHealthCheck, HEALTH_CHECK_INTERVAL);
    }

    function runHealthCheck() {
        const uptimeMs = Date.now() - startTime;

        // Responsiveness check
        if (Date.now() - lastRafTime > RAF_STALE_THRESHOLD) {
            rafResponsive = false;
            PlayerLog.warn('Health: rAF stale for ' + Math.round((Date.now() - lastRafTime) / 1000) + 's');
            gracefulReload('unresponsive');
            return;
        }

        // Scheduled restart (skip when offline — reload would disrupt cached playback)
        if (serverRestartHour !== null && uptimeMs > MIN_UPTIME_FOR_SCHEDULED_RESTART && online) {
            const currentHour = new Date().getHours();
            if (currentHour === serverRestartHour) {
                PlayerLog.info('Health: scheduled restart (hour=' + serverRestartHour + ')');
                gracefulReload('scheduled');
                return;
            }
        }
    }

    function gracefulReload(reason, retries) {
        if (retries === undefined) retries = 0;
        // Check if a crossfade is in flight
        if (Object.keys(layerTxCleanup).length > 0 && retries < 5) {
            setTimeout(function () { gracefulReload(reason, retries + 1); }, 1000);
            return;
        }
        PlayerLog.info('Reloading player: ' + reason + (retries > 0 ? ' (waited ' + retries + 's for crossfade)' : ''));
        location.reload();
    }

    // --- Heartbeat ---
    function scheduleHeartbeat() {
        if (heartbeatTimer) clearInterval(heartbeatTimer);
        sendHeartbeat();
        heartbeatTimer = setInterval(sendHeartbeat, HEARTBEAT_INTERVAL);
    }

    async function sendHeartbeat() {
        if (!deviceId) return;
        try {
            const payload = {
                device_id: deviceId,
                player_time: new Date().toISOString(),
                player_timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
                player_version: PLAYER_VERSION,
                player_type: /BrightSign/i.test(navigator.userAgent) ? 'brightsign'
                           : /TinySignageApp/i.test(navigator.userAgent) ? 'android'
                           : 'browser',
                uptime_seconds: Math.round((Date.now() - startTime) / 1000),
                dom_responsive: rafResponsive,
            };

            // Include memory telemetry if available
            if (performance.memory) {
                payload.js_heap_used_mb = Math.round(performance.memory.usedJSHeapSize / (1024 * 1024));
                payload.js_heap_total_mb = Math.round(performance.memory.totalJSHeapSize / (1024 * 1024));
            } else {
                payload.js_heap_used_mb = null;
            }

            const resp = await authFetch(apiUrl('/api/player/heartbeat'), {
                method: 'POST',
                headers: authHeaders(),
                body: JSON.stringify(payload),
            });

            // Process heartbeat response
            if (resp.ok) {
                const data = await resp.json();

                // Server-requested restart
                if (data.restart === true) {
                    PlayerLog.info('Server requested player restart');
                    gracefulReload('server-requested');
                    return;
                }

                // Cache health settings
                if (data.restart_hour !== undefined) {
                    serverRestartHour = data.restart_hour;
                    try { localStorage.setItem('tinysignage_restart_hour', String(data.restart_hour)); } catch { /* ok */ }
                }
            }

            // Upload player log alongside heartbeat (fire-and-forget)
            uploadPlayerLog();
        } catch (e) {
            PlayerLog.warn('Heartbeat failed: ' + e.message);
        }
    }

    async function uploadPlayerLog() {
        if (!deviceId) return;
        try {
            const entries = PlayerLog.getAll();
            if (entries.length === 0) return;
            const resp = await authFetch(apiUrl('/api/devices/' + deviceId + '/player-log'), {
                method: 'POST',
                headers: authHeaders(),
                body: JSON.stringify({ entries: entries }),
            });
            if (resp && resp.body) resp.body.cancel();
        } catch (e) {
            // Don't log this to PlayerLog to avoid recursion-like noise
        }
    }

    // --- Emergency Override ---
    function showEmergencyMessage(override) {
        const overlay = document.getElementById('emergency-overlay');
        const messageEl = document.getElementById('emergency-message');
        const nameEl = document.getElementById('emergency-name');

        const escaped = override.message
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
        messageEl.innerHTML = escaped;
        nameEl.textContent = override.name || '';

        overlay.classList.remove('hidden');
        hideSplash();
        cancelPlayback();
    }

    function hideEmergencyMessage() {
        const overlay = document.getElementById('emergency-overlay');
        overlay.classList.add('hidden');
    }

    function scheduleOverrideExpiry(override) {
        if (overrideExpiryTimer) {
            clearTimeout(overrideExpiryTimer);
            overrideExpiryTimer = null;
        }
        if (!override || !override.expires_at) return;
        const expiresAt = new Date(override.expires_at.endsWith('Z') ? override.expires_at : override.expires_at + 'Z');
        const msUntilExpiry = expiresAt.getTime() - Date.now();
        if (msUntilExpiry <= 0) {
            PlayerLog.info('Override already expired client-side, clearing');
            activeOverride = null;
            hideEmergencyMessage();
            if (playlist.length > 0) { playCurrentAsset(); } else { showSplash(); }
            return;
        }
        overrideExpiryTimer = setTimeout(() => {
            PlayerLog.info('Override expired client-side, clearing');
            activeOverride = null;
            hideEmergencyMessage();
            overrideExpiryTimer = null;
            if (playlist.length > 0) { playCurrentAsset(); } else { showSplash(); }
        }, msUntilExpiry);
    }

    // ===================================================================
    // TRANSITION PLAYLIST PLAYBACK
    // Plays bumper/transition content once, then switches to the pending
    // scheduled playlist.
    // ===================================================================

    function playTransitionAsset() {
        if (!playingTransition || !transitionPlaylist || transitionPlaylist.length === 0) {
            finishTransition();
            return;
        }

        if (transitionIndex >= transitionPlaylist.length) {
            finishTransition();
            return;
        }

        const item = transitionPlaylist[transitionIndex];
        const asset = item.asset;
        if (!asset) {
            transitionIndex++;
            playTransitionAsset();
            return;
        }

        loadAsset(item);

        const duration = getAssetDuration(item);
        cancelPlayback();
        playbackTimer = setTimeout(() => {
            transitionIndex++;
            playTransitionAsset();
        }, duration * 1000);
    }

    function finishTransition() {
        PlayerLog.info('Transition playlist complete, switching to new content');
        playingTransition = false;
        transitionPlaylist = null;
        transitionIndex = -1;

        playlist = pendingPlaylist || [];
        playlistHash = pendingHash;
        settings = pendingSettings || {};
        applySettings(settings);
        pendingPlaylist = null;
        pendingHash = '';
        pendingSettings = {};

        if (playlist.length > 0) {
            currentIndex = 0;
            preloadAssets();
            playCurrentAsset();
        } else {
            showSplash();
        }
    }

    // --- Capability Reporting ---
    let capabilityTimer = null;

    async function gatherCapabilities() {
        const payload = {
            protocol_version: 1,
            reported_at: new Date().toISOString(),
            software: {
                player_version: PLAYER_VERSION,
                player_type: /BrightSign/i.test(navigator.userAgent) ? 'brightsign'
                           : /TinySignageApp/i.test(navigator.userAgent) ? 'android'
                           : 'browser',
                user_agent: navigator.userAgent,
            },
            display: {
                resolution_detected: screen.width + 'x' + screen.height,
                pixel_ratio: window.devicePixelRatio || 1,
                color_depth: screen.colorDepth,
            },
            hardware: {
                cpu_cores: navigator.hardwareConcurrency || null,
                ram_mb: navigator.deviceMemory ? navigator.deviceMemory * 1024 : null,
                os: navigator.platform || null,
            },
            capabilities: {
                touch: 'ontouchstart' in window || navigator.maxTouchPoints > 0,
                audio: typeof AudioContext !== 'undefined' || typeof webkitAudioContext !== 'undefined',
            },
        };

        // Browser storage quota → promoted to device storage columns
        if (navigator.storage && navigator.storage.estimate) {
            try {
                const est = await navigator.storage.estimate();
                const quotaMb = Math.round((est.quota || 0) / (1024 * 1024));
                const usageMb = Math.round((est.usage || 0) / (1024 * 1024));
                if (quotaMb > 0) {
                    payload.hardware.storage_total_mb = quotaMb;
                    payload.hardware.storage_free_mb = quotaMb - usageMb;
                    payload.hardware.browser_storage_quota_mb = quotaMb;
                    payload.hardware.browser_storage_usage_mb = usageMb;
                }
            } catch (e) { PlayerLog.warn('Storage quota check failed: ' + e.message); }
        }

        // Server-side hardware fallback for browsers lacking navigator.deviceMemory
        if (payload.hardware.ram_mb == null || payload.hardware.storage_total_mb == null) {
            try {
                const hwResp = await authFetch(apiUrl('/api/player/hardware'));
                if (hwResp.ok) {
                    const hw = await hwResp.json();
                    if (payload.hardware.ram_mb == null && hw.ram_total_mb != null)
                        payload.hardware.ram_mb = hw.ram_total_mb;
                    if (payload.hardware.storage_total_mb == null && hw.disk_total_mb != null) {
                        payload.hardware.storage_total_mb = hw.disk_total_mb;
                        payload.hardware.storage_free_mb = hw.disk_free_mb;
                    }
                }
            } catch (e) { PlayerLog.warn('Server hardware fallback failed: ' + e.message); }
        }

        return payload;
    }

    async function sendCapabilities() {
        if (!deviceId) return;
        try {
            const payload = await gatherCapabilities();
            const resp = await authFetch(apiUrl(`/api/devices/${deviceId}/capabilities`), {
                method: 'POST',
                headers: authHeaders(),
                body: JSON.stringify(payload),
            });
            if (resp && resp.body) resp.body.cancel();
            PlayerLog.info('Capabilities reported');
        } catch (e) {
            PlayerLog.warn('Capability report failed: ' + e.message);
        }
    }

    function scheduleCapabilityReport() {
        sendCapabilities();
        if (capabilityTimer) clearInterval(capabilityTimer);
        capabilityTimer = setInterval(sendCapabilities, CAPABILITY_REPORT_INTERVAL);
    }

    // ===================================================================
    // TRIGGER ENGINE
    // Listens for keyboard, touch, timeout, and loop_count triggers
    // and swaps the active playlist when a trigger fires.
    // ===================================================================

    function initTriggerEngine(flowData, sourcePlaylistId, restoreLoopCount) {
        teardownTriggerEngine();
        triggerFlow = flowData;
        currentSourcePlaylistId = sourcePlaylistId;
        loopCount = restoreLoopCount || 0;

        PlayerLog.info('TriggerEngine init — flow: ' + flowData.id + ' source: ' + sourcePlaylistId);

        const branches = findBranchesForSource(sourcePlaylistId);
        if (branches.length === 0) {
            PlayerLog.info('No trigger branches for source playlist');
            return;
        }

        registerKeyboardTriggers(branches);
        createTouchZoneOverlays(branches);
        startTimeoutTriggers(branches);
        connectBridge(branches);
        initWebhookTracking(branches);
    }

    function teardownTriggerEngine() {
        // Remove keyboard listener
        if (triggerKeydownHandler) {
            document.removeEventListener('keydown', triggerKeydownHandler);
            triggerKeydownHandler = null;
        }

        // Remove touch zones
        const container = document.getElementById('touch-zones-container');
        if (container) container.innerHTML = '';

        // Clear timeout timer
        if (triggerTimeoutTimer) {
            clearTimeout(triggerTimeoutTimer);
            triggerTimeoutTimer = null;
        }

        // Disconnect GPIO/joystick bridge
        disconnectGpioBridge();

        triggerFlow = null;
        currentSourcePlaylistId = '';
        loopCount = 0;
        shuffleAdvanceCount = 0;
        lastSeenWebhookFires = {};
    }

    function findBranchesForSource(sourceId) {
        if (!triggerFlow || !triggerFlow.branches) return [];
        return triggerFlow.branches
            .filter(b => b.source_playlist_id === sourceId)
            .sort((a, b) => (b.priority || 0) - (a.priority || 0));
    }

    function registerKeyboardTriggers(branches) {
        const keyBranches = branches.filter(b => b.trigger_type === 'keyboard');
        if (keyBranches.length === 0) return;

        triggerKeydownHandler = function (e) {
            // Skip if override is active or registration form is visible
            if (activeOverride) return;
            const regOverlay = document.getElementById('registration-overlay');
            if (regOverlay && !regOverlay.classList.contains('hidden')) return;

            for (const branch of keyBranches) {
                const config = branch.trigger_config || {};
                if (!config.key) continue;

                if (e.key !== config.key) continue;

                const modifiers = config.modifiers || [];
                if (modifiers.includes('Shift') !== e.shiftKey) continue;
                if (modifiers.includes('Ctrl') !== e.ctrlKey) continue;
                if (modifiers.includes('Alt') !== e.altKey) continue;
                if (modifiers.includes('Meta') !== e.metaKey) continue;

                e.preventDefault();
                PlayerLog.info('Keyboard trigger fired: ' + config.key);
                fireTrigger(branch);
                return;
            }
        };

        document.addEventListener('keydown', triggerKeydownHandler);
        PlayerLog.info('Registered ' + keyBranches.length + ' keyboard trigger(s)');
    }

    function createTouchZoneOverlays(branches) {
        const touchBranches = branches.filter(b => b.trigger_type === 'touch_zone');
        if (touchBranches.length === 0) return;

        const container = document.getElementById('touch-zones-container');
        if (!container) return;
        container.innerHTML = '';

        let lastTouchTriggerTime = 0;
        touchBranches.forEach(branch => {
            const config = branch.trigger_config || {};
            const zone = document.createElement('div');
            zone.className = 'touch-zone';
            zone.style.left = (config.x_percent || 0) + '%';
            zone.style.top = (config.y_percent || 0) + '%';
            zone.style.width = (config.width_percent || 20) + '%';
            zone.style.height = (config.height_percent || 20) + '%';

            const handler = function (e) {
                if (activeOverride) return;
                const now = Date.now();
                if (now - lastTouchTriggerTime < 500) return;
                lastTouchTriggerTime = now;
                e.preventDefault();
                PlayerLog.info('Touch zone trigger fired');
                fireTrigger(branch);
            };
            zone.addEventListener('click', handler);
            zone.addEventListener('touchstart', handler, { passive: false });

            container.appendChild(zone);
        });

        PlayerLog.info('Created ' + touchBranches.length + ' touch zone overlay(s)');
    }

    function startTimeoutTriggers(branches) {
        const timeoutBranch = branches.find(b => b.trigger_type === 'timeout');
        if (!timeoutBranch) return;

        const config = timeoutBranch.trigger_config || {};
        const seconds = config.seconds || 30;

        if (triggerTimeoutTimer) clearTimeout(triggerTimeoutTimer);
        triggerTimeoutTimer = setTimeout(() => {
            if (activeOverride) return;
            PlayerLog.info('Timeout trigger fired after ' + seconds + 's');
            fireTrigger(timeoutBranch);
        }, seconds * 1000);

        PlayerLog.info('Timeout trigger set for ' + seconds + 's');
    }

    function checkLoopCount() {
        if (!triggerFlow) return false;
        loopCount++;

        const branches = findBranchesForSource(currentSourcePlaylistId);
        const loopBranch = branches.find(b => b.trigger_type === 'loop_count');
        const targetCount = loopBranch ? (loopBranch.trigger_config?.count || 3) : '?';
        PlayerLog.info('Loop ' + loopCount + '/' + targetCount + ' on ' + currentSourcePlaylistId);

        if (!loopBranch) return false;

        if (loopCount >= (loopBranch.trigger_config?.count || 3)) {
            PlayerLog.info('Loop count trigger fired after ' + loopCount + ' loops');
            fireTrigger(loopBranch);
            return true;
        }
        return false;
    }

    function fireTrigger(branch) {
        if (!branch.target_playlist) {
            PlayerLog.warn('Trigger branch has no target_playlist data');
            return;
        }

        const target = branch.target_playlist;
        const oldSource = currentSourcePlaylistId;
        const newSource = branch.target_playlist_id;
        PlayerLog.info('Trigger fired ' + branch.trigger_type + ' ' + oldSource + '→' + newSource);
        PlayerLog.info('Firing trigger → target playlist: ' + (target.name || target.id));

        // Teardown current triggers before swapping
        if (triggerKeydownHandler) {
            document.removeEventListener('keydown', triggerKeydownHandler);
            triggerKeydownHandler = null;
        }
        const touchContainer = document.getElementById('touch-zones-container');
        if (touchContainer) touchContainer.innerHTML = '';
        if (triggerTimeoutTimer) {
            clearTimeout(triggerTimeoutTimer);
            triggerTimeoutTimer = null;
        }

        // Swap playlist and settings
        playlist = target.items || [];
        settings = target.settings || {};
        currentSourcePlaylistId = newSource;
        currentIndex = 0;
        loopCount = 0;
        shuffleAdvanceCount = 0;

        // If the target playlist carries its own trigger flow (chained flows),
        // swap to it so its branches (e.g. loop_count back to source) become
        // active. Without this swap, findBranchesForSource(newSource) below
        // would return [] and the player would stay stuck on the new playlist.
        if (target.trigger_flow) {
            triggerFlow = target.trigger_flow;
            PlayerLog.info('Swapped trigger flow → ' + target.trigger_flow.id);
        }

        applySettings(settings);
        cancelPlayback();

        if (playlist.length > 0) {
            preloadAssets();
            playCurrentAsset();
        } else {
            showSplash();
        }

        // Re-register triggers for the new source playlist
        const newBranches = findBranchesForSource(currentSourcePlaylistId);
        PlayerLog.info('Trigger flow now: ' + (triggerFlow?.id || 'none') + ' branches: ' + newBranches.length);
        if (newBranches.length > 0) {
            registerKeyboardTriggers(newBranches);
            createTouchZoneOverlays(newBranches);
            startTimeoutTriggers(newBranches);
            connectBridge(newBranches);
            initWebhookTracking(newBranches);
        } else {
            activeGpioBranches = [];
            activeJoystickBranches = [];
        }
    }

    // --- Webhook trigger tracking ---
    function initWebhookTracking(branches) {
        const webhookBranches = branches.filter(b => b.trigger_type === 'webhook');
        webhookBranches.forEach(b => {
            if (b.last_webhook_fire && !lastSeenWebhookFires[b.id]) {
                // On first init, record current fire time so we don't immediately trigger
                lastSeenWebhookFires[b.id] = b.last_webhook_fire;
            }
        });
    }

    function checkWebhookTriggers() {
        if (!triggerFlow || !triggerFlow.branches || activeOverride) return;
        const branches = findBranchesForSource(currentSourcePlaylistId);
        const webhookBranches = branches.filter(b => b.trigger_type === 'webhook');

        for (const branch of webhookBranches) {
            if (!branch.last_webhook_fire) continue;
            const lastSeen = lastSeenWebhookFires[branch.id];
            if (!lastSeen || branch.last_webhook_fire !== lastSeen) {
                lastSeenWebhookFires[branch.id] = branch.last_webhook_fire;
                PlayerLog.info('Webhook trigger fired for branch: ' + branch.id);
                fireTrigger(branch);
                return;
            }
        }
    }

    // --- GPIO / Joystick WebSocket client ---
    function connectBridge(branches) {
        const gpioBranches = branches.filter(b => b.trigger_type === 'gpio');
        const joystickBranches = branches.filter(b => b.trigger_type === 'joystick');

        if (gpioBranches.length === 0 && joystickBranches.length === 0) {
            activeGpioBranches = [];
            activeJoystickBranches = [];
            return;
        }

        // Always update the branch sets so onmessage uses current branches
        activeGpioBranches = gpioBranches;
        activeJoystickBranches = joystickBranches;

        // Already connected — branch sets updated above, no reconnect needed
        if (gpioWebSocket && gpioWebSocket.readyState === WebSocket.OPEN) return;

        disconnectGpioBridge();
        activeGpioBranches = gpioBranches; // restore after disconnectGpioBridge clears
        activeJoystickBranches = joystickBranches;

        try {
            gpioWebSocket = new WebSocket(GPIO_BRIDGE_URL);

            gpioWebSocket.onopen = function () {
                PlayerLog.info('Bridge connected (GPIO + joystick)');
            };

            gpioWebSocket.onmessage = function (event) {
                try {
                    const data = JSON.parse(event.data);
                    if (data.type === 'gpio') {
                        handleGpioEvent(data, activeGpioBranches);
                    } else if (data.type === 'joystick') {
                        handleJoystickEvent(data, activeJoystickBranches);
                    }
                } catch (e) {
                    PlayerLog.warn('Bridge message parse error: ' + e.message);
                }
            };

            gpioWebSocket.onclose = function () {
                PlayerLog.info('Bridge disconnected');
                gpioWebSocket = null;
                // Auto-reconnect after 5s if branches still exist
                if (triggerFlow) {
                    gpioReconnectTimer = setTimeout(() => {
                        const currentBranches = findBranchesForSource(currentSourcePlaylistId);
                        connectBridge(currentBranches);
                    }, 5000);
                }
            };

            gpioWebSocket.onerror = function () {
                // onclose will fire after this, handling reconnect
            };
        } catch (e) {
            PlayerLog.warn('Bridge connect failed: ' + e.message);
        }
    }

    function disconnectGpioBridge() {
        if (gpioReconnectTimer) {
            clearTimeout(gpioReconnectTimer);
            gpioReconnectTimer = null;
        }
        if (gpioWebSocket) {
            gpioWebSocket.onopen = null;
            gpioWebSocket.onmessage = null;
            gpioWebSocket.onerror = null;
            gpioWebSocket.onclose = null; // Prevent reconnect on intentional close
            gpioWebSocket.close();
            gpioWebSocket = null;
        }
        activeGpioBranches = [];
        activeJoystickBranches = [];
    }

    function handleGpioEvent(data, gpioBranches) {
        if (activeOverride) return;
        if (data.type !== 'gpio') return;

        // Match pin and edge against GPIO branches (sorted by priority)
        for (const branch of gpioBranches) {
            const config = branch.trigger_config || {};
            if (config.pin === data.pin) {
                const expectedEdge = config.edge || 'falling';
                if (data.edge === expectedEdge) {
                    PlayerLog.info('GPIO trigger fired: pin ' + data.pin);
                    fireTrigger(branch);
                    return;
                }
            }
        }
    }

    function handleJoystickEvent(data, joystickBranches) {
        if (activeOverride) return;
        if (data.type !== 'joystick') return;

        for (const branch of joystickBranches) {
            const config = branch.trigger_config || {};

            // Optional device filter (null/undefined = match any)
            if (config.device != null && config.device !== data.device) continue;

            if (config.input === 'button' && data.event === 'button') {
                if (config.button === data.button) {
                    const expectedValue = config.value != null ? config.value : 1;
                    if (data.value === expectedValue) {
                        PlayerLog.info('Joystick trigger fired: button ' + data.button);
                        fireTrigger(branch);
                        return;
                    }
                }
            } else if (config.input === 'axis' && data.event === 'axis') {
                if (config.axis === data.axis && config.direction === data.direction) {
                    PlayerLog.info('Joystick trigger fired: axis ' + data.axis + ' ' + data.direction);
                    fireTrigger(branch);
                    return;
                }
            }
        }
    }

    // --- Debug overlay (Ctrl+Shift+D) ---
    function initDebugOverlay() {
        document.addEventListener('keydown', (e) => {
            if (e.ctrlKey && e.shiftKey && e.key === 'D') {
                e.preventDefault();
                toggleDebugOverlay();
            }
        });
    }

    function toggleDebugOverlay() {
        let overlay = document.getElementById('debug-log-overlay');
        if (overlay) {
            overlay.classList.toggle('hidden');
            if (!overlay.classList.contains('hidden')) {
                refreshDebugOverlay();
            }
            return;
        }
        // Create overlay
        overlay = document.createElement('div');
        overlay.id = 'debug-log-overlay';
        overlay.innerHTML =
            '<div class="debug-log-header">' +
                '<span>Player Log (' + LOG_MAX_ENTRIES + ' max)</span>' +
                '<span>' +
                    '<button id="debug-log-refresh">Refresh</button> ' +
                    '<button id="debug-log-clear">Clear</button> ' +
                    '<button id="debug-log-close">Close</button>' +
                '</span>' +
            '</div>' +
            '<pre id="debug-log-content"></pre>';
        document.body.appendChild(overlay);

        document.getElementById('debug-log-refresh').addEventListener('click', refreshDebugOverlay);
        document.getElementById('debug-log-clear').addEventListener('click', () => {
            PlayerLog.clear();
            refreshDebugOverlay();
        });
        document.getElementById('debug-log-close').addEventListener('click', () => {
            overlay.classList.add('hidden');
        });
        refreshDebugOverlay();
    }

    function refreshDebugOverlay() {
        const el = document.getElementById('debug-log-content');
        if (el) {
            el.textContent = PlayerLog.toText() || '(empty)';
            el.scrollTop = el.scrollHeight;
        }
    }

    initDebugOverlay();

    // --- Service Worker (offline page caching) ---
    if ('serviceWorker' in navigator) {
        navigator.serviceWorker.register('/sw.js', { scope: '/' })
            .then(function (reg) {
                PlayerLog.info('Service worker registered (scope: ' + reg.scope + ')');
                // Proactively populate cache on first visit so SW cache is never empty
                if (typeof caches !== 'undefined') {
                    caches.open('tinysignage-player-v4').then(function (cache) { // must match CACHE_NAME in sw.js
                        cache.add(window.location.pathname);
                        // Cache player CSS/JS assets
                        var links = document.querySelectorAll('link[rel="stylesheet"][href*="/static/player"], script[src*="/static/player"]');
                        for (var i = 0; i < links.length; i++) {
                            var href = links[i].href || links[i].src;
                            if (href) cache.add(href);
                        }
                    });
                }
            })
            .catch(function (err) {
                PlayerLog.warn('Service worker registration failed: ' + err.message);
            });
    }

    // --- Go ---
    init();
})();
