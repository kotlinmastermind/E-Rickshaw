        // Global State & Data Store
        const STATE = {
            adminToken: localStorage.getItem('mobility_admin_token') || null,
            adminRefreshToken: localStorage.getItem('mobility_admin_refresh_token') || null,
            adminDataScope: 'full',
            driverLoadError: null,
            adminUser: (() => {
                try { return JSON.parse(localStorage.getItem('mobility_admin_user') || 'null'); } catch (_) { return null; }
            })(),
            mfaChallengeToken: null,
            mfaSetupToken: null,
            currentTab: 'map',
            map: null,
            mapHasFitLiveEntities: false,
            mapFilter: 'all',
            drivers: [],
            riders: [],
            activeRides: [],
            customers: [],
            customerKycDocuments: [],
            categories: [],
            vehicleCategories: [],
            payouts: [],
            payoutAccounts: [],
            welfare: [],
            commissions: [],
            commissionAccess: null,
            commissionReviewers: [],
            driverEarnings: [],
            driverEarningsTotal: 0,
            driverEarningsOffset: 0,
            geofences: [],
            surgeRules: [],
            verifiedPlaces: [],
            mapSearchResults: [],
            searchMarker: null,
            mapSearchSessionToken: (typeof crypto !== 'undefined' && crypto.randomUUID) ? crypto.randomUUID() : ('sess-' + Math.random().toString(36).slice(2)),
            disputes: [],
            auditLogs: [],
            activeSettlePayout: null,
            activeRejectPayoutId: null,
            activeVerifyPayoutAccountId: null,
            activeRejectPayoutAccountId: null,
            activeWelfareReview: null,
            activeDisputeResolve: null,
            selectedEntity: null,
            routePolyline: null,
            markers: {},
            activeKycDriverId: null,
            activeCustomerKycDocumentId: null,
            ws: null,
            stats: {
                onlineDrivers: 0,
                activeRides: 0,
                waitingRiders: 0,
                revenueToday: 0,
                pendingKyc: 0
            }
        };

        // Initialize Icons & Map on Load
        document.addEventListener('DOMContentLoaded', () => {
            lucide.createIcons();
            updateAdminProfileBadge();
            refreshAdminInvitationAccess();
            initCommandMapSearch();
            initMapboxMap();
            loadInitialData();
            // WebSocket starts only after an authenticated admin session is available.
            // Regular sync heartbeat every 5 seconds
            setInterval(syncHeartbeat, 5000);
        });

        let _adminRefreshPromise = null;
        let _lastAdminForbiddenToastAt = 0;
        const _nativeFetch = window.fetch.bind(window);
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : (input && input.url) || '';
            const isAdminApi =
                url.startsWith('/api/v1/admin/') ||
                url.includes('/admin/') ||
                url.startsWith('/api/v1/vehicles/categories') ||
                url.includes('/api/v1/vehicles/categories') ||
                url.startsWith('/api/v1/location/admin/') ||
                url.includes('/api/v1/location/admin/');
            if (!isAdminApi) {
                return _nativeFetch(input, init);
            }
            const nextInit = { ...init, headers: new Headers(init.headers || {}) };
            if (STATE.adminToken && !nextInit.headers.has('Authorization')) {
                nextInit.headers.set('Authorization', `Bearer ${STATE.adminToken}`);
            }
            let res = await _nativeFetch(input, nextInit);
            if (res.status === 401 && STATE.adminRefreshToken) {
                const refreshed = await refreshAdminSession();
                if (refreshed && STATE.adminToken) {
                    nextInit.headers.set('Authorization', `Bearer ${STATE.adminToken}`);
                    res = await _nativeFetch(input, nextInit);
                }
            }
            if (res.status === 401) {
                // Authentication/session or MFA verification is no longer valid.
                openAdminLoginModal();
            } else if (res.status === 403) {
                // The KYC-only path deliberately probes the broader feed first so it can
                // fall back to /admin/drivers. Do not present that expected scope denial
                // as a connection or session error.
                const expectedKycFeedDenial = url.startsWith('/api/v1/admin/live-feed');
                // Authorization failures must not discard a valid administrator session.
                const now = Date.now();
                if (!expectedKycFeedDenial && now - _lastAdminForbiddenToastAt > 3000) {
                    _lastAdminForbiddenToastAt = now;
                    let message = 'Your administrator account does not have permission for this action.';
                    try {
                        const body = await res.clone().json();
                        if (typeof body.detail === 'string' && body.detail.trim()) message = body.detail;
                    } catch (_) { /* Keep the safe generic permission message. */ }
                    showToast(message, 'error');
                }
            }
            return res;
        };

        async function refreshAdminSession() {
            if (!STATE.adminRefreshToken) return false;
            if (_adminRefreshPromise) return _adminRefreshPromise;
            _adminRefreshPromise = (async () => {
                try {
                    const r = await _nativeFetch('/api/v1/auth/token/refresh', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ refresh_token: STATE.adminRefreshToken })
                    });
                    if (!r.ok) {
                        clearAdminSessionState();
                        return false;
                    }
                    const tokens = await r.json();
                    if (!tokens.access_token) {
                        clearAdminSessionState();
                        return false;
                    }
                    setAdminSessionTokens(tokens.access_token, tokens.refresh_token || STATE.adminRefreshToken, STATE.adminUser);
                    return true;
                } catch (_) {
                    return false;
                } finally {
                    _adminRefreshPromise = null;
                }
            })();
            return _adminRefreshPromise;
        }

        function setAdminSessionTokens(accessToken, refreshToken, userObj) {
            STATE.adminToken = accessToken || null;
            STATE.adminRefreshToken = refreshToken || null;
            if (userObj !== undefined) {
                STATE.adminUser = userObj;
                if (userObj) localStorage.setItem('mobility_admin_user', JSON.stringify(userObj));
                else localStorage.removeItem('mobility_admin_user');
            }
            if (accessToken) localStorage.setItem('mobility_admin_token', accessToken);
            else localStorage.removeItem('mobility_admin_token');
            if (refreshToken) localStorage.setItem('mobility_admin_refresh_token', refreshToken);
            else localStorage.removeItem('mobility_admin_refresh_token');
            updateAdminProfileBadge();
            refreshAdminInvitationAccess();
        }

        function clearAdminSessionState() {
            clearAdminInvitationToken();
            setAdminSessionTokens(null, null, null);
        }

        function updateAdminProfileBadge() {
            const nameEl = document.getElementById('admin-profile-name');
            const roleEl = document.getElementById('admin-profile-role');
            const initEl = document.getElementById('admin-avatar-initials');
            const btnEl = document.getElementById('admin-auth-action-btn');
            if (STATE.adminToken && STATE.adminUser) {
                const fullName = STATE.adminUser.full_name || STATE.adminUser.email || 'Administrator';
                if (nameEl) nameEl.innerText = fullName;
                if (roleEl) roleEl.innerText = STATE.adminUser.role || 'admin';
                if (initEl) initEl.innerText = fullName.slice(0, 2).toUpperCase();
                if (btnEl) btnEl.innerText = 'Sign Out';
            } else {
                if (nameEl) nameEl.innerText = STATE.adminToken ? 'Authenticated Admin' : 'Sign In Required';
                if (roleEl) roleEl.innerText = STATE.adminToken ? 'Active Session' : 'Admin MFA';
                if (initEl) initEl.innerText = 'AD';
                if (btnEl) btnEl.innerText = STATE.adminToken ? 'Sign Out' : 'Sign In';
            }
        }

        async function refreshAdminInvitationAccess() {
            const tab = document.getElementById('tab-btn-admin-access');
            if (!tab) return;
            tab.classList.add('hidden');
            if (!STATE.adminToken) return;
            try {
                // This RBAC-protected endpoint reveals the tab only to role managers.
                const response = await _nativeFetch('/api/v1/admin/roles', {
                    headers: { Authorization: 'Bearer ' + STATE.adminToken }
                });
                if (response.ok) tab.classList.remove('hidden');
            } catch (_) {
                tab.classList.add('hidden');
            }
        }

        function clearAdminInvitationToken() {
            const tokenField = document.getElementById('admin-invitation-token');
            const tokenPanel = document.getElementById('admin-invitation-result');
            const emptyPanel = document.getElementById('admin-invitation-empty');
            if (tokenField) tokenField.value = '';
            if (tokenPanel) tokenPanel.classList.add('hidden');
            if (emptyPanel) emptyPanel.classList.remove('hidden');
        }

        async function submitAdminInvitation(event) {
            event.preventDefault();
            const button = document.getElementById('admin-invitation-submit');
            const tokenPanel = document.getElementById('admin-invitation-result');
            const emptyPanel = document.getElementById('admin-invitation-empty');
            const tokenField = document.getElementById('admin-invitation-token');
            if (!STATE.adminToken) {
                showToast('Sign in with administrator MFA before creating an invitation.', 'error');
                openAdminLoginModal();
                return;
            }
            const payload = {
                full_name: document.getElementById('admin-invite-name').value.trim(),
                email: document.getElementById('admin-invite-email').value.trim(),
                phone_number: document.getElementById('admin-invite-phone').value.trim()
            };
            tokenField.value = '';
            tokenPanel.classList.add('hidden');
            emptyPanel.classList.remove('hidden');
            button.disabled = true;
            button.textContent = 'Creating Invitation...';
            try {
                const response = await fetch('/api/v1/admin/admin-invitations', {
                    method: 'POST',
                    headers: _adminHeaders(true),
                    body: JSON.stringify(payload)
                });
                const body = await response.json().catch(() => ({}));
                if (!response.ok || !body.invitation_token) {
                    showToast(body.detail || 'Administrator invitation could not be created.', 'error');
                    return;
                }
                tokenField.value = body.invitation_token;
                document.getElementById('admin-invitation-result-email').textContent = body.email || payload.email;
                emptyPanel.classList.add('hidden');
                tokenPanel.classList.remove('hidden');
                showToast('One-time KYC Reviewer invitation created.');
                lucide.createIcons();
            } catch (_) {
                showToast('Network error while creating the administrator invitation.', 'error');
            } finally {
                button.disabled = false;
                button.textContent = 'Create One-Time Invitation';
            }
        }

        async function copyAdminInvitationToken() {
            const token = document.getElementById('admin-invitation-token')?.value || '';
            if (!token) {
                showToast('There is no invitation token to copy.', 'error');
                return;
            }
            try {
                await navigator.clipboard.writeText(token);
                showToast('Invitation token copied. Share it only through a verified private channel.');
            } catch (_) {
                const field = document.getElementById('admin-invitation-token');
                field.focus();
                field.select();
                showToast('Clipboard access was blocked. Select and copy the token manually.', 'error');
            }
        }

        function showAdminInvitationAcceptance() {
            showAdminLoginError('');
            document.getElementById('admin-credentials-step')?.classList.add('hidden');
            document.getElementById('admin-invitation-toggle')?.classList.add('hidden');
            document.getElementById('admin-mfa-challenge-step')?.classList.add('hidden');
            document.getElementById('admin-mfa-enroll-step')?.classList.add('hidden');
            document.getElementById('admin-invitation-accept-step')?.classList.remove('hidden');
            document.getElementById('admin-invitation-accept-success')?.classList.add('hidden');
            document.getElementById('admin-invitation-accept-submit')?.classList.remove('hidden');
        }

        function returnToAdminLogin() {
            document.getElementById('admin-invitation-accept-step')?.classList.add('hidden');
            document.getElementById('admin-invitation-toggle')?.classList.remove('hidden');
            document.getElementById('admin-credentials-step')?.classList.remove('hidden');
            document.getElementById('admin-invitation-accept-token').value = '';
            document.getElementById('admin-invitation-new-password').value = '';
            showAdminLoginError('');
        }

        async function submitAdminInvitationAcceptance(event) {
            event.preventDefault();
            showAdminLoginError('');
            const button = document.getElementById('admin-invitation-accept-submit');
            const invitationToken = document.getElementById('admin-invitation-accept-token').value.trim();
            const newPassword = document.getElementById('admin-invitation-new-password').value;
            button.disabled = true;
            button.textContent = 'Verifying Invitation...';
            try {
                const response = await _nativeFetch('/api/v1/auth/admin/invitations/accept', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ invitation_token: invitationToken, new_password: newPassword })
                });
                const body = await response.json().catch(() => ({}));
                if (!response.ok || body.status !== 'INVITATION_ACCEPTED') {
                    showAdminLoginError(body.detail || 'Invitation could not be accepted. Check the token and expiry.');
                    return;
                }
                document.getElementById('admin-invitation-accept-token').value = '';
                document.getElementById('admin-invitation-new-password').value = '';
                document.getElementById('admin-invitation-accept-success')?.classList.remove('hidden');
                button.classList.add('hidden');
            } catch (_) {
                showAdminLoginError('Network error while accepting the administrator invitation.');
            } finally {
                button.disabled = false;
                if (!button.classList.contains('hidden')) button.textContent = 'Accept Invitation & Set Password';
            }
        }

        function handleAdminAuthButton() {
            if (STATE.adminToken) {
                logoutAdmin();
            } else {
                openAdminLoginModal();
            }
        }

        async function logoutAdmin() {
            const token = STATE.adminToken;
            if (_adminWsReconnectTimer) {
                clearTimeout(_adminWsReconnectTimer);
                _adminWsReconnectTimer = null;
            }
            if (STATE.ws) {
                const activeSocket = STATE.ws;
                STATE.ws = null;
                activeSocket.onclose = null;
                activeSocket.close(1000, 'Administrator signed out');
            }
            clearAdminSessionState();
            if (token) {
                try {
                    await _nativeFetch('/api/v1/auth/logout', {
                        method: 'POST',
                        headers: { 'Authorization': `Bearer ${token}` }
                    });
                } catch (_) { }
            }
            openAdminLoginModal();
        }

        function showAdminLoginError(msg) {
            const box = document.getElementById('admin-login-error');
            if (!box) return;
            if (!msg) {
                box.classList.add('hidden');
                box.innerText = '';
            } else {
                box.innerText = msg;
                box.classList.remove('hidden');
            }
        }

        function resetAdminLoginModal() {
            STATE.mfaChallengeToken = null;
            STATE.mfaSetupToken = null;
            showAdminLoginError('');
            document.getElementById('admin-credentials-step')?.classList.remove('hidden');
            document.getElementById('admin-mfa-challenge-step')?.classList.add('hidden');
            document.getElementById('admin-mfa-enroll-step')?.classList.add('hidden');
            document.getElementById('admin-invitation-accept-step')?.classList.add('hidden');
            document.getElementById('admin-invitation-toggle')?.classList.remove('hidden');
            document.getElementById('admin-invitation-accept-success')?.classList.add('hidden');
        }

        function openAdminLoginModal() {
            resetAdminLoginModal();
            document.getElementById('admin-login-modal')?.classList.remove('hidden');
        }

        function closeAdminLoginModal() {
            document.getElementById('admin-login-modal')?.classList.add('hidden');
        }

        async function submitAdminPasswordLogin(event) {
            event.preventDefault();
            showAdminLoginError('');
            const email = document.getElementById('admin-login-email').value.trim();
            const password = document.getElementById('admin-login-password').value;
            try {
                const res = await _nativeFetch('/api/v1/auth/admin/password/login', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ email, password })
                });
                const body = await res.json();
                if (!res.ok) {
                    showAdminLoginError(body.detail || 'Administrator login failed.');
                    return;
                }
                if (body.access_token) {
                    setAdminSessionTokens(body.access_token, body.refresh_token, body.user);
                    closeAdminLoginModal();
                    await loadInitialData();
                    return;
                }
                if (body.mfa_required && body.mfa_token) {
                    STATE.mfaChallengeToken = body.mfa_token;
                    document.getElementById('admin-credentials-step').classList.add('hidden');
                    document.getElementById('admin-invitation-toggle').classList.add('hidden');
                    document.getElementById('admin-mfa-challenge-step').classList.remove('hidden');
                    return;
                }
                if (body.mfa_setup_required) {
                    const setupRes = await _nativeFetch('/api/v1/auth/admin/mfa/setup', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ email, password })
                    });
                    const setupData = await setupRes.json();
                    if (!setupRes.ok || !setupData.setup_token) {
                        showAdminLoginError(setupData.detail || 'Unable to initiate MFA enrollment.');
                        return;
                    }
                    STATE.mfaSetupToken = setupData.setup_token;
                    document.getElementById('admin-mfa-enroll-secret').innerText = setupData.secret || '';
                    document.getElementById('admin-mfa-enroll-uri').innerText = setupData.totp_uri || '';
                    document.getElementById('admin-credentials-step').classList.add('hidden');
                    document.getElementById('admin-invitation-toggle').classList.add('hidden');
                    document.getElementById('admin-mfa-enroll-step').classList.remove('hidden');
                }
            } catch (err) {
                showAdminLoginError('Network error communicating with authentication service.');
            }
        }

        async function submitAdminMfaChallenge(event) {
            event.preventDefault();
            showAdminLoginError('');
            const code = document.getElementById('admin-mfa-code').value.trim();
            try {
                const res = await _nativeFetch('/api/v1/auth/mfa/challenge-verify', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mfa_token: STATE.mfaChallengeToken, code })
                });
                const body = await res.json();
                if (!res.ok || !body.access_token) {
                    showAdminLoginError(body.detail || 'Invalid authenticator code.');
                    return;
                }
                setAdminSessionTokens(body.access_token, body.refresh_token, body.user);
                closeAdminLoginModal();
                await loadInitialData();
            } catch (err) {
                showAdminLoginError('Network error during MFA verification.');
            }
        }

        async function submitAdminMfaEnable(event) {
            event.preventDefault();
            showAdminLoginError('');
            const code = document.getElementById('admin-mfa-enroll-code').value.trim();
            try {
                const res = await _nativeFetch('/api/v1/auth/admin/mfa/enable', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ setup_token: STATE.mfaSetupToken, code })
                });
                const body = await res.json();
                if (!res.ok || !body.access_token) {
                    showAdminLoginError(body.detail || 'Invalid MFA enrollment code.');
                    return;
                }
                setAdminSessionTokens(body.access_token, body.refresh_token, body.user);
                closeAdminLoginModal();
                await loadInitialData();
            } catch (err) {
                showAdminLoginError('Network error completing MFA enrollment.');
            }
        }

        // Tab Switching Logic
        function switchTab(tabId) {
            if (STATE.adminDataScope === 'kyc' && tabId !== 'drivers') {
                tabId = 'drivers';
            }
            if (STATE.currentTab === 'admin-access' && tabId !== 'admin-access') {
                clearAdminInvitationToken();
            }
            STATE.currentTab = tabId;
            document.querySelectorAll('.tab-section').forEach(sec => sec.classList.add('hidden'));
            document.querySelectorAll('.tab-btn').forEach(btn => {
                btn.classList.remove('bg-card', 'text-cyan-glow', 'border', 'border-cyan-glow/20', 'shadow-sm');
                btn.classList.add('text-slate-400');
            });

            const activeSection = document.getElementById(`section-${tabId}`);
            const activeBtn = document.getElementById(`tab-btn-${tabId}`);
            if (activeSection) activeSection.classList.remove('hidden');
            if (activeBtn) {
                activeBtn.classList.add('bg-card', 'text-cyan-glow', 'border', 'border-cyan-glow/20', 'shadow-sm');
                activeBtn.classList.remove('text-slate-400');
            }

            if (tabId === 'map' && STATE.map) {
                setTimeout(() => STATE.map?.resize(), 150);
            }
            if (tabId === 'payouts') {
                if (STATE.commissionAccess?.can_review && !STATE.commissionAccess?.can_manage) {
                    switchPayoutSubtab('commission');
                } else {
                    loadPayoutsData();
                    loadWelfareData();
                }
            } else if (tabId === 'operating-cities') {
                loadOperatingCities();
            } else if (tabId === 'geofences') {
                ensureOperatingCitiesLoaded().then(() => {
                    populateOperatingCitySelectors();
                    onGeoTypeChange();
                });
                loadGeofencesData();
                loadSurgeRulesData();
                restoreLatestIndiaDistrictImportStatus();
            } else if (tabId === 'tariffs') {
                ensureOperatingCitiesLoaded().then(() => {
                    populateOperatingCitySelectors();
                    renderTariffCards();
                    loadFareWorkflowRules();
                });
                renderTariffCards();
            } else if (tabId === 'places') {
                loadVerifiedPlacesData();
            } else if (tabId === 'disputes') {
                loadDisputesData();
            } else if (tabId === 'audit') {
                loadAuditLogsData();
                loadSystemHealth();
            } else if (tabId === 'admin-access') {
                refreshAdminInvitationAccess();
            } else if (tabId === 'giftcards') {
                loadGiftCards();
            } else if (tabId === 'support') {
                loadAdminSupportInbox();
                startAdminSupportPolling();
            } else if (tabId === 'audio') {
                loadAudioSessions();
            } else if (tabId === 'safety') {
                loadSafetyCasesData();
            }
            lucide.createIcons();
        }

        // Add the self-hosted OpenStreetMap transportation and name layers without
        // replacing the existing Mapbox basemap, fleet markers, or geofence layers.
        function installAdminOsmRoadOverlay(tileTemplate) {
            const map = STATE.map;
            const template = String(tileTemplate || '').trim();
            if (!map || !template.startsWith('https://') ||
                !template.includes('{z}') || !template.includes('{x}') || !template.includes('{y}')) {
                return false;
            }

            const sourceId = 'vaisentra-osm-roads';
            const layerId = 'vaisentra-osm-transportation';
            const roadName = [
                'coalesce',
                ['get', 'name:nonlatin'],
                ['get', 'name'],
                ['get', 'name:latin'],
                ['get', 'ref']
            ];
            const fonts = ['Open Sans Regular', 'Arial Unicode MS Regular'];
            const labelPaint = {
                'text-color': '#F8FAFC',
                'text-halo-color': '#172033',
                'text-halo-width': 1.25,
                'text-halo-blur': 0.15
            };
            const labelLayout = {
                'text-field': roadName,
                'text-font': fonts,
                'text-allow-overlap': false,
                'text-ignore-placement': false,
                'text-padding': 2
            };

            try {
                if (!map.getSource(sourceId)) {
                    map.addSource(sourceId, {
                        type: 'vector',
                        tiles: [template],
                        minzoom: 0,
                        maxzoom: 14,
                        attribution: '© OpenStreetMap contributors'
                    });
                }
                if (!map.getLayer(layerId)) {
                    const roadLayer = {
                        id: layerId,
                        type: 'line',
                        source: sourceId,
                        'source-layer': 'transportation',
                        minzoom: 10,
                        layout: {
                            'line-cap': 'round',
                            'line-join': 'round'
                        },
                        paint: {
                            'line-color': '#79AFC7',
                            'line-opacity': 0.62,
                            'line-width': [
                                'interpolate', ['linear'], ['zoom'],
                                10, 0.5,
                                14, 1.25,
                                17, 2.0
                            ]
                        }
                    };
                    const beforeId = map.getLayer('road-label-simple')
                        ? 'road-label-simple'
                        : (map.getLayer('road-label') ? 'road-label' : null);
                    if (beforeId) map.addLayer(roadLayer, beforeId);
                    else map.addLayer(roadLayer);
                }

                // Neighborhood, quarter and suburb names provide context around
                // small unnamed intersections; they are intentionally zoom-gated.
                if (!map.getLayer('vaisentra-osm-place-labels')) {
                    map.addLayer({
                        id: 'vaisentra-osm-place-labels',
                        type: 'symbol',
                        source: sourceId,
                        'source-layer': 'place',
                        minzoom: 12,
                        filter: [
                            'match', ['get', 'class'],
                            ['suburb', 'quarter', 'neighbourhood', 'borough', 'hamlet', 'village', 'isolated_dwelling'],
                            true, false
                        ],
                        layout: {
                            ...labelLayout,
                            'text-size': 11,
                            'text-max-width': 10
                        },
                        paint: labelPaint
                    });
                }

                // Named local POIs at street zoom can expose mapped chowks, landmarks,
                // markets and other nearby reference points without crowding city views.
                if (!map.getLayer('vaisentra-osm-poi-labels')) {
                    map.addLayer({
                        id: 'vaisentra-osm-poi-labels',
                        type: 'symbol',
                        source: sourceId,
                        'source-layer': 'poi',
                        minzoom: 16,
                        filter: ['has', 'name'],
                        layout: {
                            ...labelLayout,
                            'text-size': 9.5,
                            'text-max-width': 9
                        },
                        paint: labelPaint
                    });
                }

                // Named major roads first; labels follow the actual OSM line geometry.
                if (!map.getLayer('vaisentra-osm-major-road-labels')) {
                    map.addLayer({
                        id: 'vaisentra-osm-major-road-labels',
                        type: 'symbol',
                        source: sourceId,
                        'source-layer': 'transportation_name',
                        minzoom: 11.5,
                        filter: [
                            'match', ['get', 'class'],
                            ['motorway', 'trunk', 'primary', 'secondary', 'tertiary'],
                            true, false
                        ],
                        layout: {
                            ...labelLayout,
                            'symbol-placement': 'line',
                            'symbol-spacing': 360,
                            'text-size': 10.5,
                            'text-max-angle': 45,
                            'text-keep-upright': true
                        },
                        paint: labelPaint
                    });
                }

                // Residential/local streets, service roads, tracks and paths only
                // appear at close zoom levels to avoid crowding the city overview.
                if (!map.getLayer('vaisentra-osm-local-road-labels')) {
                    map.addLayer({
                        id: 'vaisentra-osm-local-road-labels',
                        type: 'symbol',
                        source: sourceId,
                        'source-layer': 'transportation_name',
                        minzoom: 14,
                        filter: [
                            'match', ['get', 'class'],
                            ['minor', 'service', 'track', 'path'],
                            true, false
                        ],
                        layout: {
                            ...labelLayout,
                            'symbol-placement': 'line',
                            'symbol-spacing': 300,
                            'text-size': 9.5,
                            'text-max-angle': 45,
                            'text-keep-upright': true
                        },
                        paint: labelPaint
                    });
                }

                // Explicitly named OSM junctions (where mapped) are point labels.
                if (!map.getLayer('vaisentra-osm-junction-labels')) {
                    map.addLayer({
                        id: 'vaisentra-osm-junction-labels',
                        type: 'symbol',
                        source: sourceId,
                        'source-layer': 'transportation_name',
                        minzoom: 12,
                        filter: ['==', ['get', 'class'], 'motorway_junction'],
                        layout: {
                            ...labelLayout,
                            'text-size': 10.5
                        },
                        paint: labelPaint
                    });
                }
                return true;
            } catch (error) {
                console.warn('OSM road and name overlay could not be installed:', error);
                return false;
            }
        }

        // Initialize Mapbox GL JS using the backend-provided public token.
        async function initMapboxMap() {
            const container = document.getElementById('command-map');
            if (!container || typeof mapboxgl === 'undefined') {
                showMapError('Mapbox GL JS could not be loaded. Check the browser network/CDN connection.');
                return;
            }
            try {
                const response = await fetch('/api/v1/location/config', { credentials: 'same-origin' });
                if (!response.ok) throw new Error(`Map configuration request failed (${response.status}).`);
                const config = await response.json();
                const token = String(config.mapbox_public_token || '').trim();
                if (!token.startsWith('pk.')) throw new Error('Mapbox public token is missing or invalid. Configure MAPBOX_PUBLIC_TOKEN on the backend.');
                mapboxgl.accessToken = token;
                const center = config.default_center || { latitude: 22.9734, longitude: 78.6569 };
                STATE.map = new mapboxgl.Map({
                    container: 'command-map',
                    style: (config.styles && config.styles.dark) || 'mapbox://styles/mapbox/dark-v11',
                    center: [Number(center.longitude), Number(center.latitude)],
                    zoom: 4.5,
                    attributionControl: true,
                    cooperativeGestures: true
                });
                STATE.map.addControl(new mapboxgl.NavigationControl({ showCompass: true }), 'bottom-right');
                STATE.map.on('load', () => {
                    STATE.mapReady = true;
                    installAdminOsmRoadOverlay(config.osm_vector_tile_template);
                    // Draw district reference asynchronously; never block the live fleet map.
                    renderBiharDistrictBoundaries();
                    const loadSubdistrictReferenceAtLocalZoom = () => {
                        if (STATE.map && STATE.map.getZoom() >= 7) {
                            renderBiharSubdistrictBoundaries();
                        }
                    };
                    STATE.map.on('zoomend', loadSubdistrictReferenceAtLocalZoom);
                    loadSubdistrictReferenceAtLocalZoom();
                    renderGeofencePolygons();
                    renderMapMarkers();
                    fitMapToLiveEntities();
                });
                STATE.map.on('error', (event) => {
                    const message = event?.error?.message || 'Map tiles could not be loaded.';
                    console.error('Mapbox map error:', message);
                    if (!STATE.mapReady) showMapError('Mapbox could not load the map style or tiles. Verify the public token, allowed scopes, URL restrictions and Mapbox account access.');
                });
            } catch (error) {
                console.error('Mapbox initialization failed:', error);
                showMapError(error.message || 'Mapbox initialization failed.');
            }
        }

        function showMapError(message) {
            const container = document.getElementById('command-map');
            if (!container) return;
            let panel = document.getElementById('map-load-error');
            if (!panel) {
                panel = document.createElement('div');
                panel.id = 'map-load-error';
                panel.className = 'mapbox-map-error';
                container.appendChild(panel);
            }
            panel.textContent = message;
        }

        function hideMapError() {
            document.getElementById('map-load-error')?.remove();
        }

        // Render only persisted driver/rider GPS points on Mapbox GL JS.
        function renderMapMarkers() {
            if (!STATE.map || !STATE.mapReady) return;
            Object.values(STATE.markers).forEach(marker => marker.remove());
            STATE.markers = {};

            STATE.drivers.forEach(driver => {
                if (driver.lat == null || driver.lng == null ||
                    !Number.isFinite(Number(driver.lat)) || !Number.isFinite(Number(driver.lng))) return;
                if (STATE.mapFilter === 'available' && driver.status !== 'AVAILABLE') return;
                if (STATE.mapFilter === 'busy' && driver.status !== 'IN_TRIP') return;
                if (STATE.mapFilter === 'riders') return;

                let color = '#64748B';
                let badge = driver.status || 'UNKNOWN';
                if (driver.status === 'AVAILABLE') { color = '#10B981'; badge = 'AVAILABLE'; }
                if (driver.status === 'IN_TRIP') { color = '#00F2FE'; badge = 'IN TRIP'; }
                if (driver.status === 'PENDING') { color = '#F59E0B'; badge = 'PENDING'; }
                if (driver.status === 'REJECTED' || driver.status === 'SUSPENDED') color = '#EF4444';
                if (driver.location_is_stale) { color = '#64748B'; badge = 'LAST KNOWN LOCATION'; }

                const element = document.createElement('div');
                element.className = 'driver-marker-pulse flex items-center justify-center w-8 h-8 rounded-full shadow-xl cursor-pointer';
                element.style.cssText = `background-color:${color};box-shadow:0 0 15px ${color};`;
                element.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M19 17h2c.6 0 1-.4 1-1v-3c0-.9-.7-1.7-1.5-1.9C18.7 10.6 16 10 16 10s-1.3-1.4-2.2-2.3c-.5-.4-1.1-.7-1.8-.7H5c-.6 0-1.1.4-1.4.9l-1.5 2.8C2.1 10.9 2 11.2 2 11.5V16c0 .6.4 1 1 1h2"/><circle cx="7" cy="17" r="2"/><circle cx="17" cy="17" r="2"/></svg>';
                element.title = `${driver.name || 'Driver'} · ${badge}`;
                const marker = new mapboxgl.Marker({ element, anchor: 'center' })
                    .setLngLat([Number(driver.lng), Number(driver.lat)])
                    .addTo(STATE.map);
                element.addEventListener('click', () => openDriverInspector(driver));
                STATE.markers[`driver:${driver.id}`] = marker;
            });

            STATE.riders.forEach(rider => {
                if (rider.lat == null || rider.lng == null ||
                    !Number.isFinite(Number(rider.lat)) || !Number.isFinite(Number(rider.lng))) return;
                if (STATE.mapFilter === 'available' || STATE.mapFilter === 'busy') return;
                const element = document.createElement('div');
                element.className = 'flex items-center justify-center w-7 h-7 rounded-full bg-amber-glow border-2 border-white shadow-xl cursor-pointer animate-bounce';
                element.style.boxShadow = '0 0 14px #F59E0B';
                element.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>';
                element.title = rider.name || 'Waiting rider';
                const marker = new mapboxgl.Marker({ element, anchor: 'center' })
                    .setLngLat([Number(rider.lng), Number(rider.lat)])
                    .addTo(STATE.map);
                element.addEventListener('click', () => openRiderInspector(rider));
                STATE.markers[`rider:${rider.id}`] = marker;
            });
        }

        function fitMapToLiveEntities() {
            if (!STATE.map || !STATE.mapReady || STATE.mapHasFitLiveEntities) return;
            const points = [...STATE.drivers, ...STATE.riders]
                .filter(entity => entity.lat != null && entity.lng != null &&
                    Number.isFinite(Number(entity.lat)) && Number.isFinite(Number(entity.lng)))
                .map(entity => [Number(entity.lng), Number(entity.lat)]);
            if (!points.length) return;
            const bounds = new mapboxgl.LngLatBounds();
            points.forEach(point => bounds.extend(point));
            if (!bounds.isEmpty()) {
                STATE.map.fitBounds(bounds, { padding: 80, maxZoom: 14, duration: 800 });
                STATE.mapHasFitLiveEntities = true;
            }
        }

        // Open Inspector Drawer for Driver
        function openDriverInspector(driver) {
            document.getElementById('drawer-dispatch-history')?.classList.add('hidden');
            STATE.selectedEntity = { type: 'driver', data: driver };
            document.getElementById('drawer-avatar').innerText = '👨‍✈️';
            document.getElementById('drawer-title').innerText = driver.name;
            document.getElementById('drawer-subtitle').innerText = `${driver.plate || 'Vehicle not assigned'} • ${driver.model || 'Model not recorded'}`;

            const dot = document.getElementById('drawer-status-dot');
            const statusText = document.getElementById('drawer-status-text');
            if (driver.status === 'AVAILABLE') {
                dot.className = 'w-2.5 h-2.5 rounded-full bg-emerald-glow animate-pulse';
                statusText.className = 'text-xs font-bold text-emerald-glow';
                statusText.innerText = 'AVAILABLE FOR DISPATCH';
            } else if (driver.status === 'IN_TRIP') {
                dot.className = 'w-2.5 h-2.5 rounded-full bg-cyan-glow animate-pulse';
                statusText.className = 'text-xs font-bold text-cyan-glow';
                statusText.innerText = 'IN-TRIP NAVIGATION';
            } else {
                dot.className = 'w-2.5 h-2.5 rounded-full bg-slate-400';
                statusText.className = 'text-xs font-bold text-slate-400';
                statusText.innerText = driver.status === 'PENDING' ? 'PENDING APPROVAL' : (driver.status === 'REJECTED' ? 'REJECTED' : (driver.status === 'SUSPENDED' ? 'SUSPENDED' : 'OFFLINE'));
            }

            document.getElementById('drawer-battery').innerText = driver.battery == null ? 'Not reported' : `${driver.battery}%`;
            document.getElementById('drawer-speed').innerText = driver.speed == null ? 'Not reported' : `${driver.speed} km/h`;
            document.getElementById('drawer-rating').innerText = driver.rating == null ? 'Not rated' : `${driver.rating} ★`;
            document.getElementById('drawer-trips').innerText = driver.trips.toLocaleString();
            document.getElementById('drawer-phone').innerText = driver.phone || 'Not provided';
            document.getElementById('drawer-dl').innerText = driver.dl || 'Not recorded';
            document.getElementById('drawer-category').innerText = driver.category || 'Not assigned';

            const tripCard = document.getElementById('drawer-trip-card');
            if (driver.status === 'IN_TRIP' && driver.tripId) {
                tripCard.classList.remove('hidden');
                document.getElementById('drawer-trip-id').innerText = `#${driver.tripId}`;
                document.getElementById('drawer-pickup').innerText = driver.pickup;
                document.getElementById('drawer-drop').innerText = driver.drop;
                document.getElementById('drawer-fare').innerText = driver.fare;
                document.getElementById('drawer-passenger').innerText = driver.riderName;

                if (driver.lat != null && driver.lng != null && driver.destLat != null && driver.destLng != null &&
                    Number.isFinite(Number(driver.lat)) && Number.isFinite(Number(driver.lng)) &&
                    Number.isFinite(Number(driver.destLat)) && Number.isFinite(Number(driver.destLng))) {
                    drawRoute([driver.lat, driver.lng], [driver.destLat, driver.destLng]);
                } else {
                    clearRoute();
                }
            } else {
                tripCard.classList.add('hidden');
                clearRoute();
            }

            document.getElementById('inspector-drawer').classList.remove('translate-x-[110%]');
            if (driver.lat != null && driver.lng != null && Number.isFinite(Number(driver.lat)) && Number.isFinite(Number(driver.lng))) STATE.map.easeTo({ center: [Number(driver.lng), Number(driver.lat)], duration: 600 });
            lucide.createIcons();
        }

        // Open Inspector Drawer for Waiting Rider
        function openRiderInspector(rider) {
            document.getElementById('drawer-dispatch-history')?.classList.add('hidden');
            STATE.selectedEntity = { type: 'rider', data: rider };
            document.getElementById('drawer-avatar').innerText = '🚶';
            document.getElementById('drawer-title').innerText = rider.name;
            document.getElementById('drawer-subtitle').innerText = `Customer • Requested ride`;

            const dot = document.getElementById('drawer-status-dot');
            const statusText = document.getElementById('drawer-status-text');
            dot.className = 'w-2.5 h-2.5 rounded-full bg-amber-glow animate-ping';
            statusText.className = 'text-xs font-bold text-amber-glow';
            statusText.innerText = rider.waitMins == null ? 'WAITING FOR DRIVER' : `WAITING (${rider.waitMins} MINS)`;

            document.getElementById('drawer-battery').innerText = 'N/A (Pedestrian)';
            document.getElementById('drawer-speed').innerText = 'Not applicable';
            document.getElementById('drawer-rating').innerText = rider.rating == null ? 'Not rated' : `${rider.rating} ★`;
            document.getElementById('drawer-trips').innerText = rider.trips == null ? 'Not available' : rider.trips.toLocaleString();
            document.getElementById('drawer-phone').innerText = rider.phone || 'Not provided';
            document.getElementById('drawer-dl').innerText = 'Customer record';
            document.getElementById('drawer-category').innerText = 'Ride request';

            const tripCard = document.getElementById('drawer-trip-card');
            tripCard.classList.remove('hidden');
            document.getElementById('drawer-trip-id').innerText = `#${rider.ride_id || rider.id}`;
            document.getElementById('drawer-pickup').innerText = rider.pickup;
            document.getElementById('drawer-drop').innerText = rider.targetDrop;
            document.getElementById('drawer-fare').innerText = rider.fare || 'Not available';
            document.getElementById('drawer-passenger').innerText = rider.name;

            clearRoute();
            document.getElementById('inspector-drawer').classList.remove('translate-x-[110%]');
            if (rider.lat != null && rider.lng != null && Number.isFinite(Number(rider.lat)) && Number.isFinite(Number(rider.lng))) STATE.map.easeTo({ center: [Number(rider.lng), Number(rider.lat)], duration: 600 });
            lucide.createIcons();
        }

        async function openRideInspector(ride) {
            if (!ride) return;
            STATE.selectedEntity = { type: 'ride', data: ride };
            document.getElementById('drawer-avatar').innerText = '🛺';
            document.getElementById('drawer-title').innerText = 'Ride #' + String(ride.id || '').slice(0, 8);
            document.getElementById('drawer-subtitle').innerText = (ride.status || 'UNKNOWN') + ' • ' + (ride.dispatch_status || 'No active offer');

            const dot = document.getElementById('drawer-status-dot');
            const statusText = document.getElementById('drawer-status-text');
            const isOffered = Boolean(ride.current_offer);
            dot.className = 'w-2.5 h-2.5 rounded-full ' + (isOffered ? 'bg-cyan-glow animate-pulse' : 'bg-amber-glow');
            statusText.className = 'text-xs font-bold ' + (isOffered ? 'text-cyan-glow' : 'text-amber-glow');
            statusText.innerText = isOffered
                ? 'OFFER LIVE • ' + Number(ride.current_offer.expires_in_seconds || 0) + 'S LEFT'
                : (ride.dispatch_status || ride.status || 'STATUS UNAVAILABLE');

            document.getElementById('drawer-battery').innerText = 'Not applicable';
            document.getElementById('drawer-speed').innerText = 'Not applicable';
            document.getElementById('drawer-rating').innerText = 'Not available';
            document.getElementById('drawer-trips').innerText = 'Not available';
            document.getElementById('drawer-phone').innerText = 'Not available in live ride feed';
            document.getElementById('drawer-dl').innerText = 'Ride record';
            document.getElementById('drawer-category').innerText = 'Vehicle category not included in live feed';

            document.getElementById('drawer-trip-card').classList.remove('hidden');
            document.getElementById('drawer-trip-id').innerText = '#' + String(ride.id || '');
            document.getElementById('drawer-pickup').innerText = ride.pickup || 'Pickup unavailable';
            document.getElementById('drawer-drop').innerText = ride.drop || 'Destination unavailable';
            document.getElementById('drawer-fare').innerText = ride.fare || 'Fare unavailable';
            document.getElementById('drawer-passenger').innerText = ride.rider || 'Customer unavailable';

            const historyPanel = document.getElementById('drawer-dispatch-history');
            const historyContent = document.getElementById('drawer-dispatch-history-content');
            historyPanel.classList.remove('hidden');
            historyContent.textContent = 'Loading persisted ride and offer history…';
            document.getElementById('inspector-drawer').classList.remove('translate-x-[110%]');
            clearRoute();
            lucide.createIcons();

            try {
                const response = await fetch('/api/v1/admin/rides/' + encodeURIComponent(ride.id));
                if (!response.ok) throw new Error('Ride history request failed (' + response.status + ').');
                const detail = await response.json();
                historyContent.innerHTML = '';

                const appendSection = (heading, items, describe) => {
                    const section = document.createElement('div');
                    section.className = 'space-y-1.5';
                    const title = document.createElement('p');
                    title.className = 'text-[10px] uppercase font-bold tracking-wider text-cyan-glow';
                    title.textContent = heading + ' (' + items.length + ')';
                    section.appendChild(title);
                    if (!items.length) {
                        const empty = document.createElement('p');
                        empty.className = 'text-[11px] text-slate-500';
                        empty.textContent = 'No records.';
                        section.appendChild(empty);
                    }
                    items.forEach(item => {
                        const row = document.createElement('div');
                        row.className = 'rounded-lg border border-border/60 bg-surface/60 p-2';
                        const primary = document.createElement('p');
                        primary.className = 'text-[11px] font-semibold text-slate-200';
                        primary.textContent = describe(item);
                        row.appendChild(primary);
                        const meta = document.createElement('p');
                        meta.className = 'mt-1 text-[10px] text-slate-500 break-words';
                        meta.textContent = item.responded_at || item.created_at || item.offered_at || item.expires_at || 'Timestamp unavailable';
                        row.appendChild(meta);
                        section.appendChild(row);
                    });
                    historyContent.appendChild(section);
                };

                appendSection('Dispatch offer attempts', detail.offer_history || [], item => {
                    const reason = item.rejection_reason ? ' · ' + item.rejection_reason : '';
                    return String(item.status || 'UNKNOWN') + ' · Driver ' + String(item.driver_id || 'unavailable') + reason;
                });
                appendSection('Ride state events', detail.timeline || [], item => {
                    return String(item.previous_status || 'START') + ' → ' + String(item.new_status || 'UNKNOWN') +
                        ' · ' + String(item.trigger_actor || 'SYSTEM') +
                        (item.notes ? ' · ' + String(item.notes) : '');
                });
            } catch (error) {
                historyContent.textContent = 'Persisted history unavailable: ' + String(error.message || error);
            }
            lucide.createIcons();
        }

        function closeInspectorDrawer() {
            document.getElementById('drawer-dispatch-history')?.classList.add('hidden');
            document.getElementById('inspector-drawer').classList.add('translate-x-[110%]');
            clearRoute();
        }

        // Draw a visual connector for the selected active ride. This is not road routing.
        function drawRoute(from, to) {
            clearRoute();
            if (!STATE.map || !STATE.mapReady) return;
            const coordinates = [[Number(from[1]), Number(from[0])], [Number(to[1]), Number(to[0])]];
            if (!coordinates.flat().every(Number.isFinite)) return;
            const sourceId = 'selected-ride-route';
            if (STATE.map.getSource(sourceId)) STATE.map.removeSource(sourceId);
            STATE.map.addSource(sourceId, {
                type: 'geojson',
                data: { type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates } }
            });
            STATE.map.addLayer({
                id: sourceId,
                type: 'line',
                source: sourceId,
                paint: { 'line-color': '#00F2FE', 'line-width': 4, 'line-opacity': 0.85, 'line-dasharray': [2, 2] }
            });
            STATE.routePolyline = sourceId;
        }

        function clearRoute() {
            if (!STATE.map || !STATE.routePolyline) return;
            if (STATE.map.getLayer(STATE.routePolyline)) STATE.map.removeLayer(STATE.routePolyline);
            if (STATE.map.getSource(STATE.routePolyline)) STATE.map.removeSource(STATE.routePolyline);
            STATE.routePolyline = null;
        }

        // Survey of India 1:1M district outlines are a display reference only.
        // They are intentionally disconnected from booking/serviceability logic.
        async function renderBiharDistrictBoundaries() {
            if (!STATE.map || !STATE.mapReady || typeof mapboxgl === 'undefined') return;
            const sourceId = 'soi-bihar-districts-source';
            try {
                const response = await fetch('/api/v1/location/bihar/district-boundaries?v=2', {
                    credentials: 'same-origin',
                    cache: 'default',
                    headers: { 'Accept': 'application/geo+json, application/json' }
                });
                if (!response.ok) {
                    throw new Error('Bihar district reference request failed (' + response.status + ').');
                }
                const document = await response.json();
                const expectedCodes = new Set(
                    Array.from({ length: 38 }, (_, index) => String(203 + index))
                );
                const receivedCodes = new Set();
                if (document?.type !== 'FeatureCollection' ||
                    document?.source_metadata?.target_crs !== 'EPSG:4326' ||
                    document?.source_metadata?.district_count !== 38 ||
                    document?.source_metadata?.operational_use_allowed !== false ||
                    !Array.isArray(document.features) || document.features.length !== 38 ||
                    !Array.isArray(document.bbox) || document.bbox.length !== 4 ||
                    !document.bbox.every(Number.isFinite)) {
                    throw new Error('Bihar district reference failed its 38-district display-only data contract.');
                }
                for (const feature of document.features) {
                    const properties = feature?.properties || {};
                    const code = String(properties.district_lgd || '');
                    if (!expectedCodes.has(code) || receivedCodes.has(code) ||
                        properties.state_lgd !== '10' ||
                        !String(properties.district || '').trim() ||
                        properties.operational_use_allowed !== false) {
                        throw new Error('Bihar district identity or display-only metadata is invalid.');
                    }
                    receivedCodes.add(code);
                    const geometryType = feature?.geometry?.type;
                    if (properties.render_mode === 'POLYGON') {
                        if (!['Polygon', 'MultiPolygon'].includes(geometryType)) {
                            throw new Error('Polygon render mode has an incompatible geometry type.');
                        }
                    } else if (properties.render_mode === 'OUTLINE_ONLY') {
                        if (!['LineString', 'MultiLineString'].includes(geometryType)) {
                            throw new Error('Outline-only render mode has an incompatible geometry type.');
                        }
                    } else {
                        throw new Error('Unknown Bihar district render mode.');
                    }
                }
                if (receivedCodes.size !== expectedCodes.size ||
                    [...expectedCodes].some(code => !receivedCodes.has(code))) {
                    throw new Error('The Bihar district reference is missing one or more LGD districts.');
                }
                const samastipur = document.features.find(
                    feature => String(feature?.properties?.district_lgd) === '221'
                );
                const outlineOnlyFeatures = document.features.filter(
                    feature => feature?.properties?.render_mode === 'OUTLINE_ONLY'
                );
                if (!samastipur ||
                    samastipur.properties.render_mode !== 'POLYGON' ||
                    samastipur.properties.geometry_status !== 'INVALID_SOURCE_SIMPLIFIED_RING_VALID_FOR_DISPLAY' ||
                    samastipur.properties.display_boundary_unchanged !== true ||
                    !['Polygon', 'MultiPolygon'].includes(samastipur.geometry?.type) ||
                    outlineOnlyFeatures.length !== 0) {
                    throw new Error('Samastipur must be a valid display-only polygon after simplified-ring validation.');
                }

                const existing = STATE.map.getSource(sourceId);
                if (existing) {
                    existing.setData(document);
                } else {
                    STATE.map.addSource(sourceId, { type: 'geojson', data: document });
                }

                if (!STATE.map.getLayer('soi-bihar-districts-fill')) {
                    STATE.map.addLayer({
                        id: 'soi-bihar-districts-fill',
                        type: 'fill',
                        source: sourceId,
                        filter: ['==', ['get', 'render_mode'], 'POLYGON'],
                        paint: {
                            'fill-color': '#0E7490',
                            'fill-opacity': 0.055
                        }
                    });
                }
                if (!STATE.map.getLayer('soi-bihar-districts-outline')) {
                    STATE.map.addLayer({
                        id: 'soi-bihar-districts-outline',
                        type: 'line',
                        source: sourceId,
                        filter: ['==', ['get', 'render_mode'], 'POLYGON'],
                        paint: {
                            'line-color': '#67E8F9',
                            'line-width': 1.6,
                            'line-opacity': 0.82
                        }
                    });
                }
                if (!STATE.map.getLayer('soi-bihar-districts-outline-only')) {
                    STATE.map.addLayer({
                        id: 'soi-bihar-districts-outline-only',
                        type: 'line',
                        source: sourceId,
                        filter: ['==', ['get', 'render_mode'], 'OUTLINE_ONLY'],
                        paint: {
                            'line-color': '#FBBF24',
                            'line-width': 2.4,
                            'line-dasharray': [2, 1.5],
                            'line-opacity': 0.95
                        }
                    });
                    STATE.map.on('click', 'soi-bihar-districts-outline-only', () => {
                        showToast('Samastipur source polygon has a self-intersection. Outline only; not valid for serviceability or activation.');
                    });
                }
                if (!STATE.map.getLayer('soi-bihar-districts-labels')) {
                    STATE.map.addLayer({
                        id: 'soi-bihar-districts-labels',
                        type: 'symbol',
                        source: sourceId,
                        layout: {
                            'text-field': ['get', 'district'],
                            'text-size': 11,
                            'text-font': ['Open Sans Semibold', 'Arial Unicode MS Bold'],
                            'text-allow-overlap': false,
                            'text-ignore-placement': false
                        },
                        paint: {
                            'text-color': '#E2E8F0',
                            'text-halo-color': '#0B1220',
                            'text-halo-width': 1.3
                        }
                    });
                }
                if (!STATE.mapHasFitLiveEntities) {
                    const [west, south, east, north] = document.bbox;
                    if (west < east && south < north) {
                        STATE.map.fitBounds([[west, south], [east, north]], {
                            padding: { top: 112, right: 72, bottom: 96, left: 72 },
                            maxZoom: 6.5,
                            duration: 0
                        });
                    }
                }
                if (STATE.biharDistrictClickMap !== STATE.map) {
                    STATE.map.on('click', 'soi-bihar-districts-fill', event => {
                        const district = event?.features?.[0]?.properties?.district || 'District';
                        showToast(district + ' · Survey of India display reference only.');
                    });
                    STATE.biharDistrictClickMap = STATE.map;
                }
            } catch (error) {
                console.error('Bihar district reference overlay unavailable:', error);
                showToast('Bihar district reference overlay unavailable. Live fleet map remains available.');
            }
        }


        // Survey of India 1:1M subdistrict polygons are a display-only
        // reference for all 38 Bihar districts. These lines never feed
        // serviceability, booking, fares, dispatch or geofence activation.
        async function renderBiharSubdistrictBoundaries() {
            if (!STATE.map || !STATE.mapReady || typeof mapboxgl === 'undefined') return;
            if (STATE.map.getZoom() < 7) return;
            if (STATE.biharSubdistrictLoadedMap === STATE.map ||
                STATE.biharSubdistrictLoadingMap === STATE.map) return;
            STATE.biharSubdistrictLoadingMap = STATE.map;
            const sourceId = 'soi-bihar-subdistricts-source';
            const expectedByDistrict = {
                '203': { name: 'Pashchim Champaran', first: 1013, last: 1030 },
                '204': { name: 'Purba Champaran', first: 1031, last: 1057 },
                '205': { name: 'Sheohar', first: 1058, last: 1062 },
                '206': { name: 'Sitamarhi', first: 1063, last: 1079 },
                '207': { name: 'Madhubani', first: 1080, last: 1100 },
                '208': { name: 'Supaul', first: 1101, last: 1111 },
                '209': { name: 'Araria', first: 1112, last: 1120 },
                '210': { name: 'Kishanganj', first: 1121, last: 1127 },
                '211': { name: 'Purnia', first: 1128, last: 1141 },
                '212': { name: 'Katihar', first: 1142, last: 1157 },
                '213': { name: 'Madhepura', first: 1158, last: 1170 },
                '214': { name: 'Saharsa', first: 1171, last: 1180 },
                '215': { name: 'Darbhanga', first: 1181, last: 1198 },
                '216': { name: 'Muzaffarpur', first: 1199, last: 1214 },
                '217': { name: 'Gopalganj', first: 1215, last: 1228 },
                '218': { name: 'Siwan', first: 1229, last: 1247 },
                '219': { name: 'Saran', first: 1248, last: 1267 },
                '220': { name: 'Vaishali', first: 1268, last: 1283 },
                '221': { name: 'Samastipur', first: 1284, last: 1303 },
                '222': { name: 'Begusarai', first: 1304, last: 1321 },
                '223': { name: 'Khagaria', first: 1322, last: 1328 },
                '224': { name: 'Bhagalpur', first: 1329, last: 1344 },
                '225': { name: 'Banka', first: 1345, last: 1355 },
                '226': { name: 'Munger', first: 1356, last: 1364 },
                '227': { name: 'Lakhisarai', first: 1365, last: 1371 },
                '228': { name: 'Sheikhpura', first: 1372, last: 1377 },
                '229': { name: 'Nalanda', first: 1378, last: 1397 },
                '230': { name: 'Patna', first: 1398, last: 1420 },
                '231': { name: 'Bhojpur', first: 1421, last: 1434 },
                '232': { name: 'Buxar', first: 1435, last: 1445 },
                '233': { name: 'Kaimur (Bhabua)', first: 1446, last: 1456 },
                '234': { name: 'Rohtas', first: 1457, last: 1475 },
                '235': { name: 'Aurangabad', first: 1476, last: 1486 },
                '236': { name: 'Gaya', first: 1487, last: 1510 },
                '237': { name: 'Nawada', first: 1511, last: 1524 },
                '238': { name: 'Jamui', first: 1525, last: 1534 },
                '239': { name: 'Jehanabad', first: 1535, last: 1541 },
                '240': { name: 'Arwal', first: 1542, last: 1546 }
            };
            try {
                const response = await fetch('/api/v1/location/bihar/subdistrict-boundaries?v=2', {
                    credentials: 'same-origin',
                    cache: 'default',
                    headers: { 'Accept': 'application/geo+json, application/json' }
                });
                if (!response.ok) {
                    throw new Error('Bihar subdistrict reference request failed (' + response.status + ').');
                }
                const document = await response.json();
                const metadata = document?.source_metadata || {};
                if (document?.type !== 'FeatureCollection' ||
                    metadata?.target_crs !== 'EPSG:4326' ||
                    metadata?.state_lgd !== '10' ||
                    metadata?.district_count !== 38 ||
                    metadata?.subdistrict_count !== 534 ||
                    metadata?.operational_use_allowed !== false ||
                    Object.keys(expectedByDistrict).length !== 38 ||
                    !metadata?.subdistrict_counts_by_district_lgd ||
                    !metadata?.district_names_by_lgd ||
                    Object.entries(expectedByDistrict).some(([code, expected]) => {
                        const count = expected.last - expected.first + 1;
                        return metadata.subdistrict_counts_by_district_lgd[code] !== count ||
                            metadata.district_names_by_lgd[code] !== expected.name;
                    }) ||
                    !Array.isArray(document.features) || document.features.length !== 534 ||
                    !Array.isArray(document.bbox) || document.bbox.length !== 4 ||
                    !document.bbox.every(Number.isFinite)) {
                    throw new Error('Bihar subdistrict reference failed its 534-feature / 38-district display-only data contract.');
                }

                const receivedByDistrict = Object.fromEntries(
                    Object.keys(expectedByDistrict).map(code => [code, new Set()])
                );
                for (const feature of document.features) {
                    const properties = feature?.properties || {};
                    const districtCode = String(properties.district_lgd || '');
                    const code = String(properties.subdistrict_lgd || '');
                    const expected = expectedByDistrict[districtCode];
                    const geometryType = feature?.geometry?.type;
                    const codeNumber = Number(code);
                    if (!expected || !/^\d{5}$/.test(code) ||
                        codeNumber < expected.first || codeNumber > expected.last ||
                        receivedByDistrict[districtCode].has(code) ||
                        properties.district !== expected.name ||
                        properties.state_lgd !== '10' ||
                        properties.operational_use_allowed !== false ||
                        properties.subdistrict_type_status !== 'NOT_SPECIFIED_IN_SOURCE' ||
                        properties.subdistrict_type !== null ||
                        !['Polygon', 'MultiPolygon'].includes(geometryType)) {
                        throw new Error('Bihar subdistrict identity, geometry or display-only metadata is invalid.');
                    }
                    receivedByDistrict[districtCode].add(code);
                }
                for (const [districtCode, expected] of Object.entries(expectedByDistrict)) {
                    const received = receivedByDistrict[districtCode];
                    const expectedCount = expected.last - expected.first + 1;
                    if (received.size !== expectedCount ||
                        Array.from({ length: expectedCount }, (_, index) =>
                            String(expected.first + index).padStart(5, '0')
                        ).some(code => !received.has(code))) {
                        throw new Error('The Bihar subdistrict reference is missing LGD units for ' + expected.name + '.');
                    }
                }

                const existing = STATE.map.getSource(sourceId);
                if (existing) {
                    existing.setData(document);
                } else {
                    STATE.map.addSource(sourceId, { type: 'geojson', data: document });
                }

                if (!STATE.map.getLayer('soi-bihar-subdistricts-outline')) {
                    const beforeLayer = STATE.map.getLayer('soi-bihar-districts-outline')
                        ? 'soi-bihar-districts-outline'
                        : undefined;
                    STATE.map.addLayer({
                        id: 'soi-bihar-subdistricts-outline',
                        type: 'line',
                        source: sourceId,
                        minzoom: 7,
                        paint: {
                            'line-color': '#A78BFA',
                            'line-width': ['interpolate', ['linear'], ['zoom'], 7, 0.7, 11, 1.5],
                            'line-opacity': 0.82,
                            'line-dasharray': [1.5, 1]
                        }
                    }, beforeLayer);
                }
                if (!STATE.map.getLayer('soi-bihar-subdistricts-labels')) {
                    STATE.map.addLayer({
                        id: 'soi-bihar-subdistricts-labels',
                        type: 'symbol',
                        source: sourceId,
                        minzoom: 9.5,
                        layout: {
                            'text-field': ['get', 'subdistrict'],
                            'text-size': 9,
                            'text-font': ['Open Sans Regular', 'Arial Unicode MS Regular'],
                            'text-allow-overlap': false,
                            'text-ignore-placement': false
                        },
                        paint: {
                            'text-color': '#DDD6FE',
                            'text-halo-color': '#0B1220',
                            'text-halo-width': 1.1
                        }
                    });
                }
                if (STATE.biharSubdistrictClickMap !== STATE.map) {
                    STATE.map.on('click', 'soi-bihar-subdistricts-outline', event => {
                        const properties = event?.features?.[0]?.properties || {};
                        const name = String(properties.subdistrict || 'Subdistrict');
                        const district = String(properties.district || 'Bihar');
                        showToast(
                            name + ' · ' + district +
                            ' · Survey of India display reference only; administrative unit type not specified.'
                        );
                    });
                    STATE.biharSubdistrictClickMap = STATE.map;
                }
                STATE.biharSubdistrictLoadedMap = STATE.map;
                STATE.biharSubdistrictLoadingMap = null;
            } catch (error) {
                STATE.biharSubdistrictLoadingMap = null;
                console.error('Bihar subdistrict reference overlay unavailable:', error);
                showToast('Bihar subdistrict reference overlay unavailable. District and live fleet layers remain available.');
            }
        }

        function _zonePolygonColor(zone) {
            if (!zone || !zone.is_active) return '#64748B';
            const t = String(zone.zone_type || '').toUpperCase();
            if (t === 'SERVICE_AREA') return '#10B981';
            if (t === 'AIRPORT_ZONE') return '#00F2FE';
            if (t === 'HIGH_DENSITY_CORRIDOR') return '#F59E0B';
            if (t === 'RESTRICTED_ZONE' || t === 'RESTRICTED') return '#EF4444';
            return '#38BDF8';
        }

        function _extractZoneGeometry(zone) {
            let geometry = zone && zone.geometry;
            let coords = zone && zone.coordinates;
            if (typeof geometry === 'string') {
                try { geometry = JSON.parse(geometry); } catch (_) { geometry = null; }
            }
            if (typeof coords === 'string') {
                try { coords = JSON.parse(coords); } catch (_) { coords = []; }
            }
            const candidate = geometry || (
                coords && !Array.isArray(coords) && ['Polygon', 'MultiPolygon'].includes(coords.type)
                    ? coords
                    : null
            );
            if (candidate && ['Polygon', 'MultiPolygon'].includes(candidate.type) && Array.isArray(candidate.coordinates)) {
                return candidate;
            }
            if (!Array.isArray(coords) || coords.length < 3) return null;
            const ring = coords
                .map(pt => Array.isArray(pt) ? [Number(pt[0]), Number(pt[1])] : [Number(pt?.lng), Number(pt?.lat)])
                .filter(pair => Number.isFinite(pair[0]) && Number.isFinite(pair[1]));
            if (ring.length < 3) return null;
            const first = ring[0];
            const last = ring[ring.length - 1];
            if (first[0] !== last[0] || first[1] !== last[1]) ring.push([first[0], first[1]]);
            return ring.length >= 4 ? { type: 'Polygon', coordinates: [ring] } : null;
        }

        function _extendBoundsFromCoordinates(bounds, value) {
            if (!Array.isArray(value)) return;
            if (value.length === 2 && Number.isFinite(Number(value[0])) && Number.isFinite(Number(value[1]))) {
                bounds.extend([Number(value[0]), Number(value[1])]);
                return;
            }
            value.forEach(child => _extendBoundsFromCoordinates(bounds, child));
        }

        function _countGeometryVertices(value) {
            if (!Array.isArray(value)) return 0;
            if (value.length === 2 && Number.isFinite(Number(value[0])) && Number.isFinite(Number(value[1]))) return 1;
            return value.reduce((total, child) => total + _countGeometryVertices(child), 0);
        }

        function renderGeofencePolygons() {
            if (!STATE.map || !STATE.mapReady) return;
            const sourceId = 'admin-geofences-source';
            const fillLayerId = 'admin-geofences-fill';
            const outlineLayerId = 'admin-geofences-outline';
            const features = [];
            (STATE.geofences || []).forEach(zone => {
                const geometry = _extractZoneGeometry(zone);
                if (!geometry) return;
                features.push({
                    type: 'Feature',
                    properties: {
                        id: String(zone.id || ''),
                        name: String(zone.name || 'Geofence'),
                        zone_type: String(zone.zone_type || ''),
                        city_code: String(zone.city_code || ''),
                        surge_multiplier: Number(zone.surge_multiplier || 1.0),
                        is_active: Boolean(zone.is_active),
                        color: _zonePolygonColor(zone),
                    },
                    geometry,
                });
            });
            const geojson = { type: 'FeatureCollection', features };
            const existingSource = STATE.map.getSource(sourceId);
            if (existingSource) {
                existingSource.setData(geojson);
                return;
            }
            STATE.map.addSource(sourceId, { type: 'geojson', data: geojson });
            STATE.map.addLayer({
                id: fillLayerId,
                type: 'fill',
                source: sourceId,
                paint: {
                    'fill-color': ['get', 'color'],
                    'fill-opacity': ['case', ['boolean', ['get', 'is_active'], true], 0.14, 0.05],
                },
            });
            STATE.map.addLayer({
                id: outlineLayerId,
                type: 'line',
                source: sourceId,
                paint: {
                    'line-color': ['get', 'color'],
                    'line-width': 2,
                    'line-opacity': ['case', ['boolean', ['get', 'is_active'], true], 0.85, 0.35],
                },
            });
            STATE.map.on('click', fillLayerId, (e) => {
                const props = e?.features?.[0]?.properties;
                if (props) {
                    showToast(`${props.name} (${props.zone_type}) • ${Number(props.surge_multiplier || 1.0).toFixed(1)}x`);
                }
            });
        }

        async function focusGeofenceOnMap(zone) {
            if (!zone || !zone.id) return;
            switchTab('map');

            // The national directory intentionally omits large polygon payloads.
            // Fetch only the selected boundary when the operator requests a map preview.
            if (!_extractZoneGeometry(zone)) {
                try {
                    const headers = {};
                    if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
                    const response = await fetch(
                        '/api/v1/admin/geofences/' + encodeURIComponent(zone.id),
                        { credentials: 'same-origin', headers, cache: 'no-store' }
                    );
                    const payload = await response.json().catch(() => ({}));
                    if (!response.ok) {
                        throw new Error(payload.detail || 'Could not load the selected service-area boundary.');
                    }
                    zone = { ...zone, ...payload };
                    const index = (STATE.geofences || []).findIndex((item) => String(item.id) === String(zone.id));
                    if (index >= 0) STATE.geofences[index] = zone;
                } catch (error) {
                    showToast(error.message || 'Unable to load the selected boundary', 'error');
                    return;
                }
            }

            renderGeofencePolygons();
            const geometry = _extractZoneGeometry(zone);
            if (geometry && STATE.map && STATE.mapReady && typeof mapboxgl !== 'undefined') {
                const bounds = new mapboxgl.LngLatBounds();
                _extendBoundsFromCoordinates(bounds, geometry.coordinates);
                if (!bounds.isEmpty()) {
                    STATE.map.fitBounds(bounds, { padding: 90, maxZoom: 14, duration: 900 });
                }
            }
            showToast(`Previewing ${zone.name} boundary on live map`);
        }

        function initCommandMapSearch() {
            const input = document.getElementById('command-map-place-search');
            const btn = document.getElementById('command-map-search-btn');
            const clearBtn = document.getElementById('command-map-search-clear');
            const resultsBox = document.getElementById('command-map-search-results');
            if (!input || !btn) return;
            const toggleClear = () => {
                if (clearBtn) clearBtn.classList.toggle('hidden', !input.value.trim());
            };
            input.addEventListener('input', toggleClear);
            input.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    searchCommandMapPlaces();
                }
            });
            btn.addEventListener('click', searchCommandMapPlaces);
            clearBtn?.addEventListener('click', () => {
                input.value = '';
                toggleClear();
                if (resultsBox) {
                    resultsBox.innerHTML = '';
                    resultsBox.classList.add('hidden');
                }
                STATE.searchMarker?.remove();
                STATE.searchMarker = null;
            });
        }

        async function searchCommandMapPlaces() {
            const input = document.getElementById('command-map-place-search');
            const typeSel = document.getElementById('command-map-place-type');
            const resultsBox = document.getElementById('command-map-search-results');
            if (!input || !resultsBox) return;
            const query = input.value.trim();
            if (!query) {
                showToast('Enter a village, city, hospital, shop, or 6-digit PIN', 'error');
                return;
            }
            const center = STATE.map?.getCenter?.();
            const payload = {
                query,
                place_type: typeSel?.value || null,
                session_token: STATE.mapSearchSessionToken,
                limit: 8,
            };
            if (center && Number.isFinite(center.lat) && Number.isFinite(center.lng)) {
                payload.proximity_lat = center.lat;
                payload.proximity_lng = center.lng;
            }
            try {
                const res = await fetch('/api/v1/location/search', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(data.detail || 'Place search failed', 'error');
                    return;
                }
                const results = Array.isArray(data.results) ? data.results : [];
                STATE.mapSearchResults = results;
                resultsBox.replaceChildren();
                resultsBox.classList.remove('hidden');
                if (!results.length) {
                    const empty = document.createElement('div');
                    empty.className = 'p-3 text-xs text-slate-400 font-mono text-center';
                    empty.textContent = 'No Indian places or PINs matched "' + query + '".';
                    resultsBox.appendChild(empty);
                    return;
                }
                results.forEach(place => {
                    const row = document.createElement('div');
                    row.className = 'p-2.5 hover:bg-card/80 transition-colors space-y-1.5';
                    const header = document.createElement('div');
                    header.className = 'flex items-start justify-between gap-2';
                    const titleWrap = document.createElement('div');
                    const title = document.createElement('div');
                    title.className = 'text-xs font-bold text-white';
                    title.textContent = place.name || place.full_address || 'Unknown Place';
                    const sub = document.createElement('div');
                    sub.className = 'text-[10px] text-slate-400 leading-snug';
                    sub.textContent = [place.full_address, place.pincode ? ('PIN ' + place.pincode) : ''].filter(Boolean).join(' • ');
                    titleWrap.append(title, sub);
                    const badge = document.createElement('span');
                    badge.className = 'px-1.5 py-0.5 rounded text-[9px] font-mono font-bold shrink-0 ' +
                        (place.is_verified ? 'bg-emerald-dim text-emerald-glow' : 'bg-surface text-cyan-glow border border-border');
                    badge.textContent = (place.place_type || 'PLACE') + (place.is_verified ? ' ✓' : '');
                    header.append(titleWrap, badge);

                    const actions = document.createElement('div');
                    actions.className = 'flex flex-wrap items-center gap-1.5';
                    const flyBtn = document.createElement('button');
                    flyBtn.type = 'button';
                    flyBtn.className = 'px-2 py-0.5 rounded bg-cyan-glow text-black font-bold text-[10px]';
                    flyBtn.textContent = 'Fly To';
                    flyBtn.addEventListener('click', () => flyToSearchedPlace(place));

                    const geoBtn = document.createElement('button');
                    geoBtn.type = 'button';
                    geoBtn.className = 'px-2 py-0.5 rounded bg-amber-dim text-amber-glow border border-amber-glow/30 font-bold text-[10px]';
                    geoBtn.textContent = '+ Geofence';
                    geoBtn.addEventListener('click', () => prefillGeofenceFromPlace(place));

                    const verifyBtn = document.createElement('button');
                    verifyBtn.type = 'button';
                    verifyBtn.className = 'px-2 py-0.5 rounded bg-emerald-dim text-emerald-glow border border-emerald-glow/30 font-bold text-[10px]';
                    verifyBtn.textContent = place.is_verified ? 'Edit Verified' : '+ Verify Place';
                    verifyBtn.addEventListener('click', () => quickSaveVerifiedPlace(place));

                    actions.append(flyBtn, geoBtn, verifyBtn);
                    row.append(header, actions);
                    resultsBox.appendChild(row);
                });
            } catch (err) {
                console.error('Command map place search failed:', err);
                showToast('Network error during place search', 'error');
            }
        }

        async function _resolvePlaceCoords(place) {
            if (place && place.latitude != null && place.longitude != null &&
                Number.isFinite(Number(place.latitude)) && Number.isFinite(Number(place.longitude))) {
                return { ...place, latitude: Number(place.latitude), longitude: Number(place.longitude) };
            }
            if (!place || !place.mapbox_id) return null;
            try {
                const res = await fetch('/api/v1/location/search/retrieve', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        mapbox_id: place.mapbox_id,
                        session_token: STATE.mapSearchSessionToken,
                    }),
                });
                if (!res.ok) return null;
                const data = await res.json();
                return data.place || data;
            } catch (_) {
                return null;
            }
        }

        async function flyToSearchedPlace(place) {
            const resolved = await _resolvePlaceCoords(place);
            if (!resolved || !Number.isFinite(Number(resolved.latitude)) || !Number.isFinite(Number(resolved.longitude))) {
                showToast('Coordinates unavailable for this place', 'error');
                return;
            }
            const lat = Number(resolved.latitude);
            const lng = Number(resolved.longitude);
            switchTab('map');
            if (STATE.map && typeof mapboxgl !== 'undefined') {
                STATE.searchMarker?.remove();
                const el = document.createElement('div');
                el.className = 'w-6 h-6 rounded-full bg-rose-500 border-2 border-white shadow-xl flex items-center justify-center text-[11px]';
                el.textContent = '📍';
                el.title = resolved.name || 'Searched place';
                STATE.searchMarker = new mapboxgl.Marker({ element: el, anchor: 'bottom' })
                    .setLngLat([lng, lat])
                    .addTo(STATE.map);
                STATE.map.flyTo({ center: [lng, lat], zoom: 14.5, duration: 1100 });
            }
            showToast(`Centered on ${resolved.name || 'selected place'}`);
        }

        async function prefillGeofenceFromPlace(place) {
            const resolved = await _resolvePlaceCoords(place);
            if (!resolved || !Number.isFinite(Number(resolved.latitude)) || !Number.isFinite(Number(resolved.longitude))) {
                showToast('Coordinates unavailable for this place', 'error');
                return;
            }
            await ensureOperatingCitiesLoaded();
            populateOperatingCitySelectors();
            resetGeofenceEditor();
            document.getElementById('geo-name').value = resolved.name || 'New Geofence Zone';
            document.getElementById('geo-type').value = 'HIGH_DENSITY_CORRIDOR';
            const candidateCode = String(resolved.city || '').toUpperCase().replace(/[^A-Z0-9_]/g, '_').slice(0, 32);
            const citySelect = document.getElementById('geo-city-code');
            if (citySelect) {
                const matched = OPERATING_CITIES_LIST.find(c => c.city_code === candidateCode && c.catalog_active);
                citySelect.value = matched ? matched.city_code : '';
            }
            onGeoTypeChange();
            switchTab('geofences');
            showToast(`Loaded "${resolved.name || 'place'}" into Geofence editor. Enter administrator-supplied polygon coordinates.`);
        }

        async function quickSaveVerifiedPlace(place) {
            const resolved = await _resolvePlaceCoords(place);
            if (!resolved || !Number.isFinite(Number(resolved.latitude)) || !Number.isFinite(Number(resolved.longitude))) {
                showToast('Coordinates unavailable to verify place', 'error');
                return;
            }
            document.getElementById('vp-name').value = resolved.name || '';
            document.getElementById('vp-type').value = resolved.place_type || 'LANDMARK';
            document.getElementById('vp-pincode').value = resolved.pincode || '';
            document.getElementById('vp-city').value = resolved.city || '';
            document.getElementById('vp-district').value = resolved.district || '';
            document.getElementById('vp-state').value = resolved.state || '';
            document.getElementById('vp-lat').value = resolved.latitude;
            document.getElementById('vp-lng').value = resolved.longitude;
            document.getElementById('vp-full-address').value = resolved.full_address || resolved.name || '';
            document.getElementById('vp-is-verified').checked = true;
            switchTab('places');
            showToast(`Loaded "${resolved.name}" into Verified Places editor`);
        }

        async function loadVerifiedPlacesData() {
            const tbody = document.getElementById('verified-places-table-body');
            if (!tbody) return;
            const q = document.getElementById('vp-filter-query')?.value.trim() || '';
            const placeType = document.getElementById('vp-filter-type')?.value || '';
            const params = new URLSearchParams({ limit: '100', offset: '0' });
            if (q) params.set('q', q);
            if (placeType) params.set('place_type', placeType);
            try {
                const res = await fetch('/api/v1/location/admin/places?' + params.toString());
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    tbody.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500 font-mono">Unable to load verified places (HTTP ' + res.status + ').</td></tr>';
                    showToast(err.detail || 'Failed to load verified places', 'error');
                    return;
                }
                const data = await res.json();
                STATE.verifiedPlaces = Array.isArray(data.places) ? data.places : [];
                const totalEl = document.getElementById('vp-total-count');
                if (totalEl) totalEl.innerText = data.total ?? STATE.verifiedPlaces.length;
                renderVerifiedPlacesTable();
            } catch (err) {
                console.error('Error loading verified places:', err);
                showToast('Network error loading verified places', 'error');
            }
        }

        function renderVerifiedPlacesTable() {
            const tbody = document.getElementById('verified-places-table-body');
            if (!tbody) return;
            const list = STATE.verifiedPlaces || [];
            tbody.replaceChildren();
            if (!list.length) {
                tbody.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500 font-mono">No verified places match this filter. Use Seed Baseline Places or Add one above.</td></tr>';
                return;
            }
            list.forEach(p => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                tr.innerHTML = `
                    <td class="py-3 px-4">
                        <div class="font-semibold text-white">${escHtml(p.name || '')}</div>
                        <div class="text-[10px] text-slate-400 max-w-md truncate" title="${escHtml(p.full_address || '')}">${escHtml(p.full_address || '')}</div>
                    </td>
                    <td class="py-3 px-4 font-mono text-cyan-glow text-[11px]">${escHtml(p.place_type || 'LANDMARK')}</td>
                    <td class="py-3 px-4 text-slate-300 text-[11px]">
                        <div>${escHtml([p.city, p.state].filter(Boolean).join(', ') || '—')}</div>
                        <span class="text-[10px] font-mono text-amber-glow">${escHtml(p.pincode ? 'PIN ' + p.pincode : '')}</span>
                    </td>
                    <td class="py-3 px-4 font-mono text-[11px] text-slate-400">${Number(p.latitude).toFixed(5)}, ${Number(p.longitude).toFixed(5)}</td>
                    <td class="py-3 px-4">
                        <span class="px-2 py-0.5 rounded-md font-mono text-[10px] font-bold ${p.is_verified ? 'bg-emerald-dim text-emerald-glow' : 'bg-surface text-slate-400'}">
                            ${p.is_verified ? 'VERIFIED' : 'UNVERIFIED'}
                        </span>
                    </td>
                    <td class="py-3 px-4 text-right whitespace-nowrap space-x-1.5">
                        <button type="button" data-vp-fly class="px-2 py-1 rounded bg-surface hover:bg-card border border-border text-cyan-glow text-[10px] font-bold">Map</button>
                        <button type="button" data-vp-geo class="px-2 py-1 rounded bg-amber-dim text-amber-glow border border-amber-glow/30 text-[10px] font-bold">Geofence</button>
                        <button type="button" data-vp-del class="px-2 py-1 rounded bg-crimson-dim text-crimson-glow border border-crimson-glow/30 text-[10px] font-bold">Delete</button>
                    </td>
                `;
                tr.querySelector('[data-vp-fly]')?.addEventListener('click', () => flyToSearchedPlace(p));
                tr.querySelector('[data-vp-geo]')?.addEventListener('click', () => prefillGeofenceFromPlace(p));
                tr.querySelector('[data-vp-del]')?.addEventListener('click', () => deleteVerifiedPlace(p.id, p.name));
                tbody.appendChild(tr);
            });
        }

        async function submitUpsertVerifiedPlace() {
            const name = document.getElementById('vp-name')?.value.trim() || '';
            const placeType = document.getElementById('vp-type')?.value || 'LANDMARK';
            const pincode = document.getElementById('vp-pincode')?.value.trim() || null;
            const city = document.getElementById('vp-city')?.value.trim() || null;
            const district = document.getElementById('vp-district')?.value.trim() || null;
            const state = document.getElementById('vp-state')?.value.trim() || null;
            const lat = parseFloat(document.getElementById('vp-lat')?.value);
            const lng = parseFloat(document.getElementById('vp-lng')?.value);
            const fullAddress = document.getElementById('vp-full-address')?.value.trim() || '';
            const isVerified = Boolean(document.getElementById('vp-is-verified')?.checked);

            if (name.length < 2 || fullAddress.length < 2) {
                showToast('Place name and full address (min 2 chars) are required', 'error');
                return;
            }
            if (!Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) {
                showToast('Enter valid latitude (-90..90) and longitude (-180..180)', 'error');
                return;
            }
            if (pincode && !/^[1-9][0-9]{5}$/.test(pincode)) {
                showToast('Indian PIN code must be 6 digits starting with 1-9', 'error');
                return;
            }
            try {
                const res = await fetch('/api/v1/location/admin/places', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        name,
                        full_address: fullAddress,
                        latitude: lat,
                        longitude: lng,
                        place_type: placeType,
                        pincode,
                        city,
                        district,
                        state,
                        is_verified: isVerified,
                    }),
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(data.detail || 'Failed to save verified place', 'error');
                    return;
                }
                showToast(`Saved verified place "${name}"`);
                await loadVerifiedPlacesData();
            } catch (err) {
                showToast('Network error saving verified place', 'error');
            }
        }

        async function seedBaselineVerifiedPlaces() {
            try {
                const res = await fetch('/api/v1/location/admin/places/seed', { method: 'POST' });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(data.detail || 'Failed to seed baseline places', 'error');
                    return;
                }
                showToast(`Seeded ${data.seeded ?? 0} new places (total: ${data.total_verified_places ?? 0})`);
                await loadVerifiedPlacesData();
            } catch (err) {
                showToast('Network error seeding baseline places', 'error');
            }
        }

        async function deleteVerifiedPlace(placeId, placeName) {
            if (!placeId) return;
            if (!confirm(`Delete verified place "${placeName || placeId}"?`)) return;
            try {
                const res = await fetch('/api/v1/location/admin/places/' + encodeURIComponent(placeId), {
                    method: 'DELETE',
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(data.detail || 'Failed to delete verified place', 'error');
                    return;
                }
                showToast(`Deleted "${placeName || placeId}"`);
                await loadVerifiedPlacesData();
            } catch (err) {
                showToast('Network error deleting verified place', 'error');
            }
        }

        // Map Filter Buttons
        function filterMap(type) {
            STATE.mapFilter = type;
            document.querySelectorAll('.map-filter-btn').forEach(btn => {
                btn.className = 'map-filter-btn px-3 py-1 rounded-xl text-xs font-semibold bg-surface hover:bg-card text-slate-300 border border-border font-mono';
            });
            const activeBtn = document.getElementById(`filter-${type}`);
            if (activeBtn) {
                activeBtn.className = 'map-filter-btn px-3 py-1 rounded-xl text-xs font-semibold bg-cyan-glow text-black font-mono shadow-sm';
            }
            renderMapMarkers();
        }


        function setAdminConnectionStatus(state) {
            const pill = document.getElementById('connection-status-pill');
            const dot = document.getElementById('connection-status-dot');
            const label = document.getElementById('connection-label');
            if (!pill || !dot || !label) return;
            const styles = {
                loading: ['bg-slate-800 border-slate-600 text-slate-300', 'bg-slate-400', 'CONNECTING TO ADMIN API'],
                live: ['bg-emerald-dim border-emerald-glow/30 text-emerald-glow', 'bg-emerald-glow animate-pulse', 'LIVE DATABASE FEED'],
                unavailable: ['bg-crimson-dim border-crimson-glow/30 text-crimson-glow', 'bg-crimson-glow', 'LIVE DATA UNAVAILABLE'],
                kyc: ['bg-cyan-dim border-cyan-glow/30 text-cyan-glow', 'bg-cyan-glow', 'KYC REVIEW ACCESS']
            };
            const selected = styles[state] || styles.unavailable;
            pill.className = 'flex items-center space-x-2 px-3 py-1 rounded-full border text-xs font-mono ' + selected[0];
            dot.className = 'w-2 h-2 rounded-full ' + selected[1];
            label.innerText = selected[2];
        }

        function applyAdminDataScope(scope) {
            STATE.adminDataScope = scope;
            const kycOnly = scope === 'kyc';
            document.getElementById('kyc-reviewer-scope-notice')?.classList.toggle('hidden', !kycOnly);
            const restrictedTabs = [
                'map', 'rides', 'customers', 'giftcards', 'payouts',
                'operating-cities', 'geofences', 'places', 'disputes',
                'tariffs', 'notifications', 'safety', 'audit', 'audio'
            ];
            restrictedTabs.forEach((tabId) => {
                document.getElementById('tab-btn-' + tabId)?.classList.toggle('hidden', kycOnly);
            });
            if (kycOnly && STATE.currentTab !== 'drivers') {
                switchTab('drivers');
            }
        }

        function mapKycDriverRecords(records) {
            return records.map((driver) => {
                const approvalStatus = String(driver.approval_status || 'PENDING').trim().toUpperCase();
                return {
                    id: String(driver.id || ''),
                    user_id: String(driver.user_id || ''),
                    name: driver.full_name || 'Name unavailable',
                    phone: driver.phone_number || '',
                    dl: driver.license_number || '',
                    plate: null,
                    model: null,
                    category: null,
                    status: approvalStatus,
                    approval_status: approvalStatus,
                    data_scope: 'KYC_ONLY',
                    duty_status_available: false,
                    vehicle_data_available: false,
                    lat: null,
                    lng: null
                };
            });
        }

        // Toggle Driver Duty only after the authoritative Admin API confirms the change.
        async function adminToggleDriverDuty() {
            if (!STATE.selectedEntity || STATE.selectedEntity.type !== 'driver') return;
            const driver = STATE.selectedEntity.data;
            const newStatus = driver.status === 'AVAILABLE' ? 'OFFLINE' : 'AVAILABLE';
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/admin/drivers/' + driver.id + '/duty', {
                    method: 'PUT',
                    headers: headers,
                    body: JSON.stringify({ is_online: newStatus === 'AVAILABLE', reason: 'Admin command override' })
                });
                if (!response.ok) {
                    const errorBody = await response.json().catch(() => ({}));
                    throw new Error(errorBody.detail || ('Duty update failed (HTTP ' + response.status + ').'));
                }
                const refreshed = await loadInitialData();
                const updatedDriver = STATE.drivers.find(item => String(item.id) === String(driver.id));
                if (updatedDriver) openDriverInspector(updatedDriver);
                if (refreshed) showToast('Pilot ' + driver.name + ' duty state updated to: ' + newStatus);
                else showToast('Duty update was accepted, but the live feed could not be refreshed.', 'error');
            } catch (err) {
                console.error('Admin driver duty update failed:', err);
                showToast(err.message || 'Driver duty update failed. No local status change was applied.', 'error');
                await loadInitialData();
            }
        }

        // Load Initial Data from Backend & Render Tables
        async function loadInitialData() {
            setAdminConnectionStatus('loading');
            let liveFeedLoaded = false;
            let liveFeedForbidden = false;
            let kycDriverListLoaded = false;
            STATE.driverLoadError = null;
            // 1. Require explicit Administrator Password + MFA authentication
            if (!STATE.adminToken) {
                if (STATE.adminRefreshToken) {
                    await refreshAdminSession();
                }
                if (!STATE.adminToken) {
                    openAdminLoginModal();
                    setAdminConnectionStatus('unavailable');
                    return false;
                }
            }

            await refreshCommissionManagementAccess();

            // 2. Fetch Live Real-Time Mobility Feed from Supabase via FastAPI
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                let res = await fetch('/api/v1/admin/live-feed', { headers });
                if (res.status === 401 && STATE.adminRefreshToken) {
                    const refreshed = await refreshAdminSession();
                    if (refreshed) {
                        headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                        res = await fetch('/api/v1/admin/live-feed', { headers });
                    }
                }
                if (res.status === 401) {
                    clearAdminSessionState();
                    openAdminLoginModal();
                    throw new Error('Administrator session expired. Sign in again with your password and authenticator code.');
                }
                if (res.status === 403) {
                    liveFeedForbidden = true;
                    applyAdminDataScope('kyc');
                    throw new Error('The current Admin role does not include the combined live rides feed.');
                }
                if (!res.ok) throw new Error(`Live feed request failed (${res.status})`);

                if (res.ok) {
                    const data = await res.json();
                    liveFeedLoaded = true;
                    applyAdminDataScope('full');
                    setAdminConnectionStatus('live');

                    if (data.stats) {
                        STATE.stats = data.stats;
                        const elOnline = document.getElementById('stat-online-drivers');
                        if (elOnline) elOnline.innerText = data.stats.online_drivers || 0;

                        const elRides = document.getElementById('stat-active-rides');
                        if (elRides) elRides.innerText = data.stats.active_rides || 0;

                        const elRev = document.getElementById('stat-revenue');
                        if (elRev) elRev.innerText = `₹${(data.stats.gross_booking_inr || 0).toLocaleString()}`;

                        const elPending = document.getElementById('stat-pending-kyc');
                        if (elPending) elPending.innerText = data.stats.pending_kyc || 0;

                        const elBadge = document.getElementById('badge-pending-kyc');
                        if (elBadge) elBadge.innerText = data.stats.pending_kyc ?? 0;
                        const activeRideBadge = document.getElementById('badge-active-rides-tab');
                        if (activeRideBadge) activeRideBadge.innerText = data.stats.active_rides ?? 0;

                        const elWaiting = document.getElementById('stat-waiting-riders');
                        if (elWaiting) elWaiting.innerText = data.stats.waiting_riders || 0;
                        const elFilterRiders = document.getElementById('filter-riders-count');
                        if (elFilterRiders) elFilterRiders.innerText = data.stats.waiting_riders ?? 0;

                    }

                    STATE.drivers = Array.isArray(data.drivers) ? data.drivers : [];
                    STATE.riders = Array.isArray(data.riders) ? data.riders : [];
                    const elFilterRidersFallback = document.getElementById('filter-riders-count');
                    if (elFilterRidersFallback && !data.stats) elFilterRidersFallback.innerText = STATE.riders.length;
                    STATE.activeRides = Array.isArray(data.active_rides) ? data.active_rides : [];
                    STATE.customers = Array.isArray(data.customers) ? data.customers : [];
                    STATE.categories = Array.isArray(data.tariffs) ? data.tariffs : [];
                    STATE.vehicleCategories = Array.isArray(data.vehicle_categories) ? data.vehicle_categories : [];
                    fitMapToLiveEntities();
                }
            } catch (e) {
                if (liveFeedForbidden) {
                    console.info('Combined live feed is outside this Admin role; trying the driver-scoped KYC feed.');
                } else {
                    console.error('Admin live feed unavailable:', e);
                }
                STATE.drivers = [];
                STATE.riders = [];
                STATE.activeRides = [];
                STATE.customers = [];
                STATE.categories = [];
                STATE.vehicleCategories = [];
                const unavailableMetricIds = [
                    'stat-online-drivers',
                    'stat-active-rides',
                    'stat-waiting-riders',
                    'stat-revenue',
                    'stat-surge',
                    'stat-pending-kyc',
                    'badge-pending-kyc',
                    'badge-active-rides-tab',
                    'filter-riders-count'
                ];
                unavailableMetricIds.forEach((id) => {
                    const element = document.getElementById(id);
                    if (element) element.innerText = '—';
                });
                setAdminConnectionStatus('unavailable');
            }

            // KYC reviewers must not receive the combined live feed: it includes ride,
            // customer and finance-derived data and is protected by admin.rides.read.
            // Load the driver-only queue through its narrower admin.drivers.read policy.
            if (!liveFeedLoaded && liveFeedForbidden) {
                try {
                    const driverHeaders = {};
                    if (STATE.adminToken) driverHeaders['Authorization'] = 'Bearer ' + STATE.adminToken;
                    const driverResponse = await fetch('/api/v1/admin/drivers', { headers: driverHeaders });
                    const driverPayload = await driverResponse.json().catch(() => []);
                    if (!driverResponse.ok) {
                        throw new Error(driverPayload.detail || ('Driver KYC list request failed (' + driverResponse.status + ').'));
                    }
                    if (!Array.isArray(driverPayload)) {
                        throw new Error('Driver KYC list returned an unexpected response.');
                    }

                    STATE.drivers = mapKycDriverRecords(driverPayload);
                    STATE.driverLoadError = null;
                    kycDriverListLoaded = true;
                    setAdminConnectionStatus('kyc');
                } catch (kycError) {
                    applyAdminDataScope('kyc');
                    STATE.driverLoadError = kycError.message || 'Driver KYC list could not be loaded.';
                    console.warn('KYC-scoped driver list unavailable:', kycError);
                }
            }

            if (STATE.adminDataScope === 'kyc') {
                renderDriverTable();
                return kycDriverListLoaded;
            }

            if (liveFeedLoaded) {
                initWebSocket();
            }

            try {
                const geoHeaders = {};
                if (STATE.adminToken) geoHeaders['Authorization'] = `Bearer ${STATE.adminToken}`;
                const geoRes = await fetch('/api/v1/admin/geofences', { headers: geoHeaders });
                if (geoRes.ok) {
                    STATE.geofences = await geoRes.json();
                    renderGeofencePolygons();
                } else if (geoRes.status === 401) {
                    console.warn('Admin geofence feed rejected the current session (401).');
                } else {
                    console.warn(`Admin geofence feed unavailable (${geoRes.status}).`);
                }
            } catch (e) {
                console.warn('Unable to load geofences for command map:', e);
            }

            renderMapMarkers();
            renderDriverTable();
            renderRidesTable();
            try {
                const kycResponse = await fetch("/api/v1/admin/customer-kyc/documents?limit=200");
                if (kycResponse.ok) STATE.customerKycDocuments = await kycResponse.json();
            } catch (e) {
                console.warn("Unable to load customer KYC review queue.", e);
            }

            renderCustomerTable();
            renderTariffCards();
            return liveFeedLoaded || kycDriverListLoaded;
        }

        // Render Driver Table
        function renderDriverTable() {
            const tbody = document.getElementById('driver-table-body');
            const filterStatus = document.getElementById('driver-status-select')?.value || 'ALL';
            const searchTerm = (document.getElementById('driver-search-input')?.value || '').toLowerCase();

            const driversList = STATE.drivers || [];

            tbody.innerHTML = '';
            if (driversList.length === 0) {
                const emptyMessage = STATE.driverLoadError
                    ? escHtml(STATE.driverLoadError)
                    : 'No driver records available.';
                tbody.innerHTML = '<tr><td colspan="8" class="py-6 text-center text-slate-500">' + emptyMessage + '</td></tr>';
                return;
            }
            driversList.forEach(driver => {
                if (filterStatus !== 'ALL' && driver.status !== filterStatus) return;
                if (searchTerm && !String(driver.name || '').toLowerCase().includes(searchTerm) &&
                    !String(driver.phone || '').includes(searchTerm) &&
                    !String(driver.plate || '').toLowerCase().includes(searchTerm)) return;

                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';

                const kycOnlyView = driver.data_scope === 'KYC_ONLY';
                let kycBadge = kycOnlyView
                    ? '<span class="px-2 py-0.5 rounded-md bg-cyan-dim text-cyan-glow font-mono text-[10px] font-bold">APPROVAL ' + escHtml(driver.approval_status || 'UNKNOWN') + ' · SAFETY REVIEW SEPARATE</span>'
                    : '<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">VERIFIED</span>';
                if (!kycOnlyView && (driver.approval_status === 'PENDING' || driver.status === 'PENDING')) {
                    kycBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold animate-pulse">PENDING REVIEW</span>';
                } else if (!kycOnlyView && (driver.approval_status === 'REJECTED' || driver.status === 'REJECTED')) {
                    kycBadge = '<span class="px-2 py-0.5 rounded-md bg-crimson-dim text-crimson-glow font-mono text-[10px] font-bold">REJECTED</span>';
                }

                let dutyBadge = kycOnlyView
                    ? '<span class="text-slate-400 font-mono">— NOT INCLUDED IN KYC VIEW</span>'
                    : '<span class="text-emerald-glow font-mono">🟢 AVAILABLE</span>';
                if (!kycOnlyView && driver.status === 'IN_TRIP') dutyBadge = '<span class="text-cyan-glow font-mono">🔵 IN-TRIP</span>';
                if (!kycOnlyView && driver.status === 'OFFLINE') dutyBadge = '<span class="text-slate-400 font-mono">⚪ OFFLINE</span>';
                if (!kycOnlyView && driver.status === 'PENDING') dutyBadge = '<span class="text-amber-glow font-mono">🟡 PENDING REVIEW</span>';
                if (!kycOnlyView && driver.status === 'REJECTED') dutyBadge = '<span class="text-crimson-glow font-mono">🔴 REJECTED</span>';
                if (!kycOnlyView && driver.status === 'SUSPENDED') dutyBadge = '<span class="text-crimson-glow font-mono">⛔ SUSPENDED</span>';

                const safeName = escHtml(driver.name || '');
                const safePhone = escHtml(driver.phone || '');
                const safeDl = escHtml(driver.dl || '');
                const safePlate = kycOnlyView ? 'Not included in KYC view' : escHtml(driver.plate || 'Not assigned');
                const safeModel = kycOnlyView ? 'Not included in KYC view' : escHtml(driver.model || 'Not recorded');
                const safeCategory = kycOnlyView ? 'Not included in KYC view' : escHtml(driver.category || 'Not assigned');
                const vehicleRegistrationPending = driver.vehicle_assignment_status === 'PENDING_ACTIVATION';
                const vehicleStateBadge = kycOnlyView
                    ? '<div class="text-[9px] text-slate-500 mt-1">Fleet details are outside this role scope</div>'
                    : (vehicleRegistrationPending
                        ? '<div class="text-[9px] font-bold text-amber-glow mt-1">PENDING ACTIVATION · NOT OPERATIONAL</div>'
                        : (driver.vehicle_assignment_status === 'ACTIVE'
                            ? '<div class="text-[9px] font-bold text-emerald-glow mt-1">ACTIVE ASSIGNMENT</div>'
                            : ''));
                const safeDriverId = escHtml(driver.id || '');
                const locateAction = kycOnlyView ? '' :
                    '<button type="button" data-locate-driver="' + safeDriverId + '" class="px-2.5 py-1 rounded-lg bg-surface hover:bg-card border border-border text-slate-300 hover:text-cyan-glow text-[11px] transition-all">Locate on Map</button>';
                tr.innerHTML = `
                    <td class="py-3.5 px-4 font-semibold text-white flex items-center gap-2.5">
                        <div class="w-7 h-7 rounded-lg bg-surface flex items-center justify-center text-xs">👨‍✈️</div>
                        <div>
                            <div>${safeName}</div>
                            <span class="text-[10px] text-slate-400 font-mono font-normal">ID: #${escHtml(String(driver.id || '').slice(0, 8))}</span>
                        </div>
                    </td>
                    <td class="py-3.5 px-4 font-mono text-slate-300">
                        <div>${safePhone}</div>
                        <span class="text-[10px] text-slate-500">${safeDl}</span>
                    </td>
                    <td class="py-3.5 px-4">
                        <span class="font-mono font-bold text-white">${safePlate}</span>
                        <div class="text-[10px] text-slate-400">${safeModel}</div>
                        ${vehicleStateBadge}
                    </td>
                    <td class="py-3.5 px-4 text-cyan-glow">${safeCategory}</td>
                    <td class="py-3.5 px-4">${dutyBadge}</td>
                    <td class="py-3.5 px-4">${kycBadge}</td>
                    <td class="py-3.5 px-4 text-right">
                        <div class="flex flex-wrap justify-end gap-2">
                            <button type="button" data-review-kyc="${safeDriverId}" class="px-3 py-1 rounded-lg bg-cyan-glow text-black font-extrabold text-[11px] hover:opacity-90 transition-all shadow-sm">
                                View KYC &amp; Documents
                            </button>
                            ${locateAction}
                        </div>
                    </td>
                `;
                tr.querySelector('[data-review-kyc]')?.addEventListener('click', () => openKycModal(driver.id, driver.name, driver.phone, driver.category));
                tr.querySelector('[data-locate-driver]')?.addEventListener('click', () => {
                    switchTab('map');
                    openDriverInspector(STATE.drivers.find(d => d.id === driver.id) || STATE.drivers[0]);
                });
                tbody.appendChild(tr);
            });
        }

        function filterDriverTable() {
            renderDriverTable();
        }

        // Render Rides Table
        function renderRidesTable() {
            const tbody = document.getElementById('rides-table-body');
            const filter = document.getElementById('ride-status-filter')?.value || 'ALL';
            tbody.innerHTML = '';

            const rides = STATE.activeRides || [];
            if (rides.length === 0) {
                tbody.innerHTML = '<tr><td colspan="8" class="py-6 text-center text-slate-500">No active ride records available.</td></tr>';
                return;
            }
            rides.forEach(ride => {
                if (filter !== 'ALL' && ride.status !== filter) return;

                let statusBadge = '<span class="px-2 py-0.5 rounded-md bg-cyan-dim text-cyan-glow font-mono text-[10px] font-bold">IN_PROGRESS</span>';
                if (ride.status === 'ASSIGNED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">ASSIGNED</span>';
                if (ride.status === 'ARRIVED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">ARRIVED</span>';
                if (ride.status === 'PAUSED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">PAUSED</span>';
                if (ride.status === 'COMPLETED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">COMPLETED</span>';
                if (ride.status === 'REQUESTED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold animate-pulse">REQUESTED</span>';
                const rawDispatchState = ride.current_offer
                    ? 'OFFERED · ' + Number(ride.current_offer.expires_in_seconds || 0) + 's remaining'
                    : (ride.dispatch_status || '—');
                const dispatchState = escHtml(rawDispatchState);

                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                const shortRideId = escHtml(String(ride.id || '').slice(0, 8));
                tr.innerHTML = `
                    <td class="py-3.5 px-4 font-mono font-bold text-white">#${shortRideId}</td>
                    <td class="py-3.5 px-4 text-slate-200 font-semibold">${escHtml(ride.rider || '')}</td>
                    <td class="py-3.5 px-4">
                        <span class="text-slate-200">${escHtml(ride.driver || '')}</span>
                        <div class="text-[10px] font-mono text-slate-500">${escHtml(ride.plate || '')}</div>
                    </td>
                    <td class="py-3.5 px-4 text-xs">
                        <div class="text-emerald-glow font-medium">📍 ${escHtml(ride.pickup || '')}</div>
                        <div class="text-cyan-glow font-medium">🏁 ${escHtml(ride.drop || '')}</div>
                    </td>
                    <td class="py-3.5 px-4 font-mono font-bold text-emerald-glow">${escHtml(ride.fare || '')}</td>
                    <td class="py-3.5 px-4 text-slate-400 font-mono">${escHtml(ride.payment || '')}</td>
                    <td class="py-3.5 px-4">${statusBadge}<div class="mt-1 text-[10px] font-mono text-slate-500">Dispatch: ${dispatchState}</div></td>
                    <td class="py-3.5 px-4 text-right">
                        <button type="button" data-inspect-route class="px-2.5 py-1 rounded-lg bg-surface hover:bg-card border border-border text-slate-300 hover:text-cyan-glow text-[11px]">
                            Inspect Route
                        </button>
                        <button type="button" data-ride-history class="ml-1 px-2.5 py-1 rounded-lg bg-cyan-dim hover:bg-cyan-glow/20 border border-cyan-glow/20 text-cyan-glow text-[11px]">
                            Offer History
                        </button>
                    </td>
                `;
                tr.querySelector('[data-inspect-route]')?.addEventListener('click', () => {
                    switchTab('map');
                    showToast(`Showing route for #${String(ride.id || '').slice(0, 8)}`);
                });
                tr.querySelector('[data-ride-history]')?.addEventListener('click', () => {
                    openRideInspector(STATE.activeRides.find(item => item.id === ride.id));
                });
                tbody.appendChild(tr);
            });
        }

        // Render Customers Table
        function renderCustomerTable() {
            const tbody = document.getElementById('customer-table-body');
            const search = (document.getElementById('customer-search-input')?.value || '').toLowerCase();
            const customers = STATE.customers || [];
            const documents = STATE.customerKycDocuments || [];

            tbody.innerHTML = '';
            if (customers.length === 0) {
                tbody.innerHTML = '<tr><td colspan="9" class="py-6 text-center text-slate-500">No customer records available.</td></tr>';
                return;
            }
            customers.forEach(user => {
                if (search && !String(user.name || '').toLowerCase().includes(search) && !String(user.phone || '').includes(search)) return;

                const customerDocs = documents.filter(doc => doc.customer_id === user.id);
                const pendingDoc = customerDocs.find(doc => doc.status === 'PENDING_REVIEW');
                const hasRejectedDoc = customerDocs.some(doc => doc.status === 'REJECTED');
                const hasApprovedDoc = customerDocs.some(doc => doc.status === 'APPROVED');
                const kycStatus = pendingDoc ? 'PENDING_REVIEW'
                    : (hasRejectedDoc ? 'REJECTED' : (hasApprovedDoc ? 'APPROVED' : 'NOT_SUBMITTED'));
                const kycClass = kycStatus === 'APPROVED'
                    ? 'bg-emerald-dim text-emerald-glow'
                    : (kycStatus === 'REJECTED' ? 'bg-crimson-dim text-crimson-glow' : 'bg-amber-dim text-amber-glow');

                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                tr.innerHTML = `
                    <td class="py-3.5 px-4 font-semibold text-white">
                        <div>${escHtml(user.name || '')}</div>
                        <span class="text-[10px] text-slate-500 font-mono">#${escHtml(String(user.id || '').slice(0, 8))}</span>
                    </td>
                    <td class="py-3.5 px-4 font-mono text-slate-300">${escHtml(user.phone || '')}</td>
                    <td class="py-3.5 px-4 font-mono text-white">${escHtml(user.rides ?? 0)}</td>
                    <td class="py-3.5 px-4 font-mono font-bold text-emerald-glow">${escHtml(user.spend || '')}</td>
                    <td class="py-3.5 px-4 text-amber-glow font-mono">${user.rating == null ? 'Not rated' : `${escHtml(user.rating)} ★`}</td>
                    <td class="py-3.5 px-4">
                        <button type="button" data-customer-wallet class="px-2.5 py-1 rounded-lg bg-emerald-dim border border-emerald-glow/30 text-emerald-glow text-[11px] font-bold hover:bg-emerald-glow/10">View Wallet & Ledger</button>
                    </td>
                    <td class="py-3.5 px-4">
                        <span class="px-2 py-0.5 rounded-md ${user.active ? 'bg-emerald-dim text-emerald-glow' : 'bg-crimson-dim text-crimson-glow'} font-mono text-[10px] font-bold">
                            ${user.active ? 'ACTIVE' : 'SUSPENDED'}
                        </span>
                    </td>
                    <td class="py-3.5 px-4">
                        <span class="px-2 py-0.5 rounded-md ${kycClass} font-mono text-[10px] font-bold">${escHtml(kycStatus)}</span>
                    </td>
                    <td class="py-3.5 px-4 text-right">
                        <button type="button" data-customer-status class="px-2.5 py-1 rounded-lg bg-surface hover:bg-card border border-border text-slate-300 hover:text-white text-[11px] transition-all">
                            ${user.active ? 'Suspend' : 'Activate'}
                        </button>
                    </td>
                `;
                tr.querySelector('[data-customer-status]')?.addEventListener('click', () => toggleCustomerStatus(user.id, !user.active));
                tr.querySelector('[data-customer-wallet]')?.addEventListener('click', () => openCustomerWalletLedger(user.id, user.name, user.phone));
                if (pendingDoc) {
                    const actionCell = tr.querySelector('td:last-child');
                    const reviewButton = document.createElement('button');
                    reviewButton.type = 'button';
                    reviewButton.className = 'ml-2 px-2.5 py-1 rounded-lg bg-cyan-dim border border-cyan-glow/30 text-cyan-glow text-[11px] font-bold';
                    reviewButton.textContent = 'Review KYC';
                    reviewButton.addEventListener('click', () => openCustomerKycModal(pendingDoc.id));
                    actionCell.appendChild(reviewButton);
                }
                tbody.appendChild(tr);
            });
        }

        let ACTIVE_CUSTOMER_WALLET_ID = null;
        let ACTIVE_CUSTOMER_WALLET_OFFSET = 0;
        const CUSTOMER_WALLET_PAGE_SIZE = 25;

        function closeCustomerWalletLedger() {
            document.getElementById('modal-customer-wallet-ledger')?.classList.add('hidden');
            ACTIVE_CUSTOMER_WALLET_ID = null;
            ACTIVE_CUSTOMER_WALLET_OFFSET = 0;
        }

        function customerWalletAuthHeaders() {
            const headers = {};
            if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
            return headers;
        }

        async function openCustomerWalletLedger(customerId, customerName, customerPhone) {
            ACTIVE_CUSTOMER_WALLET_ID = customerId;
            ACTIVE_CUSTOMER_WALLET_OFFSET = 0;
            document.getElementById('customer-wallet-identity').textContent =
                (customerName || 'Customer') + ' · ' + (customerPhone || '') + ' · #' + String(customerId).slice(0, 8);
            document.getElementById('customer-wallet-summary').textContent = 'Loading persisted wallet record...';
            document.getElementById('customer-wallet-error').classList.add('hidden');
            document.getElementById('modal-customer-wallet-ledger').classList.remove('hidden');
            await refreshCustomerWalletLedger();
        }

        async function refreshCustomerWalletLedger() {
            if (!ACTIVE_CUSTOMER_WALLET_ID) return;
            const customerId = encodeURIComponent(ACTIVE_CUSTOMER_WALLET_ID);
            const summaryEl = document.getElementById('customer-wallet-summary');
            const errorEl = document.getElementById('customer-wallet-error');
            errorEl.classList.add('hidden');
            summaryEl.textContent = 'Loading persisted wallet record...';
            try {
                const response = await fetch('/api/v1/admin/customers/' + customerId + '/wallet', {
                    headers: customerWalletAuthHeaders()
                });
                if (!response.ok) {
                    const error = await response.json().catch(() => ({}));
                    throw new Error(error.detail || ('Wallet lookup failed (' + response.status + ')'));
                }
                const data = await response.json();
                const wallet = data.wallet;
                summaryEl.innerHTML = '';
                const cards = [
                    ['Wallet Balance', wallet ? '₹' + (wallet.balance_cents / 100).toFixed(2) : 'No wallet record', wallet ? 'SERVER LEDGER' : 'NOT CREATED'],
                    ['Outstanding Wallet Debt', wallet ? '₹' + (wallet.debt_cents / 100).toFixed(2) : 'Unavailable', wallet ? wallet.currency : 'No wallet'],
                    ['Ledger Transactions', String(data.transaction_count ?? 0), wallet?.updated_at ? 'Updated ' + new Date(wallet.updated_at).toLocaleString() : 'No wallet update']
                ];
                cards.forEach(([label, value, detail]) => {
                    const card = document.createElement('div');
                    card.className = 'glass-card p-4 rounded-xl border border-border';
                    const heading = document.createElement('p');
                    heading.className = 'text-[11px] text-slate-400';
                    heading.textContent = label;
                    const amount = document.createElement('p');
                    amount.className = 'text-xl font-bold font-mono text-white mt-1';
                    amount.textContent = value;
                    const note = document.createElement('p');
                    note.className = 'text-[10px] text-slate-500 mt-1';
                    note.textContent = detail;
                    card.append(heading, amount, note);
                    summaryEl.appendChild(card);
                });
                await loadCustomerWalletTransactions(0);
            } catch (error) {
                summaryEl.textContent = 'Wallet summary unavailable.';
                errorEl.textContent = error.message || 'Unable to load customer wallet.';
                errorEl.classList.remove('hidden');
                document.getElementById('customer-wallet-transactions-body').innerHTML =
                    '<tr><td colspan="6" class="py-6 text-center text-slate-500">Ledger unavailable.</td></tr>';
                document.getElementById('customer-wallet-ledger-count').textContent = 'Unable to load ledger';
            }
        }

        async function loadCustomerWalletTransactions(offset) {
            if (!ACTIVE_CUSTOMER_WALLET_ID) return;
            ACTIVE_CUSTOMER_WALLET_OFFSET = Math.max(0, offset);
            const body = document.getElementById('customer-wallet-transactions-body');
            const customerId = encodeURIComponent(ACTIVE_CUSTOMER_WALLET_ID);
            body.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500">Loading ledger entries...</td></tr>';
            const params = new URLSearchParams({ limit: String(CUSTOMER_WALLET_PAGE_SIZE), offset: String(ACTIVE_CUSTOMER_WALLET_OFFSET) });
            try {
                const response = await fetch('/api/v1/admin/customers/' + customerId + '/wallet/transactions?' + params, {
                    headers: customerWalletAuthHeaders()
                });
                if (!response.ok) {
                    const error = await response.json().catch(() => ({}));
                    throw new Error(error.detail || ('Ledger request failed (' + response.status + ')'));
                }
                const data = await response.json();
                body.innerHTML = '';
                if (!data.wallet_exists) {
                    body.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500">No wallet or transaction records exist for this customer.</td></tr>';
                } else if (!data.transactions?.length) {
                    body.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500">No wallet transactions recorded.</td></tr>';
                } else {
                    data.transactions.forEach(tx => {
                        const tr = document.createElement('tr');
                        tr.className = 'hover:bg-surface/50';
                        const values = [
                            tx.created_at ? new Date(tx.created_at).toLocaleString() : 'Timestamp unavailable',
                            tx.transaction_type + ' · ' + tx.source,
                            (tx.currency || 'INR') + ' ' + Number(tx.amount_rupees).toFixed(2),
                            (tx.currency || 'INR') + ' ' + Number(tx.balance_after_rupees).toFixed(2),
                            tx.reference_id || '—',
                            tx.description || '—'
                        ];
                        values.forEach((value, index) => {
                            const td = document.createElement('td');
                            td.className = 'py-3 px-3 ' + ((index === 2 || index === 3) ? 'text-right font-mono' : '');
                            td.textContent = value;
                            tr.appendChild(td);
                        });
                        body.appendChild(tr);
                    });
                }
                const total = Number(data.total || 0);
                const currentPage = Math.floor(ACTIVE_CUSTOMER_WALLET_OFFSET / CUSTOMER_WALLET_PAGE_SIZE) + 1;
                document.getElementById('customer-wallet-ledger-count').textContent = total + ' persisted transaction(s)';
                document.getElementById('customer-wallet-page-label').textContent = 'Page ' + currentPage;
                document.getElementById('customer-wallet-prev').disabled = ACTIVE_CUSTOMER_WALLET_OFFSET <= 0;
                document.getElementById('customer-wallet-next').disabled = ACTIVE_CUSTOMER_WALLET_OFFSET + CUSTOMER_WALLET_PAGE_SIZE >= total;
            } catch (error) {
                body.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500">Ledger unavailable.</td></tr>';
                document.getElementById('customer-wallet-error').textContent = error.message || 'Unable to load wallet transactions.';
                document.getElementById('customer-wallet-error').classList.remove('hidden');
            }
        }

        function changeCustomerWalletPage(direction) {
            const nextOffset = ACTIVE_CUSTOMER_WALLET_OFFSET + (direction * CUSTOMER_WALLET_PAGE_SIZE);
            if (nextOffset >= 0) loadCustomerWalletTransactions(nextOffset);
        }

        function filterCustomerTable() {
            renderCustomerTable();
        }

        async function toggleCustomerStatus(userId, newActive) {
            showToast(`Updating User #${userId.slice(0, 8)} status in Supabase...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/users/${userId}/status`, {
                    method: 'PUT',
                    headers: headers,
                    body: JSON.stringify({ is_active: newActive, reason: 'Admin operational governance action via Controls Center' })
                });
                if (res.ok) {
                    showToast(`User status updated to: ${newActive ? 'ACTIVE' : 'SUSPENDED'}`);
                    await loadInitialData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Status update failed', 'error');
                }
            } catch (err) {
                showToast('Network error while updating user status', 'error');
            }
        }

        function _safeHttpUrl(raw) {
            const val = String(raw || '').trim();
            if (/^https?:\/\//i.test(val)) return val;
            return '';
        }

        let TARIFF_CITY_FILTER = '';
        let FARE_WORKFLOW_RULES = [];

        function populateFareDraftCategorySelector() {
            const catSelect = document.getElementById('fare-draft-category');
            if (!catSelect) return;
            const currentVal = catSelect.value;
            const activeCats = (Array.isArray(STATE.vehicleCategories) ? STATE.vehicleCategories : [])
                .filter((vc) => vc.is_active !== false);
            catSelect.innerHTML = '<option value="">Select active vehicle category</option>' + activeCats.map((vc) => (
                `<option value="${escHtml(vc.id)}">${escHtml(vc.name)} (${escHtml(vc.code)})</option>`
            )).join('');
            if (currentVal && activeCats.some((vc) => vc.id === currentVal)) {
                catSelect.value = currentVal;
            }
        }

        async function populateFareDraftAreaSelector(force = false) {
            const select = document.getElementById('fare-draft-area');
            if (!select || (!force && select.dataset.loaded === 'true')) return;
            try {
                const headers = {};
                if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/admin/geofences', {
                    credentials: 'same-origin',
                    headers,
                    cache: 'no-store'
                });
                const payload = await response.json().catch(() => []);
                if (!response.ok) throw new Error(payload.detail || 'Could not load service areas.');
                STATE.geofences = Array.isArray(payload) ? payload : [];
                const areas = STATE.geofences.filter((zone) =>
                    zone.zone_type === 'SERVICE_AREA' && Boolean(zone.city_code)
                );
                const previous = select.value;
                select.innerHTML = '<option value="">Select a configured service area</option>' +
                    areas.map((zone) => {
                        const status = zone.workflow_status || (zone.is_active ? 'ACTIVE' : 'DRAFT');
                        const activeText = zone.is_active ? ' • ACTIVE' : ' • ' + status;
                        return '<option value="' + escHtml(zone.id) + '">' +
                            escHtml(zone.name) + ' (' + escHtml(zone.city_code) + ')' +
                            escHtml(activeText) + '</option>';
                    }).join('');
                if (!areas.length) {
                    select.innerHTML = '<option value="">No service-area boundary configured</option>';
                } else if (previous && areas.some((zone) => zone.id === previous)) {
                    select.value = previous;
                }
                select.disabled = areas.length === 0;
                select.dataset.loaded = 'true';
            } catch (error) {
                select.innerHTML = '<option value="">Service areas could not be loaded</option>';
                select.disabled = true;
                select.dataset.loaded = 'false';
                console.error('Fare service-area selector load failed:', error);
            }
        }

        function onFareDraftScopeChange() {
            const scope = document.getElementById('fare-draft-scope')?.value || 'DISTRICT';
            document.getElementById('fare-draft-city-wrap')?.classList.toggle('hidden', scope !== 'CITY');
            document.getElementById('fare-draft-district-wrap')?.classList.toggle('hidden', scope !== 'DISTRICT');
            document.getElementById('fare-draft-area-wrap')?.classList.toggle('hidden', scope !== 'AREA');
            if (scope === 'AREA') populateFareDraftAreaSelector();
        }

        function onTariffCityFilterChange(cityCode) {
            TARIFF_CITY_FILTER = String(cityCode || '').trim().toUpperCase();
            const draftCity = document.getElementById('fare-draft-city');
            if (draftCity && TARIFF_CITY_FILTER) {
                const match = OPERATING_CITIES_LIST.find((c) => c.city_code === TARIFF_CITY_FILTER && c.catalog_active);
                if (match) draftCity.value = TARIFF_CITY_FILTER;
            }
            updateTariffCityScopeStatus();
            renderTariffCards();
            loadFareWorkflowRules();
        }

        function updateTariffCityScopeStatus() {
            const el = document.getElementById('tariff-city-scope-status');
            if (!el) return;
            if (!TARIFF_CITY_FILTER) {
                el.textContent = 'Showing tariffs across all cities. Select an operating city to manage city drafts & activation.';
                return;
            }
            const city = OPERATING_CITIES_LIST.find((c) => c.city_code === TARIFF_CITY_FILTER);
            if (!city) {
                el.textContent = `City scope: ${TARIFF_CITY_FILTER}`;
                return;
            }
            const readyText = city.booking_ready ? 'BOOKING READY' : 'NOT READY';
            const reasonText = (city.not_ready_reasons || []).join('; ');
            el.textContent = `${city.city_name} (${city.city_code}) • ${city.active_fare_rule_count} active rule(s) • ${readyText}${reasonText ? ' — ' + reasonText : ''}`;
        }

        function openFareDraftCreator(categoryId, cityCode) {
            populateFareDraftCategorySelector();
            populateOperatingCitySelectors();
            const catEl = document.getElementById('fare-draft-category');
            const cityEl = document.getElementById('fare-draft-city');
            const cleanCity = String(cityCode || TARIFF_CITY_FILTER || '').trim().toUpperCase();
            const scopeEl = document.getElementById('fare-draft-scope');
            if (scopeEl) scopeEl.value = cleanCity ? 'CITY' : 'DISTRICT';
            onFareDraftScopeChange();
            if (cityEl && cleanCity) cityEl.value = cleanCity;
            if (catEl && categoryId) catEl.value = categoryId;
            document.getElementById('fare-draft-base')?.focus();
            document.getElementById('fare-draft-base')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
            showToast('Enter explicit fare rates below and create a draft. Drafts require approval and activation before going live.');
        }

        async function loadFareWorkflowRules() {
            const tbody = document.getElementById('fare-rules-workflow-body');
            if (!tbody) return;
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const qs = new URLSearchParams({ include_drafts: 'true' });
                if (TARIFF_CITY_FILTER) qs.set('city_code', TARIFF_CITY_FILTER);
                const res = await fetch(`/api/v1/admin/fares?${qs.toString()}`, {
                    credentials: 'same-origin',
                    headers
                });
                const payload = await res.json().catch(() => ([]));
                if (!res.ok) {
                    tbody.innerHTML = `<tr><td colspan="6" class="p-4 text-center text-rose-400">${escHtml(payload.detail || 'Failed to load fare workflow rules')}</td></tr>`;
                    return;
                }
                FARE_WORKFLOW_RULES = Array.isArray(payload) ? payload : [];
                renderFareWorkflowTable();
            } catch (e) {
                tbody.innerHTML = '<tr><td colspan="6" class="p-4 text-center text-rose-400">Network error while loading fare rules.</td></tr>';
            }
        }

        function renderFareWorkflowTable() {
            const tbody = document.getElementById('fare-rules-workflow-body');
            if (!tbody) return;
            tbody.innerHTML = '';
            if (!FARE_WORKFLOW_RULES.length) {
                const scopeNote = TARIFF_CITY_FILTER ? ` for ${escHtml(TARIFF_CITY_FILTER)}` : '';
                tbody.innerHTML = `<tr><td colspan="6" class="p-4 text-center text-slate-500 font-mono">No fare rules or drafts found${scopeNote}. No default fares are created automatically.</td></tr>`;
                return;
            }
            FARE_WORKFLOW_RULES.forEach((rule) => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/40';
                const visibleStatus = rule.effective_status || rule.workflow_status || 'INACTIVE';
                const statusBadge = visibleStatus === 'ACTIVE'
                    ? '<span class="px-2 py-0.5 rounded bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">ACTIVE</span>'
                    : visibleStatus === 'SCHEDULED'
                        ? '<span class="px-2 py-0.5 rounded bg-cyan-dim text-cyan-glow font-mono text-[10px] font-bold">SCHEDULED</span>'
                        : visibleStatus === 'APPROVED'
                            ? '<span class="px-2 py-0.5 rounded bg-cyan-dim text-cyan-glow font-mono text-[10px] font-bold">APPROVED</span>'
                            : visibleStatus === 'DRAFT'
                                ? '<span class="px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 font-mono text-[10px] font-bold">DRAFT</span>'
                                : visibleStatus === 'EXPIRED'
                                    ? '<span class="px-2 py-0.5 rounded bg-slate-800 text-slate-400 font-mono text-[10px] font-bold">EXPIRED</span>'
                                    : `<span class="px-2 py-0.5 rounded bg-slate-800 text-slate-400 font-mono text-[10px] font-bold">${escHtml(visibleStatus)}</span>`;

                const ratesText = `Base ₹${(Number(rule.base_fare_cents || 0) / 100).toFixed(0)} · ₹${(Number(rule.per_km_cents || 0) / 100).toFixed(1)}/km · ₹${(Number(rule.per_minute_cents || 0) / 100).toFixed(1)}/min · Min ₹${(Number(rule.minimum_fare_cents || 0) / 100).toFixed(0)} · ${(Number(rule.surge_multiplier || 1.0)).toFixed(1)}x`;
                const inactiveCatBadge = rule.category_is_active === false ? ' <span class="text-[10px] text-rose-400">(Inactive Category)</span>' : '';
                const effectiveText = rule.effective_from
                    ? (visibleStatus === 'SCHEDULED' ? 'Starts ' : 'Effective ') + escHtml(String(rule.effective_from).slice(0, 16).replace('T', ' '))
                    : 'Awaiting approval';
                const governanceText = rule.approval_reason
                    ? escHtml(rule.approval_reason) + '<div class="mt-1 text-[10px] text-slate-500">' + effectiveText + '</div>'
                    : effectiveText;

                let actionHtml = '<span class="text-[10px] text-slate-500 font-mono">—</span>';
                if (rule.workflow_status === 'DRAFT') {
                    actionHtml = `<button type="button" data-approve-fare-id="${escHtml(rule.id)}" class="px-2.5 py-1 rounded-lg bg-cyan-glow text-black font-bold text-[11px] hover:opacity-90">Approve Draft</button>`;
                } else if (rule.workflow_status === 'APPROVED') {
                    actionHtml = `<div class="flex flex-col items-end gap-1.5">
                        <input type="datetime-local" data-effective-from-id="${escHtml(rule.id)}" aria-label="Optional future activation time"
                            class="max-w-[190px] bg-card border border-border rounded-lg px-2 py-1 text-[10px] text-white">
                        <button type="button" data-activate-fare-id="${escHtml(rule.id)}" class="px-2.5 py-1 rounded-lg bg-emerald-glow text-black font-bold text-[11px] hover:opacity-90">Activate / Schedule</button>
                    </div>`;
                } else if (rule.workflow_status === 'ACTIVE' && rule.is_active && visibleStatus === 'SCHEDULED') {
                    actionHtml = '<span class="text-[10px] text-cyan-300 font-mono font-bold">QUEUED</span>';
                } else if (rule.workflow_status === 'ACTIVE' && rule.is_active) {
                    actionHtml = '<span class="text-[10px] text-emerald-400 font-mono font-bold">LIVE</span>';
                }

                tr.innerHTML = `
                    <td class="p-3">
                        <div class="font-semibold text-white">${escHtml(rule.category_name || '')} <span class="text-[10px] font-mono text-slate-400">v${Number(rule.version || 1)}</span>${inactiveCatBadge}</div>
                        <div class="text-[10px] font-mono text-cyan-glow/80">${escHtml(rule.category_code || '')}</div>
                    </td>
                    <td class="p-3 font-mono text-slate-200">${escHtml(rule.service_area_name ? 'AREA: ' + rule.service_area_name : (rule.city_code || (rule.district_code ? 'DISTRICT: ' + rule.district_code : 'UNIVERSAL')))}</td>
                    <td class="p-3 font-mono text-[11px] text-slate-300">${escHtml(ratesText)}</td>
                    <td class="p-3">${statusBadge}</td>
                    <td class="p-3 text-[11px] text-slate-400">${governanceText}</td>
                    <td class="p-3 text-right whitespace-nowrap">${actionHtml}</td>
                `;
                tr.querySelector('[data-approve-fare-id]')?.addEventListener('click', () => approveFareDraft(rule.id));
                tr.querySelector('[data-activate-fare-id]')?.addEventListener('click', () => {
                    const raw = tr.querySelector('[data-effective-from-id]')?.value || '';
                    const effectiveFrom = raw ? new Date(raw) : null;
                    if (raw && (!effectiveFrom || Number.isNaN(effectiveFrom.getTime()))) {
                        showToast('Enter a valid effective date and time.', 'error');
                        return;
                    }
                    activateFareDraft(rule.id, effectiveFrom ? effectiveFrom.toISOString() : null);
                });
                tbody.appendChild(tr);
            });
        }

        async function submitCreateFareDraft() {
            const scope = (document.getElementById('fare-draft-scope')?.value || 'DISTRICT').trim().toUpperCase();
            const cityCode = (document.getElementById('fare-draft-city')?.value || '').trim().toUpperCase();
            const districtCode = (document.getElementById('fare-draft-district')?.value || '').trim().toUpperCase();
            const categoryId = (document.getElementById('fare-draft-category')?.value || '').trim();
            const baseRaw = (document.getElementById('fare-draft-base')?.value || '').trim();
            const perKmRaw = (document.getElementById('fare-draft-per-km')?.value || '').trim();
            const perMinRaw = (document.getElementById('fare-draft-per-min')?.value || '').trim();
            const minFareRaw = (document.getElementById('fare-draft-min-fare')?.value || '').trim();
            const surgeRaw = (document.getElementById('fare-draft-surge')?.value || '').trim();
            const capRaw = (document.getElementById('fare-draft-cap')?.value || '').trim();
            const detailInputs = {
                cancellation: 'fare-draft-cancellation', tax: 'fare-draft-tax',
                amenities: 'fare-draft-amenities', graceWait: 'fare-draft-grace-wait',
                waitRate: 'fare-draft-wait-rate', sharedDiscount: 'fare-draft-shared-discount',
                interArea: 'fare-draft-inter-area', interCity: 'fare-draft-inter-city',
                interState: 'fare-draft-inter-state', outsideArea: 'fare-draft-outside-area',
            };
            const detailValues = Object.fromEntries(Object.entries(detailInputs).map(([key, id]) => {
                const raw = (document.getElementById(id)?.value || '').trim();
                return [key, raw === '' ? NaN : Number(raw)];
            }));

            const serviceAreaId = (document.getElementById('fare-draft-area')?.value || '').trim();
            let city = null;
            let targetDistrict = districtCode;
            if (scope === 'AREA') {
                if (!serviceAreaId) {
                    showToast('Select an existing operational service-area boundary before creating an area fare draft.', 'error');
                    return;
                }
                const selectedArea = (STATE.geofences || []).find((zone) =>
                    zone.id === serviceAreaId && zone.zone_type === 'SERVICE_AREA'
                );
                if (!selectedArea) {
                    showToast('Selected service area is no longer available. Refresh the service-area list.', 'error');
                    return;
                }
                targetDistrict = null;
            } else if (scope === 'CITY') {
                if (!cityCode) {
                    showToast('Select an active operating city for a city override.', 'error');
                    return;
                }
                city = OPERATING_CITIES_LIST.find((c) => c.city_code === cityCode && c.catalog_active);
                if (!city) {
                    showToast('Selected operating city must be registered and active.', 'error');
                    return;
                }
                targetDistrict = String(city.district_code || '').trim().toUpperCase();
            } else if (scope === 'DISTRICT') {
                if (!districtCode) {
                    showToast('Select a registered district for a district default tariff.', 'error');
                    return;
                }
                const districtExists = OPERATING_CITIES_LIST.some((c) =>
                    c.catalog_active && String(c.district_code || '').toUpperCase() === districtCode
                );
                if (!districtExists) {
                    showToast('Selected district must have an active operating-city mapping.', 'error');
                    return;
                }
            } else {
                showToast('Select a valid fare scope.', 'error');
                return;
            }
            if (!categoryId) {
                showToast('Select an active vehicle category before creating a fare draft.', 'error');
                return;
            }
            const baseVal = parseFloat(baseRaw);
            const perKmVal = parseFloat(perKmRaw);
            const perMinVal = parseFloat(perMinRaw);
            const minFareVal = parseFloat(minFareRaw);
            const surgeVal = parseFloat(surgeRaw);
            if (!baseRaw || !perKmRaw || !perMinRaw || !minFareRaw || !surgeRaw ||
                Object.values(detailValues).some((value) => !Number.isFinite(value) || value < 0) ||
                detailValues.tax > 50 || detailValues.sharedDiscount > 100 ||
                !Number.isFinite(baseVal) || baseVal < 0 ||
                !Number.isFinite(perKmVal) || perKmVal < 0 ||
                !Number.isFinite(perMinVal) || perMinVal < 0 ||
                !Number.isFinite(minFareVal) || minFareVal < 0 ||
                !Number.isFinite(surgeVal) || surgeVal < 1.0) {
                showToast('Enter all required fare, waiting, cancellation, tax, discount, and inter-area surcharge values explicitly.', 'error');
                return;
            }
            let fareCapCents = null;
            if (capRaw) {
                const capVal = parseFloat(capRaw);
                if (!Number.isFinite(capVal) || capVal < 0) {
                    showToast('Fare cap must be non-negative.', 'error');
                    return;
                }
                fareCapCents = Math.round(capVal * 100);
            }

            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/fares', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers,
                    body: JSON.stringify({
                        category_id: categoryId,
                        service_area_id: scope === 'AREA' ? serviceAreaId : null,
                        city_code: scope === 'CITY' ? cityCode : null,
                        district_code: scope === 'AREA' ? null : targetDistrict,
                        base_fare_cents: Math.round(baseVal * 100),
                        per_km_cents: Math.round(perKmVal * 100),
                        per_minute_cents: Math.round(perMinVal * 100),
                        minimum_fare_cents: Math.round(minFareVal * 100),
                        surge_multiplier: surgeVal,
                        fare_cap_cents: fareCapCents,
                        cancellation_fee_cents: Math.round(detailValues.cancellation * 100),
                        tax_percentage: detailValues.tax,
                        amenities_fee_cents: Math.round(detailValues.amenities * 100),
                        grace_waiting_minutes: Math.round(detailValues.graceWait),
                        per_minute_waiting_cents: Math.round(detailValues.waitRate * 100),
                        shared_discount_percentage: detailValues.sharedDiscount,
                        inter_area_surcharge_cents: Math.round(detailValues.interArea * 100),
                        inter_city_surcharge_cents: Math.round(detailValues.interCity * 100),
                        inter_state_surcharge_cents: Math.round(detailValues.interState * 100),
                        outside_area_surcharge_cents: Math.round(detailValues.outsideArea * 100),
                    })
                });
                const body = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(body.detail || 'Failed to create fare draft', 'error');
                    return;
                }
                ['fare-draft-base', 'fare-draft-per-km', 'fare-draft-per-min', 'fare-draft-min-fare', 'fare-draft-surge', 'fare-draft-cap',
                 'fare-draft-cancellation', 'fare-draft-tax', 'fare-draft-amenities', 'fare-draft-grace-wait',
                 'fare-draft-wait-rate', 'fare-draft-shared-discount', 'fare-draft-inter-area', 'fare-draft-inter-city',
                 'fare-draft-inter-state', 'fare-draft-outside-area'].forEach((id) => {
                    const el = document.getElementById(id);
                    if (el) el.value = '';
                });
                const scopeLabel = scope === 'AREA'
                    ? ((STATE.geofences || []).find((zone) => zone.id === serviceAreaId)?.name || 'selected service area')
                    : (scope === 'CITY' ? cityCode : 'district ' + districtCode);
                showToast('Fare draft v' + body.version + ' created for ' + scopeLabel + ' (DRAFT). Approve and activate explicitly when ready.');
                await loadFareWorkflowRules();
            } catch (e) {
                showToast('Network error while creating fare draft', 'error');
            }
        }

        async function approveFareDraft(ruleId) {
            const reason = prompt('Enter governance approval reason (minimum 10 characters):');
            if (!reason || reason.trim().length < 10) {
                showToast('Approval reason of at least 10 characters is required.', 'error');
                return;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/fares/${encodeURIComponent(ruleId)}/approve`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers,
                    body: JSON.stringify({ reason: reason.trim() })
                });
                const body = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(body.detail || 'Failed to approve fare draft', 'error');
                    return;
                }
                showToast('Fare draft approved. Click Activate Rule to make it active.');
                await loadFareWorkflowRules();
            } catch (e) {
                showToast('Network error while approving fare draft', 'error');
            }
        }

        async function activateFareDraft(ruleId, effectiveFrom = null) {
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/fares/${encodeURIComponent(ruleId)}/activate`, {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers,
                    body: JSON.stringify(effectiveFrom ? { effective_from: effectiveFrom } : {})
                });
                const body = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(body.detail || 'Failed to activate fare rule', 'error');
                    return;
                }
                const supersededCount = Array.isArray(body.superseded_schedule_ids)
                    ? body.superseded_schedule_ids.length : 0;
                const scheduleNotice = supersededCount
                    ? ' Replaced ' + supersededCount + ' previously scheduled version(s).'
                    : '';
                showToast((body.scheduled
                    ? 'Fare rule scheduled from ' + String(body.effective_from || effectiveFrom).slice(0, 16).replace('T', ' ') + '.'
                    : `Fare rule activated for ${body.city_code || (body.service_area_id ? 'service area' : 'tariff scope')}!`) + scheduleNotice);
                await loadInitialData();
                await loadFareWorkflowRules();
                await loadOperatingCities();
                updateTariffCityScopeStatus();
            } catch (e) {
                showToast('Network error while activating fare rule', 'error');
            }
        }

        // Render Tariff & Vehicle Category Cards from Live Supabase Data (no hardcoded demo cards)
        function renderTariffCards() {
            populateFareDraftCategorySelector();
            const grid = document.getElementById('tariff-cards-grid');
            if (!grid) return;

            const tariffs = Array.isArray(STATE.categories) ? STATE.categories : [];
            const vehicleCats = Array.isArray(STATE.vehicleCategories) ? STATE.vehicleCategories : [];
            const cityFilter = String(TARIFF_CITY_FILTER || '').trim().toUpperCase();
            const filteredTariffs = cityFilter
                ? tariffs.filter((t) => String(t.cityCode || '').trim().toUpperCase() === cityFilter)
                : tariffs;

            // Build unified list: every VehicleCategory + any tariff-only entries
            const merged = [];
            const seenCatIds = new Set();

            vehicleCats.forEach((vc) => {
                if (cityFilter && vc.is_active === false) return;
                seenCatIds.add(vc.id);
                const matchingTariffs = filteredTariffs.filter((t) => t.id === vc.id || t.code === vc.code);
                if (matchingTariffs.length > 0) {
                    matchingTariffs.forEach((t) => {
                        merged.push({
                            ...t,
                            id: vc.id,
                            code: vc.code,
                            name: vc.name,
                            desc: vc.description || t.desc || '',
                            capacity: vc.capacity,
                            sort_order: vc.sort_order,
                            is_active: vc.is_active,
                            is_electric: vc.is_electric,
                            iconUrl: vc.icon_url || t.iconUrl || '',
                            icon: vc.icon || t.icon || '🛺',
                            hasFareRule: true
                        });
                    });
                } else {
                    merged.push({
                        id: vc.id,
                        ruleId: null,
                        cityCode: cityFilter || '',
                        code: vc.code,
                        name: vc.name,
                        desc: vc.description || '',
                        capacity: vc.capacity,
                        sort_order: vc.sort_order,
                        is_active: vc.is_active,
                        is_electric: vc.is_electric,
                        iconUrl: vc.icon_url || '',
                        icon: vc.icon || '🛺',
                        base: 'Not set',
                        perKm: 'Not set',
                        perMin: 'Not set',
                        minFare: 'Not set',
                        hasFareRule: false
                    });
                }
            });

            filteredTariffs.forEach((t) => {
                if (!seenCatIds.has(t.id)) {
                    merged.push({ ...t, hasFareRule: true });
                }
            });

            STATE._renderedTariffCards = merged;
            grid.innerHTML = '';

            if (merged.length === 0) {
                grid.innerHTML = `
                    <div class="col-span-full glass-card p-8 rounded-2xl border border-dashed border-cyan-glow/30 text-center space-y-3">
                        <div class="text-4xl">🛺</div>
                        <h3 class="text-sm font-bold text-white">No Active Vehicle Categories Found</h3>
                        <p class="text-xs text-slate-400 max-w-md mx-auto">
                            Add an active Vehicle Category first, then create explicit city-wise Fare Drafts.
                        </p>
                        <button onclick="openCategoryModal()" class="px-5 py-2.5 rounded-xl bg-cyan-glow text-black font-bold text-xs hover:opacity-90 shadow-lg shadow-cyan-glow/20">
                            + Create First Vehicle Category
                        </button>
                    </div>
                `;
                return;
            }

            merged.forEach((cat, idx) => {
                const safeImg = _safeHttpUrl(cat.iconUrl);
                const isActive = cat.is_active !== false && cat.active !== false;
                const statusBadge = !isActive
                    ? `<span class="px-2 py-0.5 rounded-md bg-rose-500/15 text-rose-300 border border-rose-500/30 text-[10px] font-mono font-bold">INACTIVE</span>`
                    : (cat.hasFareRule
                        ? `<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow text-[10px] font-mono font-bold">${escHtml(cat.cityCode || 'ACTIVE TARIFF')}</span>`
                        : `<span class="px-2 py-0.5 rounded-md bg-amber-500/15 text-amber-300 border border-amber-500/30 text-[10px] font-mono font-bold">${cityFilter ? 'NO RULE IN ' + escHtml(cityFilter) : 'NO FARE RULE'}</span>`);

                const mediaHtml = safeImg
                    ? `<img src="${escHtml(safeImg)}" alt="${escHtml(cat.name || '')}" class="w-12 h-12 rounded-xl object-cover border border-border bg-surface">`
                    : `<span class="w-12 h-12 rounded-xl bg-surface border border-border flex items-center justify-center text-2xl">${escHtml(cat.icon || '🛺')}</span>`;

                const primaryActionBtn = !isActive
                    ? '<span class="block text-center py-1.5 rounded-lg bg-surface/60 border border-border text-[11px] text-slate-500 font-mono">Category Inactive</span>'
                    : (cat.hasFareRule
                        ? `<div class="grid grid-cols-2 gap-2">
                               <button type="button" onclick="openFareDraftCreator('${escHtml(cat.id || '')}', '${escHtml(cat.cityCode || cityFilter)}')" class="py-1.5 rounded-lg bg-cyan-dim hover:bg-cyan-glow/20 border border-cyan-glow/30 text-[11px] text-cyan-glow font-semibold">New Draft</button>
                               <button type="button" onclick="openTariffEditModal(${idx})" class="py-1.5 rounded-lg bg-surface hover:bg-card border border-border text-[11px] text-slate-200 hover:text-cyan-glow font-semibold">Adjust Live ⚙️</button>
                           </div>`
                        : `<button type="button" onclick="openFareDraftCreator('${escHtml(cat.id || '')}', '${escHtml(cityFilter || cat.cityCode || '')}')" class="w-full py-1.5 rounded-lg bg-cyan-glow text-black font-bold text-xs hover:opacity-90">Create Fare Draft</button>`);

                const card = document.createElement('div');
                card.className = 'glass-card p-4 rounded-2xl border border-border flex flex-col justify-between space-y-3';
                card.innerHTML = `
                    <div>
                        <div class="flex items-start justify-between gap-2 mb-2.5">
                            ${mediaHtml}
                            <div class="flex flex-col items-end gap-1">
                                ${statusBadge}
                                <span class="text-[10px] font-mono text-slate-400">${escHtml(String(cat.capacity || 4))} ${Number(cat.capacity || 4) === 1 ? 'Seat' : 'Seats'}${cat.is_electric ? ' • EV' : ''}</span>
                            </div>
                        </div>
                        <h4 class="text-sm font-bold text-white">${escHtml(cat.name || '')}</h4>
                        <p class="text-[11px] font-mono text-cyan-glow/80">${escHtml(cat.code || '')}</p>
                        <p class="text-xs text-slate-400 mt-1">${escHtml(cat.desc || 'Clean electric mobility')}</p>
                    </div>

                    <div class="pt-2 border-t border-border space-y-1.5 text-xs font-mono">
                        <div class="flex justify-between text-slate-300">
                            <span>Base Fare:</span>
                            <strong class="text-white">${escHtml(cat.base ?? 'Not set')}</strong>
                        </div>
                        <div class="flex justify-between text-slate-300">
                            <span>Distance Rate:</span>
                            <strong class="text-cyan-glow">${escHtml(cat.perKm ?? 'Not set')}</strong>
                        </div>
                        <div class="flex justify-between text-slate-300">
                            <span>Time Rate:</span>
                            <strong class="text-slate-200">${escHtml(cat.perMin ?? 'Not set')}</strong>
                        </div>
                        <div class="flex justify-between text-slate-300">
                            <span>Min Ride Bill:</span>
                            <strong class="text-emerald-glow">${escHtml(cat.minFare ?? 'Not set')}</strong>
                        </div>
                    </div>

                    <div class="space-y-2 pt-1">
                        ${primaryActionBtn}
                        <div class="grid grid-cols-2 gap-2">
                            <button onclick="openCategoryModal('${escHtml(cat.id || '')}')" class="py-1.5 rounded-lg bg-surface hover:bg-card border border-border text-[11px] text-slate-300 hover:text-white font-medium">
                                Edit Category
                            </button>
                            <button onclick="deleteVehicleCategory('${escHtml(cat.id || '')}', '${escHtml(cat.name || cat.code || '')}')" class="py-1.5 rounded-lg bg-rose-500/10 hover:bg-rose-500/20 border border-rose-500/30 text-[11px] text-rose-300 font-medium">
                                Delete
                            </button>
                        </div>
                    </div>
                `;
                grid.appendChild(card);
            });
        }

        let ACTIVE_EDIT_TARIFF = null;
        let ACTIVE_EDIT_CATEGORY_ID = null;

        function updateCategoryImagePreview(url) {
            const img = document.getElementById('cat-preview-img');
            const emoji = document.getElementById('cat-preview-emoji');
            const safe = _safeHttpUrl(url);
            if (safe) {
                img.src = safe;
                img.classList.remove('hidden');
                emoji.classList.add('hidden');
            } else {
                img.src = '';
                img.classList.add('hidden');
                emoji.classList.remove('hidden');
            }
        }

        function openCategoryModal(categoryId = null) {
            const vc = categoryId
                ? (STATE.vehicleCategories || []).find((c) => c.id === categoryId)
                : null;
            ACTIVE_EDIT_CATEGORY_ID = vc ? vc.id : null;

            const titleEl = document.getElementById('cat-modal-title');
            const codeEl = document.getElementById('cat-input-code');
            const nameEl = document.getElementById('cat-input-name');
            const descEl = document.getElementById('cat-input-desc');
            const capEl = document.getElementById('cat-input-capacity');
            const sortEl = document.getElementById('cat-input-sort');
            const imgEl = document.getElementById('cat-input-icon-url');
            const evEl = document.getElementById('cat-input-electric');
            const activeWrap = document.getElementById('cat-active-wrap');
            const activeEl = document.getElementById('cat-input-active');

            if (vc) {
                titleEl.innerText = `Edit Category: ${vc.name}`;
                codeEl.value = vc.code || '';
                codeEl.disabled = true;
                nameEl.value = vc.name || '';
                descEl.value = vc.description || '';
                capEl.value = vc.capacity || 4;
                sortEl.value = vc.sort_order || 1;
                imgEl.value = vc.icon_url || '';
                evEl.checked = vc.is_electric !== false;
                activeEl.checked = vc.is_active !== false;
                activeWrap.classList.remove('hidden');
            } else {
                titleEl.innerText = 'Add Vehicle Category';
                codeEl.value = '';
                codeEl.disabled = false;
                nameEl.value = '';
                descEl.value = '';
                capEl.value = 4;
                sortEl.value = (STATE.vehicleCategories?.length || 0) + 1;
                imgEl.value = '';
                evEl.checked = true;
                activeEl.checked = true;
                activeWrap.classList.add('hidden');
            }
            updateCategoryImagePreview(imgEl.value);
            document.getElementById('modal-category-edit').classList.remove('hidden');
            if (window.lucide) lucide.createIcons();
        }

        function closeCategoryModal() {
            document.getElementById('modal-category-edit').classList.add('hidden');
            ACTIVE_EDIT_CATEGORY_ID = null;
        }

        async function submitCategoryForm() {
            const code = (document.getElementById('cat-input-code').value || '').trim().toUpperCase();
            const name = (document.getElementById('cat-input-name').value || '').trim();
            const description = (document.getElementById('cat-input-desc').value || '').trim();
            const capacity = parseInt(document.getElementById('cat-input-capacity').value, 10) || 4;
            const sortOrder = parseInt(document.getElementById('cat-input-sort').value, 10) || 1;
            const iconUrl = (document.getElementById('cat-input-icon-url').value || '').trim() || null;
            const isElectric = Boolean(document.getElementById('cat-input-electric').checked);
            const isActive = Boolean(document.getElementById('cat-input-active').checked);

            if (!ACTIVE_EDIT_CATEGORY_ID && (code.length < 2 || code.length > 32)) {
                showToast('Category code must be 2–32 characters (e.g. E_RICKSHAW_STANDARD).', 'error');
                return;
            }
            if (name.length < 2) {
                showToast('Category display name is required.', 'error');
                return;
            }
            if (iconUrl && !/^https?:\/\//i.test(iconUrl)) {
                showToast('Image URL must start with http:// or https://', 'error');
                return;
            }

            const headers = { 'Content-Type': 'application/json' };
            if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;

            try {
                const isEdit = Boolean(ACTIVE_EDIT_CATEGORY_ID);
                const url = isEdit
                    ? `/api/v1/vehicles/categories/${encodeURIComponent(ACTIVE_EDIT_CATEGORY_ID)}`
                    : '/api/v1/vehicles/categories';
                const payload = isEdit
                    ? { name, description, capacity, sort_order: sortOrder, is_electric: isElectric, is_active: isActive, icon_url: iconUrl }
                    : { code, name, description, capacity, sort_order: sortOrder, is_electric: isElectric, icon_url: iconUrl };

                const res = await fetch(url, {
                    method: isEdit ? 'PUT' : 'POST',
                    credentials: 'same-origin',
                    headers,
                    body: JSON.stringify(payload)
                });
                if (res.ok) {
                    showToast(`✅ Vehicle category "${name}" saved to Supabase!`);
                    closeCategoryModal();
                    await loadInitialData();
                    renderTariffCards();
                } else {
                    const err = await res.json().catch(() => ({}));
                    showToast(err.detail || 'Failed to save vehicle category', 'error');
                }
            } catch (e) {
                showToast('Network error while saving vehicle category', 'error');
            }
        }

        async function deleteVehicleCategory(categoryId, label) {
            if (!categoryId) return;
            if (!confirm(`Delete vehicle category "${label}"? This will fail if active rides/vehicles reference it.`)) return;
            const headers = {};
            if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
            try {
                const res = await fetch(`/api/v1/vehicles/categories/${encodeURIComponent(categoryId)}`, {
                    method: 'DELETE',
                    credentials: 'same-origin',
                    headers
                });
                if (res.ok) {
                    showToast(`Deleted vehicle category "${label}".`);
                    await loadInitialData();
                    renderTariffCards();
                } else {
                    const err = await res.json().catch(() => ({}));
                    showToast(err.detail || 'Unable to delete vehicle category (may be in use)', 'error');
                }
            } catch (e) {
                showToast('Network error while deleting category', 'error');
            }
        }

        function openTariffEditModal(idx) {
            const list = STATE._renderedTariffCards || STATE.categories || [];
            const cat = list[idx];
            if (!cat) return;
            ACTIVE_EDIT_TARIFF = cat;

            ensureOperatingCitiesLoaded().then(() => {
                populateOperatingCitySelectors();
                const citySelect = document.getElementById('tariff-input-city');
                if (citySelect) citySelect.value = cat.cityCode || TARIFF_CITY_FILTER || '';
            });

            document.getElementById('tariff-edit-icon').innerText = cat.icon || '🛺';
            document.getElementById('tariff-edit-name').innerText = `Configure ${cat.name}`;
            document.getElementById('tariff-edit-code').innerText = cat.code || cat.id;

            const parseNum = (str) => {
                if (typeof str === 'number') return str;
                if (!str) return '';
                const m = String(str).match(/[\d.]+/);
                return m ? parseFloat(m[0]) : '';
            };

            document.getElementById('tariff-input-base').value = cat.hasFareRule ? (cat.baseFareRupees ?? parseNum(cat.base)) : '';
            document.getElementById('tariff-input-per-km').value = cat.hasFareRule ? (cat.perKmRupees ?? parseNum(cat.perKm)) : '';
            document.getElementById('tariff-input-per-min').value = cat.hasFareRule ? (cat.perMinuteRupees ?? parseNum(cat.perMin)) : '';
            document.getElementById('tariff-input-min-fare').value = cat.hasFareRule ? (cat.minimumFareRupees ?? parseNum(cat.minFare)) : '';
            document.getElementById('tariff-input-surge').value = cat.hasFareRule ? (cat.surgeMultiplier ?? 1.0) : '';
            document.getElementById('tariff-input-cancellation').value = cat.hasFareRule ? (cat.cancellationFeeRupees ?? '') : '';
            document.getElementById('tariff-input-city').value = cat.cityCode || TARIFF_CITY_FILTER || '';
            document.getElementById('tariff-input-reason').value = '';

            document.getElementById('modal-tariff-edit').classList.remove('hidden');
            if (window.lucide) lucide.createIcons();
        }

        function closeTariffEditModal() {
            document.getElementById('modal-tariff-edit').classList.add('hidden');
            ACTIVE_EDIT_TARIFF = null;
        }

        async function submitTariffRatesConfirm() {
            if (!ACTIVE_EDIT_TARIFF) return;
            const cat = ACTIVE_EDIT_TARIFF;
            const targetId = cat.id || cat.code;

            const baseRaw = document.getElementById('tariff-input-base').value;
            const perKmRaw = document.getElementById('tariff-input-per-km').value;
            const perMinRaw = document.getElementById('tariff-input-per-min').value;
            const minFareRaw = document.getElementById('tariff-input-min-fare').value;
            const surgeRaw = document.getElementById('tariff-input-surge').value;
            const cancelRaw = document.getElementById('tariff-input-cancellation').value;
            const baseFare = parseFloat(baseRaw);
            const perKm = parseFloat(perKmRaw);
            const perMin = parseFloat(perMinRaw);
            const minFare = parseFloat(minFareRaw);
            const surge = parseFloat(surgeRaw);
            const cancellation = cancelRaw === '' ? 0 : parseFloat(cancelRaw);
            if ([baseFare, perKm, perMin, minFare].some((v) => !Number.isFinite(v) || v < 0) || !Number.isFinite(surge) || surge < 1.0) {
                showToast('Enter explicit valid base, per-km, per-minute, minimum fare (>= 0) and surge (>= 1.0) rates.', 'error');
                return;
            }
            const cityCode = (document.getElementById('tariff-input-city')?.value || '').trim().toUpperCase();
            if (cityCode.length < 2 || cityCode.length > 32) {
                showToast('Select a valid registered operating city code before updating the tariff.', 'error');
                return;
            }
            const reason = document.getElementById('tariff-input-reason').value.trim() || 'Admin runtime tariff adjustment via Controls Center';

            showToast(`Applying runtime tariff update for ${cat.name} (${cityCode})...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;

                const res = await fetch(`/api/v1/admin/fares/category/${encodeURIComponent(targetId)}`, {
                    method: 'PUT',
                    credentials: 'same-origin',
                    headers: headers,
                    body: JSON.stringify({
                        city_code: cityCode,
                        base_fare_rupees: baseFare,
                        per_km_rupees: perKm,
                        per_minute_rupees: perMin,
                        minimum_fare_rupees: minFare,
                        surge_multiplier: surge,
                        cancellation_fee_rupees: cancellation,
                        reason: reason
                    })
                });

                if (res.ok) {
                    const data = await res.json();
                    showToast(`✅ ${cat.name} (${data.city_code || cityCode}) rates updated live! Base: ₹${data.base_fare_rupees}, Per Km: ₹${data.per_km_rupees}.`);
                    closeTariffEditModal();
                    await loadInitialData();
                    renderTariffCards();
                    await loadFareWorkflowRules();
                    await loadOperatingCities();
                } else {
                    const err = await res.json().catch(() => ({}));
                    showToast(err.detail || 'Failed to update tariff rates', 'error');
                }
            } catch (e) {
                showToast('Network error while committing tariff rates', 'error');
            }
        }

        // Surge Slider Action
        function updateSurgeSlider(val) {
            document.getElementById('surge-slider-value').innerText = `${parseFloat(val).toFixed(1)}x`;
        }

        async function saveCorridorSurge() {
            const val = parseFloat(document.getElementById('surge-range-slider').value) || 1.0;
            showToast(`Committing Corridor Surge of ${val}x live to backend...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;

                const res = await fetch('/api/v1/admin/fares/surge', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: headers,
                    body: JSON.stringify({
                        surge_multiplier: val,
                        reason: 'Corridor surge adjusted via Admin slider'
                    })
                });
                if (res.ok) {
                    showToast(`✅ Corridor Surge of ${val}x committed to Supabase active rules!`);
                    const statSurge = document.getElementById('stat-surge');
                    if (statSurge) statSurge.innerText = `${val}x`;
                    await loadInitialData();
                    renderTariffCards();
                } else {
                    const err = await res.json().catch(() => ({}));
                    showToast(err.detail || 'Surge update failed', 'error');
                }
            } catch (e) {
                showToast('Network error updating corridor surge', 'error');
            }
        }

        // Customer KYC review uses a fresh 60-second signed URL issued only after Admin authorization.
        async function openCustomerKycModal(documentId) {
            const doc = (STATE.customerKycDocuments || []).find(item => item.id === documentId);
            if (!doc) return showToast('Customer KYC document is no longer in the review queue.', 'error');
            STATE.activeCustomerKycDocumentId = documentId;
            document.getElementById('customer-kyc-name').textContent = doc.customer_name || 'Customer';
            document.getElementById('customer-kyc-phone').textContent = doc.customer_phone || '';
            document.getElementById('customer-kyc-type').textContent = doc.document_type || '';
            document.getElementById('customer-kyc-status').textContent = doc.status || '';
            document.getElementById('customer-kyc-review-reason').value = '';
            const link = document.getElementById('customer-kyc-open-document');
            link.removeAttribute('href');
            link.setAttribute('aria-disabled', 'true');
            document.getElementById('modal-customer-kyc-review').classList.remove('hidden');
            try {
                const response = await fetch(`/api/v1/admin/customer-kyc/documents/${encodeURIComponent(documentId)}/download`);
                if (!response.ok) {
                    const error = await response.json().catch(() => ({}));
                    throw new Error(error.detail || 'Unable to authorize document access.');
                }
                const result = await response.json();
                link.href = result.url;
                link.removeAttribute('aria-disabled');
            } catch (error) {
                showToast(error.message || 'Unable to open customer KYC document.', 'error');
            }
        }

        function closeCustomerKycModal() {
            document.getElementById('modal-customer-kyc-review').classList.add('hidden');
            STATE.activeCustomerKycDocumentId = null;
        }

        async function submitCustomerKycReview(approved) {
            const documentId = STATE.activeCustomerKycDocumentId;
            if (!documentId) return;
            const reason = document.getElementById('customer-kyc-review-reason').value.trim();
            if (!approved && reason.length < 5) {
                showToast('Enter a rejection reason of at least 5 characters.', 'error');
                return;
            }
            try {
                const response = await fetch(`/api/v1/admin/customer-kyc/documents/${encodeURIComponent(documentId)}/review`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ approved, reason: reason || null })
                });
                if (!response.ok) {
                    const error = await response.json().catch(() => ({}));
                    throw new Error(error.detail || 'Customer KYC review failed.');
                }
                showToast(approved ? 'Customer document approved.' : 'Customer document rejected.');
                closeCustomerKycModal();
                await loadInitialData();
            } catch (error) {
                showToast(error.message || 'Customer KYC review failed.', 'error');
            }
        }

        // KYC Modal Logic: every badge and action is driven by persisted API records.
        function openKycModal(id, name, phone, vehicle) {
            STATE.activeKycDriverId = id;
            document.getElementById('modal-kyc-name').innerText = name;
            document.getElementById('modal-kyc-phone').innerText = phone;
            document.getElementById('modal-kyc-vehicle').innerText = vehicle || 'Not assigned';
            document.getElementById('modal-rejection-reason').value = '';
            document.getElementById('modal-kyc-admin-approval-actions')?.classList.toggle('hidden', STATE.adminDataScope === 'kyc');
            document.getElementById('modal-kyc-review').classList.remove('hidden');
            lucide.createIcons();
            loadDriverKycDetails(id);
        }

        function closeKycModal() {
            document.getElementById('modal-kyc-review').classList.add('hidden');
        }

        function renderKycRecordRow(container, title, status, detail) {
            const row = document.createElement('div');
            row.className = 'flex items-center justify-between gap-3 p-2.5 rounded-xl bg-surface border border-border';
            const left = document.createElement('div');
            left.className = 'min-w-0';
            const label = document.createElement('div');
            label.className = 'text-xs text-white font-semibold';
            label.textContent = title;
            const meta = document.createElement('div');
            meta.className = 'text-[10px] text-slate-500 truncate';
            meta.textContent = detail || '';
            left.append(label, meta);
            const badge = document.createElement('span');
            badge.className = 'text-[10px] font-bold font-mono whitespace-nowrap ' +
                (status === 'VERIFIED' || status === 'APPROVED' || status === 'ACTIVE' ? 'text-emerald-glow' :
                    status === 'REJECTED' ? 'text-crimson-glow' : 'text-amber-glow');
            badge.textContent = status || 'MISSING';
            row.append(left, badge);
            container.appendChild(row);
            return row;
        }

        async function loadDriverKycDetails(driverId) {
            const docsContainer = document.getElementById('modal-kyc-documents');
            const inspectionsContainer = document.getElementById('modal-kyc-inspections');
            const fleetVehiclesContainer = document.getElementById('modal-kyc-fleet-vehicles');
            docsContainer.replaceChildren();
            inspectionsContainer.replaceChildren();
            if (fleetVehiclesContainer) fleetVehiclesContainer.replaceChildren();
            docsContainer.textContent = 'Loading persisted driver documents...';
            inspectionsContainer.textContent = 'Loading persisted vehicle inspections...';
            if (fleetVehiclesContainer) fleetVehiclesContainer.textContent = 'Loading fleet vehicle records...';
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                const [docsResponse, inspectionsResponse, fleetVehiclesResponse, safetyResponse] = await Promise.all([
                    fetch('/api/v1/admin/drivers/' + encodeURIComponent(driverId) + '/documents', { headers }),
                    fetch('/api/v1/drivers/vehicle-inspections/admin/driver/' + encodeURIComponent(driverId), { headers }),
                    STATE.adminDataScope === 'kyc'
                        ? Promise.resolve(null)
                        : fetch('/api/v1/admin/fleet/vehicles?page_size=100', { headers }),
                    fetch('/api/v1/admin/drivers/' + encodeURIComponent(driverId) + '/safety-verifications', { headers })
                ]);
                const docsPayload = docsResponse.ok ? await docsResponse.json() : [];
                const inspectionsPayload = inspectionsResponse.ok ? await inspectionsResponse.json() : { inspections: [] };
                const safetyPayload = safetyResponse.ok ? await safetyResponse.json() : { checks: [] };
                if (!docsResponse.ok) throw new Error(docsPayload.detail || 'Driver documents could not be loaded.');
                if (!inspectionsResponse.ok) throw new Error(inspectionsPayload.detail || 'Vehicle inspections could not be loaded.');
                if (!safetyResponse.ok) throw new Error(safetyPayload.detail || 'Safety verification records could not be loaded.');

                docsContainer.replaceChildren();
                const required = [
                    { label: 'Driving Licence', types: ['DRIVING_LICENSE'] },
                    { label: 'Identity Proof', types: ['IDENTITY_PROOF', 'AADHAAR_CARD', 'AADHAAR', 'PASSPORT', 'VOTER_ID'] },
                    { label: 'Police Clearance Source Document', types: ['POLICE_VERIFICATION'] },
                    { label: 'Vehicle Registration', types: ['VEHICLE_REGISTRATION', 'RC', 'RC_BOOK'] },
                    { label: 'Vehicle Insurance', types: ['INSURANCE', 'VEHICLE_INSURANCE', 'COMMERCIAL_INSURANCE'] }
                ];
                const docs = Array.isArray(docsPayload) ? docsPayload : [];
                required.forEach(item => {
                    const matching = docs.filter(doc => item.types.includes(String(doc.document_type || '').toUpperCase()));
                    const verified = matching.some(doc => ['VERIFIED', 'APPROVED'].includes(String(doc.verification_status || '').toUpperCase()));
                    renderKycRecordRow(docsContainer, item.label, verified ? 'VERIFIED' : (matching[0]?.verification_status || 'MISSING'),
                        matching[0]?.file_name || 'No matching upload');
                });
                if (docs.length === 0) {
                    const empty = document.createElement('div');
                    empty.className = 'text-xs text-slate-400 p-3 rounded-xl bg-surface border border-border';
                    empty.textContent = 'No driver documents have been uploaded.';
                    docsContainer.appendChild(empty);
                } else {
                    docs.forEach(doc => {
                        const status = String(doc.verification_status || 'PENDING').toUpperCase();
                        const row = renderKycRecordRow(docsContainer, doc.document_type || 'Document', status,
                            (doc.file_name || 'File') + ' · ' + (doc.uploaded_at || 'Upload time unavailable'));
                        const actions = document.createElement('div');
                        actions.className = 'flex gap-2 mt-2';
                        const view = document.createElement('button');
                        view.className = 'px-2 py-1 rounded bg-surface border border-border text-white text-[10px] font-bold';
                        view.textContent = 'View File';
                        view.addEventListener('click', () => openDriverDocumentContent(doc.id));
                        actions.appendChild(view);
                        if (status === 'PENDING') {
                            const verify = document.createElement('button');
                            verify.className = 'px-2 py-1 rounded bg-emerald-glow text-black text-[10px] font-bold';
                            verify.textContent = 'Verify';
                            verify.addEventListener('click', () => submitDriverDocumentReview(driverId, doc.id, 'VERIFIED'));
                            const reject = document.createElement('button');
                            reject.className = 'px-2 py-1 rounded bg-crimson-dim text-crimson-glow text-[10px] font-bold';
                            reject.textContent = 'Reject';
                            reject.addEventListener('click', () => submitDriverDocumentReview(driverId, doc.id, 'REJECTED'));
                            actions.append(verify, reject);
                        }
                        row.querySelector('div').appendChild(actions);
                    });
                }

                renderDriverSafetyVerificationPanel(driverId, safetyPayload, docs);

                inspectionsContainer.replaceChildren();
                const inspections = inspectionsPayload.inspections || [];
                if (inspections.length === 0) {
                    const empty = document.createElement('div');
                    empty.className = 'text-xs text-slate-400 p-3 rounded-xl bg-surface border border-border';
                    empty.textContent = 'No vehicle inspection has been submitted for this driver.';
                    inspectionsContainer.appendChild(empty);
                }
                inspections.forEach(inspection => {
                    const detail = (inspection.vehicle_make || '') + ' ' + (inspection.vehicle_model || '') +
                        ' · ' + (inspection.license_plate || 'Plate unavailable');
                    const row = renderKycRecordRow(inspectionsContainer, detail,
                        String(inspection.inspection_status || 'UNKNOWN').toUpperCase(),
                        'Verification: ' + (inspection.verification_status || 'PENDING') +
                        ' · Photos: ' + (inspection.photos_complete ? 'complete' : 'incomplete') +
                        ' · Checklist: ' + (inspection.has_checklist ? 'submitted' : 'missing'));
                    if (STATE.adminDataScope !== 'kyc' && ['SUBMITTED', 'PENDING_VERIFICATION'].includes(String(inspection.inspection_status || '').toUpperCase())) {
                        const actions = document.createElement('div');
                        actions.className = 'flex gap-2 mt-2';
                        const approve = document.createElement('button');
                        approve.className = 'px-2 py-1 rounded bg-emerald-glow text-black text-[10px] font-bold';
                        approve.textContent = 'Approve Inspection';
                        approve.disabled = !inspection.photos_complete || !inspection.has_checklist;
                        approve.addEventListener('click', () => submitInspectionReview(inspection.inspection_id, 'APPROVE'));
                        const reject = document.createElement('button');
                        reject.className = 'px-2 py-1 rounded bg-crimson-dim text-crimson-glow text-[10px] font-bold';
                        reject.textContent = 'Reject Inspection';
                        reject.addEventListener('click', () => submitInspectionReview(inspection.inspection_id, 'REJECT'));
                        actions.append(approve, reject);
                        row.querySelector('div').appendChild(actions);
                    }
                });

                if (fleetVehiclesContainer) {
                    fleetVehiclesContainer.replaceChildren();
                    if (STATE.adminDataScope === 'kyc') {
                        fleetVehiclesContainer.textContent = 'Fleet activation and assignment are outside KYC Reviewer permissions.';
                    } else {
                        const fleetPayload = await fleetVehiclesResponse.json().catch(() => ({}));
                        if (!fleetVehiclesResponse.ok) {
                            const errMsg = fleetPayload.detail || 'Fleet vehicles could not be loaded.';
                            const errBox = document.createElement('div');
                            errBox.className = 'text-xs text-crimson-glow p-3 rounded-xl bg-crimson-dim border border-crimson-glow/30';
                            errBox.textContent = errMsg;
                            fleetVehiclesContainer.appendChild(errBox);
                            showToast(errMsg, 'error');
                        } else {
                            const allVehicles = Array.isArray(fleetPayload.items)
                                ? fleetPayload.items
                                : (Array.isArray(fleetPayload) ? fleetPayload : []);
                            const matchingVehicles = allVehicles
                                .filter(v => {
                                    const assignedDriverId = v.assigned_driver_id || (v.active_driver && v.active_driver.driver_id) || null;
                                    return assignedDriverId === driverId || (!assignedDriverId && !v.is_active);
                                })
                                .sort((a, b) => {
                                    const aAssigned = (a.assigned_driver_id || (a.active_driver && a.active_driver.driver_id)) === driverId ? 0 : 1;
                                    const bAssigned = (b.assigned_driver_id || (b.active_driver && b.active_driver.driver_id)) === driverId ? 0 : 1;
                                    return aAssigned - bAssigned;
                                });

                            if (matchingVehicles.length === 0) {
                                const empty = document.createElement('div');
                                empty.className = 'text-xs text-slate-400 p-3 rounded-xl bg-surface border border-border';
                                empty.textContent = 'No assigned or pending fleet vehicles found for this pilot.';
                                fleetVehiclesContainer.appendChild(empty);
                            } else {
                                matchingVehicles.forEach(vehicle => {
                                    const assignedDriverId = vehicle.assigned_driver_id || (vehicle.active_driver && vehicle.active_driver.driver_id) || null;
                                    const isAssignedToThisDriver = assignedDriverId === driverId;
                                    const isActive = Boolean(vehicle.is_active);
                                    const title = ([vehicle.make, vehicle.model].filter(Boolean).join(' ') || 'Vehicle') +
                                        ' · ' + (vehicle.license_plate || 'Plate unavailable');
                                    const detail = 'Year: ' + (vehicle.year || 'N/A') +
                                        ' · RC: ' + (vehicle.rc_number || 'N/A') +
                                        ' · ' + (isAssignedToThisDriver ? 'Assigned to this pilot' : 'Unassigned / Pending Verification') +
                                        (vehicle.doc_status ? ' · Docs: ' + vehicle.doc_status : '');
                                    const row = renderKycRecordRow(
                                        fleetVehiclesContainer,
                                        title,
                                        isActive ? 'ACTIVE' : 'PENDING_VERIFICATION',
                                        detail
                                    );
                                    const actions = document.createElement('div');
                                    actions.className = 'flex gap-2 mt-2';
                                    if (!isActive || !isAssignedToThisDriver) {
                                        const activateBtn = document.createElement('button');
                                        activateBtn.type = 'button';
                                        activateBtn.className = 'px-2 py-1 rounded bg-emerald-glow text-black text-[10px] font-bold hover:opacity-90 disabled:opacity-50';
                                        activateBtn.textContent = 'Activate & Assign';
                                        activateBtn.addEventListener('click', () => activateAndAssignFleetVehicle(vehicle.id, driverId, activateBtn));
                                        actions.appendChild(activateBtn);
                                    }
                                    if (isActive) {
                                        const deactivateBtn = document.createElement('button');
                                        deactivateBtn.type = 'button';
                                        deactivateBtn.className = 'px-2 py-1 rounded bg-crimson-dim text-crimson-glow text-[10px] font-bold hover:opacity-90 disabled:opacity-50';
                                        deactivateBtn.textContent = 'Deactivate';
                                        deactivateBtn.addEventListener('click', () => deactivateFleetVehicle(vehicle.id, driverId, deactivateBtn));
                                        actions.appendChild(deactivateBtn);
                                    }
                                    if (actions.childElementCount > 0) {
                                        row.querySelector('div').appendChild(actions);
                                    }
                                });
                            }
                    }
                    }
                }
            } catch (error) {
                docsContainer.textContent = error.message || 'Driver KYC records could not be loaded.';
                inspectionsContainer.textContent = 'Inspection records unavailable.';
                if (fleetVehiclesContainer) fleetVehiclesContainer.textContent = 'Fleet vehicle records unavailable.';
            }
        }

        async function renderDriverSafetyVerificationPanel(driverId, payload, docs) {
            const container = document.getElementById('modal-kyc-safety-verifications');
            container.replaceChildren();
            const checks = Array.isArray(payload.checks) ? payload.checks : [];
            const identity = checks.find(item => item.verification_type === 'IDENTITY' && item.is_current);
            const background = checks.find(item => item.verification_type === 'BACKGROUND' && item.is_current);
            [
                ['Identity', identity],
                ['Police clearance', background]
            ].forEach(([label, item]) => {
                const row = renderKycRecordRow(container, label,
                    item ? (item.status || item.record_status) : 'NOT_SUBMITTED',
                    item ? ((item.verification_method || 'Manual evidence') + ' · ' + (item.review_notes || 'Review status persisted')) : 'No current evidence record');
                if (item && item.record_status === 'PENDING_REVIEW' && item.status === 'PENDING_REVIEW') {
                    const actions = document.createElement('div');
                    actions.className = 'flex gap-2 mt-2';
                    const approve = document.createElement('button');
                    approve.type = 'button';
                    approve.className = 'px-2 py-1 rounded bg-emerald-glow text-black text-[10px] font-bold';
                    approve.textContent = 'Approve (second Admin)';
                    approve.addEventListener('click', () => reviewDriverSafetyEvidence(item.id, 'VERIFY', driverId));
                    const reject = document.createElement('button');
                    reject.type = 'button';
                    reject.className = 'px-2 py-1 rounded bg-crimson-dim text-crimson-glow text-[10px] font-bold';
                    reject.textContent = 'Reject';
                    reject.addEventListener('click', () => reviewDriverSafetyEvidence(item.id, 'REJECT', driverId));
                    actions.append(approve, reject);
                    row.querySelector('div').appendChild(actions);
                } else if (STATE.adminDataScope !== 'kyc' && item && item.record_status === 'VERIFIED' && item.status === 'VERIFIED') {
                    const revoke = document.createElement('button');
                    revoke.type = 'button';
                    revoke.className = 'mt-2 px-2 py-1 rounded bg-crimson-dim text-crimson-glow text-[10px] font-bold';
                    revoke.textContent = 'Revoke evidence';
                    revoke.addEventListener('click', () => revokeDriverSafetyEvidence(item.id, driverId));
                    row.querySelector('div').appendChild(revoke);
                }
            });

            const makeEvidenceForm = (kind, title, matchingTypes) => {
                const available = docs.filter(doc => matchingTypes.includes(String(doc.document_type || '').toUpperCase()) &&
                    String(doc.verification_status || '').toUpperCase() === 'VERIFIED');
                const panel = document.createElement('form');
                panel.className = 'p-3 rounded-xl bg-surface border border-border space-y-2';
                const heading = document.createElement('div');
                heading.className = 'text-xs font-bold text-white';
                heading.textContent = 'Submit ' + title + ' evidence';
                panel.appendChild(heading);
                const select = document.createElement('select');
                select.required = true;
                select.className = 'w-full bg-card border border-border rounded-lg px-2 py-2 text-xs text-white';
                const defaultOption = document.createElement('option');
                defaultOption.value = '';
                defaultOption.textContent = available.length ? 'Select verified source document' : 'No verified matching document — upload and review it first';
                select.appendChild(defaultOption);
                available.forEach(doc => {
                    const option = document.createElement('option');
                    option.value = doc.id;
                    option.textContent = (doc.document_type || 'Document') + ' · ' + (doc.file_name || doc.id);
                    select.appendChild(option);
                });
                panel.appendChild(select);

                const reference = document.createElement('input');
                reference.required = true;
                reference.maxLength = 128;
                reference.className = 'w-full bg-card border border-border rounded-lg px-2 py-2 text-xs text-white';
                reference.placeholder = kind === 'IDENTITY' ? 'Internal reference, e.g. IN-PERSON-REVIEW-2026' : 'Police certificate / acknowledgement reference';
                panel.appendChild(reference);

                let authority = null;
                if (kind === 'BACKGROUND') {
                    authority = document.createElement('input');
                    authority.required = true;
                    authority.maxLength = 160;
                    authority.className = reference.className;
                    authority.placeholder = 'Issuing police station / authority';
                    panel.appendChild(authority);
                }
                const issued = document.createElement('input');
                issued.type = 'date';
                issued.required = true;
                issued.className = reference.className;
                if (kind === 'BACKGROUND') {
                    issued.max = new Date(Date.now() - 7 * 86400000).toISOString().slice(0, 10);
                    issued.value = issued.max;
                    issued.title = 'The police clearance must be at least seven days old.';
                } else {
                    issued.value = new Date().toISOString().slice(0, 10);
                }
                panel.appendChild(issued);

                let attestation = null;
                if (kind === 'IDENTITY') {
                    const label = document.createElement('label');
                    label.className = 'flex items-start gap-2 text-[10px] text-slate-300';
                    attestation = document.createElement('input');
                    attestation.type = 'checkbox';
                    attestation.required = true;
                    label.append(attestation, document.createTextNode('I checked the original identity document and matched its photo to the applicant in person.'));
                    panel.appendChild(label);
                }
                const submit = document.createElement('button');
                submit.type = 'submit';
                submit.disabled = available.length === 0;
                submit.className = 'px-3 py-2 rounded-lg bg-cyan-glow text-black text-[10px] font-extrabold disabled:opacity-40';
                submit.textContent = 'Submit for second Admin approval';
                panel.appendChild(submit);
                panel.addEventListener('submit', async event => {
                    event.preventDefault();
                    const body = {
                        verification_type: kind,
                        evidence_document_id: select.value,
                        evidence_reference: reference.value.trim(),
                        evidence_issued_at: new Date(issued.value + 'T00:00:00.000Z').toISOString(),
                        identity_and_live_person_match: kind === 'IDENTITY' ? Boolean(attestation && attestation.checked) : false
                    };
                    if (authority) body.issuing_authority = authority.value.trim();
                    try {
                        const headers = { 'Content-Type': 'application/json' };
                        if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
                        const response = await fetch('/api/v1/admin/drivers/' + encodeURIComponent(driverId) + '/safety-verifications', {
                            method: 'POST', headers, body: JSON.stringify(body)
                        });
                        const result = await response.json().catch(() => ({}));
                        if (!response.ok) throw new Error(result.detail || 'Safety evidence submission failed.');
                        showToast(title + ' evidence submitted. A different Admin must approve it.');
                        await loadDriverKycDetails(driverId);
                    } catch (error) {
                        showToast(error.message || 'Safety evidence submission failed.', 'error');
                    }
                });
                container.appendChild(panel);
            };

            makeEvidenceForm('IDENTITY', 'identity', ['IDENTITY_PROOF', 'AADHAAR', 'AADHAAR_CARD', 'PASSPORT', 'VOTER_ID']);
            makeEvidenceForm('BACKGROUND', 'police clearance', ['POLICE_VERIFICATION']);
        }

        async function reviewDriverSafetyEvidence(verificationId, decision, driverId) {
            const promptText = decision === 'VERIFY'
                ? 'Record the independent verification notes (minimum 10 characters):'
                : 'Enter the reason for rejecting this evidence (minimum 10 characters):';
            const reviewNotes = window.prompt(promptText);
            if (!reviewNotes || reviewNotes.trim().length < 10) return;
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/admin/driver-safety-verifications/' + encodeURIComponent(verificationId) + '/review', {
                    method: 'PUT', headers, body: JSON.stringify({ decision, review_notes: reviewNotes.trim() })
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(result.detail || 'Safety verification review failed.');
                showToast(decision === 'VERIFY' ? 'Independent safety evidence approved.' : 'Safety evidence rejected.');
                await loadDriverKycDetails(driverId);
            } catch (error) {
                showToast(error.message || 'Safety verification review failed.', 'error');
            }
        }

        async function revokeDriverSafetyEvidence(verificationId, driverId) {
            const reason = window.prompt('Enter the revocation reason (minimum 10 characters):');
            if (!reason || reason.trim().length < 10) return;
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/admin/driver-safety-verifications/' + encodeURIComponent(verificationId) + '/revoke', {
                    method: 'PUT', headers, body: JSON.stringify({ reason: reason.trim() })
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(result.detail || 'Safety evidence revocation failed.');
                showToast('Safety evidence revoked. Driver duty is blocked until new evidence is approved.');
                await loadDriverKycDetails(driverId);
            } catch (error) {
                showToast(error.message || 'Safety evidence revocation failed.', 'error');
            }
        }

        async function activateAndAssignFleetVehicle(vehicleId, driverId, buttonEl) {
            if (!vehicleId || !driverId) return;
            if (buttonEl) buttonEl.disabled = true;
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;

                const patchRes = await fetch('/api/v1/admin/fleet/vehicles/' + encodeURIComponent(vehicleId), {
                    method: 'PATCH',
                    headers,
                    body: JSON.stringify({ is_active: true })
                });
                const patchPayload = await patchRes.json().catch(() => ({}));
                if (!patchRes.ok) {
                    throw new Error(patchPayload.detail || 'Failed to activate vehicle.');
                }

                const assignRes = await fetch('/api/v1/admin/fleet/vehicles/' + encodeURIComponent(vehicleId) + '/assign', {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ driver_id: driverId })
                });
                const assignPayload = await assignRes.json().catch(() => ({}));
                if (!assignRes.ok) {
                    throw new Error(assignPayload.detail || 'Vehicle activated, but assignment to pilot failed.');
                }

                showToast('Vehicle activated and assigned to pilot.');
                await loadDriverKycDetails(driverId);
                if (typeof loadInitialData === 'function') {
                    await loadInitialData();
                }
            } catch (error) {
                showToast(error.message || 'Failed to activate and assign vehicle.', 'error');
            } finally {
                if (buttonEl) buttonEl.disabled = false;
            }
        }

        async function deactivateFleetVehicle(vehicleId, driverId, buttonEl) {
            if (!vehicleId || !driverId) return;
            if (buttonEl) buttonEl.disabled = true;
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;

                const patchRes = await fetch('/api/v1/admin/fleet/vehicles/' + encodeURIComponent(vehicleId), {
                    method: 'PATCH',
                    headers,
                    body: JSON.stringify({ is_active: false })
                });
                const patchPayload = await patchRes.json().catch(() => ({}));
                if (!patchRes.ok) {
                    throw new Error(patchPayload.detail || 'Failed to deactivate vehicle.');
                }

                showToast('Vehicle deactivated.');
                await loadDriverKycDetails(driverId);
                if (typeof loadInitialData === 'function') {
                    await loadInitialData();
                }
            } catch (error) {
                showToast(error.message || 'Failed to deactivate vehicle.', 'error');
            } finally {
                if (buttonEl) buttonEl.disabled = false;
            }
        }

        async function openDriverDocumentContent(documentId) {
            const previewWindow = window.open('about:blank', '_blank');
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/admin/driver-documents/' +
                    encodeURIComponent(documentId) + '/content', { headers });
                if (!response.ok) {
                    if (previewWindow) previewWindow.close();
                    const result = await response.json().catch(() => ({}));
                    throw new Error(result.detail || 'Private document content is unavailable.');
                }
                const blob = await response.blob();
                const objectUrl = URL.createObjectURL(blob);
                if (previewWindow) previewWindow.location = objectUrl;
                else window.location.href = objectUrl;
            } catch (error) {
                showToast(error.message || 'Document preview failed.', 'error');
            }
        }

        async function submitDriverDocumentReview(driverId, documentId, status) {
            let reviewNotes = '';
            if (status === 'REJECTED') {
                reviewNotes = (document.getElementById('modal-rejection-reason').value || '').trim();
                if (reviewNotes.length < 8) {
                    showToast('Enter a rejection reason of at least 8 characters.', 'error');
                    return;
                }
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/admin/drivers/' + encodeURIComponent(driverId) +
                    '/documents/' + encodeURIComponent(documentId), {
                    method: 'PUT', headers,
                    body: JSON.stringify({ verification_status: status, review_notes: reviewNotes || null })
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(result.detail || 'Document review failed.');
                showToast('Document review saved: ' + status);
                await loadDriverKycDetails(driverId);
            } catch (error) {
                showToast(error.message || 'Document review failed.', 'error');
            }
        }

        async function submitInspectionReview(inspectionId, action) {
            let reason = '';
            if (action === 'REJECT') {
                reason = (document.getElementById('modal-rejection-reason').value || '').trim();
                if (reason.length < 8) {
                    showToast('Enter an inspection rejection reason of at least 8 characters.', 'error');
                    return;
                }
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/drivers/vehicle-inspections/admin/' +
                    encodeURIComponent(inspectionId) + '/review', {
                    method: 'PUT', headers,
                    body: JSON.stringify({ action, reason: reason || null })
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(result.detail || 'Inspection review failed.');
                showToast('Vehicle inspection review saved: ' + result.status);
                await loadDriverKycDetails(STATE.activeKycDriverId);
            } catch (error) {
                showToast(error.message || 'Inspection review failed.', 'error');
            }
        }

        async function submitDriverApproval(status) {
            const reason = document.getElementById('modal-rejection-reason').value;
            const driverId = STATE.activeKycDriverId;

            closeKycModal();
            showToast(`Updating Driver #${driverId.slice(0, 8)} status to ${status}...`);

            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                const res = await fetch('/api/v1/admin/drivers/' + encodeURIComponent(driverId) + '/approval', {
                    method: 'PUT',
                    headers,
                    body: JSON.stringify({ approval_status: status, rejection_reason: reason || null })
                });
                const result = await res.json().catch(() => ({}));
                if (res.ok) {
                    showToast('Driver accreditation confirmed: ' + status);
                    await loadInitialData();
                } else {
                    showToast(result.detail || 'Approval failed', 'error');
                    document.getElementById('modal-kyc-review').classList.remove('hidden');
                    await loadDriverKycDetails(driverId);
                }
            } catch (err) {
                showToast(err.message || 'Network error during driver approval', 'error');
                document.getElementById('modal-kyc-review').classList.remove('hidden');
            }
        }

        // Broadcast Push Notification (FCM Engine)
        function updateNotifPreview() {
            const title = document.getElementById('notif-title').value;
            const body = document.getElementById('notif-body').value;
            document.getElementById('preview-title').innerText = title.trim() || 'No title entered yet';
            document.getElementById('preview-body').innerText = body.trim() || 'No message entered yet';
        }

        function openTargetedBroadcastModal() {
            switchTab('notifications');
            if (STATE.selectedEntity && STATE.selectedEntity.type === 'driver') {
                document.getElementById('notif-title').value = `Direct Pilot Notice: ${STATE.selectedEntity.data.name}`;
                updateNotifPreview();
            }
        }

        async function submitBroadcastNotification() {
            const title = document.getElementById('notif-title').value;
            const message = document.getElementById('notif-body').value;
            const targetRole = document.getElementById('notif-target-role').value;
            const channel = document.getElementById('notif-channel').value;

            if (!title || !message) {
                showToast('Please provide both Title and Message', 'error');
                return;
            }

            showToast(`FCM Broadcast sending to ${targetRole} segment via FastAPI & Supabase...`);

            // Direct API call to FastAPI /api/v1/admin/broadcasts
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/broadcasts', {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify({ title, message, target_role: targetRole, channel })
                });
                if (res.ok) {
                    showToast(`Broadcast successfully delivered to ${targetRole} users!`);
                } else {
                    const err = await res.json().catch(() => ({}));
                    showToast(err.detail || err.message || 'Broadcast dispatch failed', 'error');
                }
            } catch (e) {
                showToast(e.message || 'Network error while dispatching broadcast', 'error');
            }
        }

        // Browser WebSockets cannot set Authorization headers. Obtain a short-lived,
        // single-use ticket over the authenticated HTTPS API before every connection.
        let _adminWsConnecting = false;
        let _adminWsReconnectTimer = null;
        let _adminWsReconnectAttempts = 0;
        const _adminWsReconnectMaxDelayMs = 30000;

        function scheduleAdminWebSocketReconnect(reason) {
            if (!STATE.adminToken || _adminWsReconnectTimer) return;
            const exponent = Math.min(_adminWsReconnectAttempts, 4);
            const retryDelayMs = Math.min(2000 * (2 ** exponent), _adminWsReconnectMaxDelayMs);
            _adminWsReconnectAttempts += 1;
            console.warn(`Admin WebSocket reconnect scheduled in ${retryDelayMs}ms (${reason || 'connection interrupted'}).`);
            _adminWsReconnectTimer = setTimeout(() => {
                _adminWsReconnectTimer = null;
                initWebSocket();
            }, retryDelayMs);
        }

        async function initWebSocket() {
            if (!STATE.adminToken || _adminWsConnecting) return;
            if (STATE.ws && (STATE.ws.readyState === WebSocket.CONNECTING || STATE.ws.readyState === WebSocket.OPEN)) return;

            _adminWsConnecting = true;
            try {
                const requestTicket = () => _nativeFetch('/api/v1/ws/ticket', {
                    method: 'POST',
                    headers: { 'Authorization': `Bearer ${STATE.adminToken}` }
                });
                let ticketRes = await requestTicket();
                if (ticketRes.status === 401 && STATE.adminRefreshToken && await refreshAdminSession()) {
                    ticketRes = await requestTicket();
                }
                if (!ticketRes.ok) {
                    if (ticketRes.status === 401 || ticketRes.status === 403) {
                        openAdminLoginModal();
                    } else {
                        console.warn('Admin WebSocket ticket unavailable; authenticated polling remains active.');
                        scheduleAdminWebSocketReconnect(`ticket HTTP ${ticketRes.status}`);
                    }
                    return;
                }

                const ticketData = await ticketRes.json();
                if (!ticketData.ticket || !STATE.adminToken) {
                    scheduleAdminWebSocketReconnect('ticket response missing a usable ticket');
                    return;
                }

                const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
                const wsUrl = `${protocol}//${window.location.host}/api/v1/ws/admin/telemetry?ticket=${encodeURIComponent(ticketData.ticket)}`;
                const socket = new WebSocket(wsUrl);
                STATE.ws = socket;

                socket.onopen = () => {
                    if (STATE.ws !== socket) return;
                    // Reset the backoff only after a successful authenticated handshake.
                    _adminWsReconnectAttempts = 0;
                    document.getElementById('connection-label').innerText = 'LIVE WS';
                    document.getElementById('connection-status-pill').className = 'flex items-center space-x-2 px-3 py-1 rounded-full bg-emerald-dim border border-emerald-glow/30 text-xs text-emerald-glow font-mono';
                };

                socket.onmessage = (event) => {
                    if (STATE.ws !== socket) return;
                    try {
                        const payload = JSON.parse(event.data);
                        handleLiveWsTelemetry(payload);
                    } catch (e) { }
                };

                socket.onclose = (event) => {
                    const isCurrentSocket = STATE.ws === socket;
                    if (isCurrentSocket) STATE.ws = null;
                    if (!isCurrentSocket || !STATE.adminToken) return;

                    // Policy close indicates an authorization/session problem. Transient
                    // network/server closes must not force a valid Admin to sign in again.
                    if (event.code === 1008) {
                        openAdminLoginModal();
                        return;
                    }
                    scheduleAdminWebSocketReconnect(`socket closed (${event.code})`);
                };

                socket.onerror = () => {
                    // onclose schedules a retry; authenticated HTTP polling remains active.
                };
            } catch (e) {
                console.warn('Admin WebSocket connection unavailable; polling remains active.', e);
                scheduleAdminWebSocketReconnect('connection or ticket request failed');
            } finally {
                _adminWsConnecting = false;
            }
        }

        // Ride lifecycle WebSocket messages are invalidation signals, not an
        // authoritative state store. Reconcile them against the authenticated DB feed.
        let _adminRideSnapshotRefreshTimer = null;
        let _adminRideSnapshotRefreshInFlight = false;
        let _adminRideSnapshotRefreshPending = false;

        function scheduleAdminOperationalSnapshotRefresh() {
            if (!STATE.adminToken) return;
            if (_adminRideSnapshotRefreshTimer) clearTimeout(_adminRideSnapshotRefreshTimer);
            _adminRideSnapshotRefreshTimer = setTimeout(async () => {
                _adminRideSnapshotRefreshTimer = null;
                if (_adminRideSnapshotRefreshInFlight) {
                    _adminRideSnapshotRefreshPending = true;
                    return;
                }

                _adminRideSnapshotRefreshInFlight = true;
                try {
                    const response = await _nativeFetch('/api/v1/admin/live-feed', {
                        headers: { 'Authorization': `Bearer ${STATE.adminToken}` }
                    });
                    if (!response.ok) {
                        throw new Error(`Admin ride reconciliation failed (HTTP ${response.status}).`);
                    }
                    const data = await response.json();
                    if (!STATE.adminToken) return;

                    STATE.drivers = Array.isArray(data.drivers) ? data.drivers : [];
                    STATE.activeRides = Array.isArray(data.active_rides) ? data.active_rides : [];
                    STATE.riders = Array.isArray(data.riders) ? data.riders : [];
                    STATE.customers = Array.isArray(data.customers) ? data.customers : [];
                    if (data.stats) {
                        STATE.stats = { ...(STATE.stats || {}), ...data.stats };
                        const onlineEl = document.getElementById('stat-online-drivers');
                        if (onlineEl) onlineEl.innerText = data.stats.online_drivers ?? 0;
                        const activeEl = document.getElementById('stat-active-rides');
                        if (activeEl) activeEl.innerText = data.stats.active_rides ?? 0;
                        const activeRideBadge = document.getElementById('badge-active-rides-tab');
                        if (activeRideBadge) activeRideBadge.innerText = data.stats.active_rides ?? 0;
                        const waitingEl = document.getElementById('stat-waiting-riders');
                        if (waitingEl) waitingEl.innerText = data.stats.waiting_riders ?? 0;
                        const pendingEl = document.getElementById('stat-pending-kyc');
                        if (pendingEl) pendingEl.innerText = data.stats.pending_kyc ?? 0;
                        const pendingBadge = document.getElementById('badge-pending-kyc');
                        if (pendingBadge) pendingBadge.innerText = data.stats.pending_kyc ?? 0;
                        const revenueEl = document.getElementById('stat-revenue');
                        if (revenueEl) revenueEl.innerText = `₹${Number(data.stats.gross_booking_inr ?? 0).toLocaleString()}`;
                    }
                    renderMapMarkers();
                    renderDriverTable();
                    renderRidesTable();
                    renderCustomerTable();
                } catch (error) {
                    console.warn('Admin ride state reconciliation failed; periodic sync remains available.', error);
                } finally {
                    _adminRideSnapshotRefreshInFlight = false;
                    if (_adminRideSnapshotRefreshPending) {
                        _adminRideSnapshotRefreshPending = false;
                        scheduleAdminOperationalSnapshotRefresh();
                    }
                }
            }, 150);
        }

        function handleLiveWsTelemetry(payload) {
            const rawEventType = String(payload?.event_type || payload?.type || payload?.event || '').trim();
            const eventAliases = {
                'DRIVER.LOCATION.UPDATED': 'DRIVER_LOCATION_UPDATE',
                'CUSTOMER.LOCATION.UPDATED': 'CUSTOMER_LOCATION_UPDATE',
                'DRIVER.OFFLINE': 'DRIVER_OFFLINE',
                'RIDE.STATUS.UPDATED': 'RIDE_STATUS_UPDATE'
            };
            const eventType = eventAliases[rawEventType.toUpperCase()] || rawEventType.toUpperCase();
            const eventPayload = payload?.payload && typeof payload.payload === 'object' ? payload.payload : payload;
            const driverId = String(eventPayload.driver_id || eventPayload.id || eventPayload.user_id || '');

            if (eventType === 'DRIVER_LOCATION_UPDATE') {
                const driver = STATE.drivers.find(d => String(d.id) === driverId || String(d.user_id) === driverId);
                if (!driver) return;
                const latitude = Number(eventPayload.latitude ?? eventPayload.driver_latitude);
                const longitude = Number(eventPayload.longitude ?? eventPayload.driver_longitude);
                if (!Number.isFinite(latitude) || !Number.isFinite(longitude) ||
                    latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180) return;
                const recordedAt = eventPayload.recorded_at || eventPayload.last_seen || eventPayload.updated_at || eventPayload.timestamp;
                const incomingTimestamp = recordedAt ? Date.parse(recordedAt) : NaN;
                const currentTimestamp = driver.location_recorded_at ? Date.parse(driver.location_recorded_at) : NaN;
                if (Number.isFinite(incomingTimestamp) && Number.isFinite(currentTimestamp) &&
                    incomingTimestamp < currentTimestamp) return;
                driver.lat = latitude;
                driver.lng = longitude;
                if (eventPayload.speed_kmh != null && Number.isFinite(Number(eventPayload.speed_kmh))) {
                    driver.speed = Number(eventPayload.speed_kmh);
                } else if (eventPayload.speed_mps != null && Number.isFinite(Number(eventPayload.speed_mps))) {
                    driver.speed = Number(eventPayload.speed_mps) * 3.6;
                } else if (eventPayload.speed != null && Number.isFinite(Number(eventPayload.speed))) {
                    driver.speed = Number(eventPayload.speed) * 3.6;
                }
                if (recordedAt) driver.location_recorded_at = recordedAt;
                renderMapMarkers();
                return;
            }

            if (eventType === 'DRIVER_DUTY_UPDATED') {
                // Duty changes are invalidation signals; re-read the committed backend snapshot.
                scheduleAdminOperationalSnapshotRefresh();
                return;
            }

            if (eventType === 'DRIVER_OFFLINE') {
                const driver = STATE.drivers.find(d => String(d.id) === driverId || String(d.user_id) === driverId);
                if (!driver) return;
                const wasOnline = ['AVAILABLE', 'IN_TRIP'].includes(String(driver.status || '').toUpperCase());
                driver.status = 'OFFLINE';
                driver.location_is_stale = true;
                if (wasOnline && STATE.stats) {
                    STATE.stats.online_drivers = Math.max(0, Number(STATE.stats.online_drivers || 0) - 1);
                    const onlineEl = document.getElementById('stat-online-drivers');
                    if (onlineEl) onlineEl.innerText = STATE.stats.online_drivers;
                }
                renderMapMarkers();
                renderDriverTable();
                return;
            }

            if (eventType === 'CUSTOMER_LOCATION_UPDATE') {
                const rideId = String(payload?.ride_id || eventPayload.ride_id || '');
                const activeRide = STATE.activeRides.find(ride => String(ride.id) === rideId);
                if (!rideId || !activeRide) return;
                const latitude = Number(eventPayload.latitude);
                const longitude = Number(eventPayload.longitude);
                if (!Number.isFinite(latitude) || !Number.isFinite(longitude) ||
                    latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180) return;
                let rider = STATE.riders.find(item => String(item.ride_id || item.id) === rideId);
                if (!rider) {
                    rider = {
                        id: rideId,
                        ride_id: rideId,
                        name: activeRide.rider || null,
                        phone: null,
                        rating: null,
                        trips: null,
                        waitMins: null,
                        pickup: activeRide.pickup || null,
                        targetDrop: activeRide.drop || null,
                        fare: activeRide.fare || null,
                        status: 'IN_RIDE'
                    };
                    STATE.riders.push(rider);
                }
                rider.lat = latitude;
                rider.lng = longitude;
                renderMapMarkers();
                return;
            }

            const rideEventStatuses = {
                RIDE_REQUESTED: 'REQUESTED',
                RIDE_ACCEPTED: 'ASSIGNED',
                DRIVER_ARRIVED: 'ARRIVED',
                TRIP_STARTED: 'IN_PROGRESS',
                TRIP_PAUSED: 'PAUSED',
                TRIP_RESUMED: 'IN_PROGRESS',
                TRIP_COMPLETED: 'COMPLETED',
                RIDE_CANCELLED: 'CANCELLED',
                RIDE_EXPIRED: 'EXPIRED'
            };
            const nextStatus = String(eventPayload.status || payload?.status || rideEventStatuses[eventType] || '').toUpperCase();
            const knownRideStatuses = ['REQUESTED', 'ASSIGNED', 'ARRIVED', 'IN_PROGRESS', 'PAUSED', 'COMPLETED', 'CANCELLED', 'EXPIRED'];
            const rideId = String(payload?.ride_id || eventPayload.ride_id || '');
            if (rideId && knownRideStatuses.includes(nextStatus)) {
                // Handles newly-created rides, missing rows, duplicate events and out-of-order
                // lifecycle messages using the database's committed state as authority.
                scheduleAdminOperationalSnapshotRefresh();
            }
        }

        // WebSocket telemetry drives live map/ride changes. REST is a recovery
        // snapshot: refresh every minute while the socket is healthy, every 15s
        // when it is disconnected. Avoid overlapping slow snapshots.
        let heartbeatCounter = 0;
        let heartbeatInFlight = false;
        async function syncHeartbeat() {
            if (!STATE.adminToken || heartbeatInFlight) return;

            heartbeatCounter++;
            const socketHealthy = STATE.ws?.readyState === WebSocket.OPEN;
            const refreshEveryTicks = socketHealthy ? 12 : 3;
            if (heartbeatCounter % refreshEveryTicks !== 0) return;

            heartbeatInFlight = true;
            try {
                if (STATE.adminDataScope === 'kyc') {
                    try {
                        const driverResponse = await fetch('/api/v1/admin/drivers', {
                            headers: { Authorization: 'Bearer ' + STATE.adminToken }
                        });
                        if (driverResponse.ok) {
                            const driverPayload = await driverResponse.json();
                            if (Array.isArray(driverPayload)) {
                                STATE.drivers = mapKycDriverRecords(driverPayload);
                                STATE.driverLoadError = null;
                                renderDriverTable();
                            }
                        }
                    } catch (error) {
                        console.warn('KYC driver queue heartbeat unavailable:', error);
                    }
                    return;
                }

                // Keep the permission boundary explicit even if the admin scope
                // changes while a fallback request is in flight.
                if (STATE.adminDataScope !== 'kyc') {
                    try {
                        const headers = { Authorization: `Bearer ${STATE.adminToken}` };
                        const res = await fetch('/api/v1/admin/live-feed', { headers });
                        if (res.ok) {
                            const data = await res.json();
                            if (STATE.adminDataScope !== 'kyc') {
                                if (data.stats) {
                                    STATE.stats = data.stats;
                                    const elOnline = document.getElementById('stat-online-drivers');
                                    if (elOnline) elOnline.innerText = data.stats.online_drivers ?? 0;
                                    const elRides = document.getElementById('stat-active-rides');
                                    if (elRides) elRides.innerText = data.stats.active_rides ?? 0;
                                    const elRev = document.getElementById('stat-revenue');
                                    if (elRev) elRev.innerText = `₹${Number(data.stats.gross_booking_inr ?? 0).toLocaleString()}`;
                                    const elWaiting = document.getElementById('stat-waiting-riders');
                                    if (elWaiting) elWaiting.innerText = data.stats.waiting_riders ?? 0;
                                    const elFilterRiders = document.getElementById('filter-riders-count');
                                    if (elFilterRiders) elFilterRiders.innerText = data.stats.waiting_riders ?? 0;
                                    const elPending = document.getElementById('stat-pending-kyc');
                                    if (elPending) elPending.innerText = data.stats.pending_kyc ?? 0;
                                    const elBadge = document.getElementById('badge-pending-kyc');
                                    if (elBadge) elBadge.innerText = data.stats.pending_kyc ?? 0;
                                    const activeRideBadge = document.getElementById('badge-active-rides-tab');
                                    if (activeRideBadge) activeRideBadge.innerText = data.stats.active_rides ?? 0;
                                    setAdminConnectionStatus('live');
                                }
                                STATE.drivers = Array.isArray(data.drivers) ? data.drivers : [];
                                STATE.riders = Array.isArray(data.riders) ? data.riders : [];
                                STATE.activeRides = Array.isArray(data.active_rides) ? data.active_rides : [];
                                STATE.customers = Array.isArray(data.customers) ? data.customers : [];
                                STATE.categories = Array.isArray(data.tariffs) ? data.tariffs : [];
                                STATE.vehicleCategories = Array.isArray(data.vehicle_categories) ? data.vehicle_categories : [];
                                fitMapToLiveEntities();
                                if (STATE.adminDataScope !== 'kyc') {
                                    renderMapMarkers();
                                }
                                renderDriverTable();
                                renderRidesTable();
                                renderCustomerTable();
                                renderTariffCards();
                            }
                        }
                    } catch (e) {
                        if (STATE.ws?.readyState !== WebSocket.OPEN) {
                            setAdminConnectionStatus('unavailable');
                        } else {
                            console.warn('Admin REST snapshot unavailable; live WebSocket remains connected.', e);
                        }
                    }
                }
            } finally {
                heartbeatInFlight = false;
            }
        }

        async function refreshAllData() {
            const icon = document.getElementById('refresh-icon');
            if (icon) icon.classList.add('animate-spin');
            try {
                const refreshed = await loadInitialData();
                if (refreshed) {
                    showToast(STATE.adminDataScope === 'kyc'
                        ? 'Driver KYC queue refreshed. Live rides, GPS/duty and fleet data remain restricted.'
                        : 'Admin operational data refreshed from the backend.');
                } else {
                    showToast('Admin live data could not be refreshed. Check the connection and session.', 'error');
                }
            } finally {
                if (icon) icon.classList.remove('animate-spin');
            }
        }

        // Stripe-Style Toast Notifications
        function showToast(message, type = 'success') {
            const container = document.getElementById('toast-container');
            const toast = document.createElement('div');

            const isError = type === 'error';
            toast.className = `pointer-events-auto flex items-center space-x-3 px-4 py-3 rounded-2xl ${isError ? 'bg-crimson-dim border-crimson-glow/40 text-crimson-glow' : 'bg-surface border-cyan-glow/30 text-white'} border shadow-2xl backdrop-blur-xl text-xs font-semibold transform translate-y-4 opacity-0 transition-all duration-300`;

            const iconEl = document.createElement('i');
            iconEl.setAttribute('data-lucide', isError ? 'alert-circle' : 'check-circle');
            iconEl.className = `w-4 h-4 ${isError ? 'text-crimson-glow' : 'text-cyan-glow'} flex-shrink-0`;
            const msgEl = document.createElement('span');
            msgEl.textContent = String(message ?? '');
            toast.append(iconEl, msgEl);

            container.appendChild(toast);
            lucide.createIcons();

            setTimeout(() => {
                toast.classList.remove('translate-y-4', 'opacity-0');
            }, 50);

            setTimeout(() => {
                toast.classList.add('opacity-0', 'translate-x-4');
                setTimeout(() => toast.remove(), 300);
            }, 3500);
        }

        // =========================================================================
        // DOMAIN: DRIVER PAYOUTS, WELFARE & COMMISSION RULES
        // =========================================================================
        function switchPayoutSubtab(subtabId) {
            if (subtabId === 'commission' && !STATE.commissionAccess?.can_review) {
                showToast('Commission access is restricted to the Super Administrator and assigned Commission Reviewer.', 'error');
                subtabId = 'withdrawals';
            }
            if (STATE.commissionAccess?.can_review && !STATE.commissionAccess?.can_manage &&
                !['commission'].includes(subtabId)) {
                showToast('This administrator has access only to Commission Review.', 'error');
                subtabId = 'commission';
            }
            const panels = ['withdrawals', 'accounts', 'welfare', 'commission', 'earnings'];
            panels.forEach(p => {
                const el = document.getElementById(`payout-subpanel-${p}`);
                if (el) {
                    if (p === subtabId) el.classList.remove('hidden');
                    else el.classList.add('hidden');
                }
                const btn = document.getElementById(`payout-subtab-btn-${p}`);
                if (btn) {
                    if (p === subtabId) {
                        btn.className = 'px-4 py-2 rounded-xl text-xs font-bold transition-all bg-emerald-dim text-emerald-glow border border-emerald-glow/30 flex items-center gap-2';
                    } else {
                        btn.className = 'px-4 py-2 rounded-xl text-xs font-bold transition-all text-slate-400 hover:text-white flex items-center gap-2';
                    }
                }
            });

            if (subtabId === 'withdrawals') loadPayoutsData();
            else if (subtabId === 'accounts') loadPayoutAccountsData();
            else if (subtabId === 'welfare') loadWelfareData();
            else if (subtabId === 'commission') loadCommissionsData();
            else if (subtabId === 'earnings') loadDriverEarningsData();
            lucide.createIcons();
        }

        async function loadPayoutsData() {
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/payouts', { headers });
                if (res.ok) {
                    STATE.payouts = await res.json();
                    renderPayoutsTable();
                    updatePayoutStats();
                }
            } catch (err) {
                console.error('Error loading payouts:', err);
            }
        }

        function updatePayoutStats() {
            const payouts = STATE.payouts || [];
            let pendingCents = 0;
            let settledCents = 0;
            payouts.forEach(p => {
                if (p.status === 'REQUESTED' || p.status === 'HELD' || p.status === 'PENDING') {
                    pendingCents += (p.amount_cents || 0);
                } else if (p.status === 'PAID' || p.status === 'SETTLED') {
                    settledCents += (p.amount_cents || 0);
                }
            });
            const elPending = document.getElementById('payout-stat-pending');
            if (elPending) elPending.innerText = `₹${(pendingCents / 100).toLocaleString(undefined, { minimumFractionDigits: 2 })}`;
            const elSettled = document.getElementById('payout-stat-settled');
            if (elSettled) elSettled.innerText = `₹${(settledCents / 100).toLocaleString(undefined, { minimumFractionDigits: 2 })}`;
        }

        function renderPayoutsTable() {
            const tbody = document.getElementById('payouts-table-body');
            if (!tbody) return;
            const filter = document.getElementById('payout-filter-status')?.value || 'ALL';
            const payouts = STATE.payouts || [];
            tbody.innerHTML = '';
            const filtered = payouts.filter(p => filter === 'ALL' || p.status === filter || (filter === 'PAID' && p.status === 'SETTLED'));
            if (filtered.length === 0) {
                tbody.innerHTML = `<tr><td colspan="8" class="py-6 text-center text-slate-500 font-mono">No payout requests matching filter [${filter}].</td></tr>`;
                return;
            }
            filtered.forEach(p => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                const amtRupees = ((p.amount_cents || 0) / 100).toFixed(2);
                let statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">REQUESTED</span>';
                if (p.status === 'APPROVED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-cyan-dim text-cyan-glow font-mono text-[10px] font-bold">APPROVED</span>';
                if (p.status === 'AWAITING_MANUAL_TRANSFER') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">AWAITING_MANUAL_TRANSFER</span>';
                if (p.status === 'PROCESSING') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-cyan-dim text-cyan-glow font-mono text-[10px] font-bold">PROCESSING</span>';
                if (p.status === 'PAID' || p.status === 'SETTLED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">PAID</span>';
                if (p.status === 'FAILED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-crimson-dim text-crimson-glow font-mono text-[10px] font-bold">FAILED</span>';
                if (p.status === 'REJECTED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-crimson-dim text-crimson-glow font-mono text-[10px] font-bold">REJECTED</span>';

                const maskedDest = escHtml(p.bank_account_mask || p.bank_account_masked || 'Primary Account');
                const safeId = escHtml(p.id || '');
                let actionBtns = '';
                if (p.status === 'REQUESTED' || p.status === 'PENDING') {
                    actionBtns = `
                        <div class="flex items-center justify-end gap-1.5">
                            <button type="button" data-payout-action="approve" class="px-2.5 py-1 rounded-lg bg-cyan-dim hover:bg-cyan-glow hover:text-black text-cyan-glow border border-cyan-glow/30 text-[11px] font-bold transition-all">Approve</button>
                            <button type="button" data-payout-action="reject" class="px-2.5 py-1 rounded-lg bg-crimson-dim hover:bg-crimson-glow hover:text-white text-crimson-glow border border-crimson-glow/30 text-[11px] font-bold transition-all">Reject</button>
                        </div>
                    `;
                } else if (p.status === 'APPROVED') {
                    const providerBtn = p.execution_mode === 'RAZORPAYX'
                        ? `<button type="button" data-payout-action="execute" class="px-2.5 py-1 rounded-lg bg-cyan-glow text-black font-extrabold text-[11px] hover:opacity-90 transition-all">Execute Provider</button>`
                        : '';
                    actionBtns = `
                        <div class="flex items-center justify-end gap-1.5">
                            ${providerBtn}
                            <button type="button" data-payout-action="settle" class="px-3 py-1 rounded-lg bg-emerald-glow text-black font-extrabold text-[11px] hover:opacity-90 transition-all">Record Transfer UTR</button>
                            <button type="button" data-payout-action="reject" class="px-2.5 py-1 rounded-lg bg-crimson-dim hover:bg-crimson-glow hover:text-white text-crimson-glow border border-crimson-glow/30 text-[11px] font-bold transition-all">Reject</button>
                        </div>
                    `;
                } else if (p.status === 'AWAITING_MANUAL_TRANSFER') {
                    actionBtns = `
                        <div class="flex items-center justify-end gap-1.5">
                            <span class="text-[10px] text-slate-400 font-mono">UTR: <strong class="text-white">${escHtml(p.settlement_reference || 'N/A')}</strong></span>
                            <button type="button" data-payout-action="confirm" class="px-3 py-1 rounded-lg bg-emerald-glow text-black font-extrabold text-[11px] hover:opacity-90 transition-all">Confirm Paid</button>
                            <button type="button" data-payout-action="fail" class="px-2.5 py-1 rounded-lg bg-crimson-dim text-crimson-glow border border-crimson-glow/30 text-[11px] font-bold">Mark Failed</button>
                        </div>
                    `;
                } else if (p.status === 'PROCESSING') {
                    actionBtns = `
                        <div class="flex items-center justify-end gap-1.5">
                            <button type="button" data-payout-action="reconcile" class="px-2.5 py-1 rounded-lg bg-cyan-dim text-cyan-glow border border-cyan-glow/30 text-[11px] font-bold">Reconcile</button>
                            <button type="button" data-payout-action="fail" class="px-2.5 py-1 rounded-lg bg-crimson-dim text-crimson-glow border border-crimson-glow/30 text-[11px] font-bold">Mark Failed</button>
                        </div>
                    `;
                } else if (p.status === 'FAILED') {
                    actionBtns = `
                        <div class="flex items-center justify-end gap-1.5">
                            <span class="text-[10px] text-crimson-glow" title="${escHtml(p.failure_reason || '')}">${escHtml((p.failure_reason || 'Failed').slice(0, 20))}</span>
                            <button type="button" data-payout-action="retry" class="px-2.5 py-1 rounded-lg bg-amber-dim text-amber-glow border border-amber-glow/30 text-[11px] font-bold">Retry</button>
                        </div>
                    `;
                } else if (p.status === 'PAID' || p.status === 'SETTLED') {
                    actionBtns = `<span class="text-[10px] text-slate-400 font-mono">UTR: <strong class="text-white">${escHtml(p.settlement_reference || p.payout_reference || 'N/A')}</strong></span>`;
                } else {
                    actionBtns = `<span class="text-[10px] text-crimson-glow" title="${escHtml(p.rejection_reason || '')}">${escHtml((p.rejection_reason || 'Reversed to Wallet').slice(0, 24))}</span>`;
                }

                tr.innerHTML = `
                    <td class="py-3.5 px-4 font-mono font-bold text-white">#${escHtml(String(p.id || '').slice(0, 8))}</td>
                    <td class="py-3.5 px-4">
                        <div class="text-white font-medium">Pilot #${escHtml((p.driver_id || '').slice(0, 8))}</div>
                        <span class="text-[10px] text-slate-500 font-mono">${escHtml(p.driver_id || '')}</span>
                    </td>
                    <td class="py-3.5 px-4 font-mono font-bold text-emerald-glow text-sm">₹${amtRupees}</td>
                    <td class="py-3.5 px-4 font-mono text-amber-glow">₹${((p.commission_settled_cents || 0) / 100).toFixed(2)}</td>
                    <td class="py-3.5 px-4 font-mono text-slate-300">${escHtml(p.bank_account_mask || p.bank_account_masked || 'Not provided')}</td>
                    <td class="py-3.5 px-4 text-slate-400 text-[11px] font-mono">${escHtml((p.requested_at || '').replace('T', ' ').slice(0, 19))}</td>
                    <td class="py-3.5 px-4">${statusBadge}</td>
                    <td class="py-3.5 px-4 text-right">${actionBtns}</td>
                `;
                tr.querySelectorAll('[data-payout-action]').forEach(btn => {
                    btn.addEventListener('click', () => {
                        const act = btn.getAttribute('data-payout-action');
                        if (act === 'approve') approvePayout(p.id);
                        else if (act === 'reject') openPayoutRejectModal(p.id);
                        else if (act === 'execute') executeProviderPayout(p.id);
                        else if (act === 'settle') openPayoutSettleModal(p.id, amtRupees, p.bank_account_mask || p.bank_account_masked || 'Primary Account');
                        else if (act === 'confirm') confirmManualTransfer(p.id);
                        else if (act === 'fail') failPayoutPrompt(p.id);
                        else if (act === 'reconcile') reconcilePayout(p.id);
                        else if (act === 'retry') retryPayout(p.id);
                    });
                });
                tbody.appendChild(tr);
            });
            lucide.createIcons();
        }

        function filterPayoutsTable() {
            renderPayoutsTable();
        }

        async function approvePayout(payoutId) {
            showToast(`Approving payout #${payoutId.slice(0, 8)}...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payouts/${payoutId}/approve`, {
                    method: 'POST',
                    headers: headers
                });
                if (res.ok) {
                    showToast(`Payout #${payoutId.slice(0, 8)} approved for bank settlement!`);
                    await loadPayoutsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Approval failed', 'error');
                }
            } catch (err) {
                showToast('Network error while approving payout', 'error');
            }
        }

        function openPayoutSettleModal(id, amount, bank) {
            STATE.activeSettlePayout = { id, amount, bank };
            document.getElementById('settle-modal-payout-id').innerText = id;
            document.getElementById('settle-modal-amount').innerText = `₹${amount}`;
            document.getElementById('settle-modal-bank').innerText = bank;
            document.getElementById('settle-modal-utr').value = '';
            document.getElementById('settle-modal-evidence').value = '';
            document.getElementById('modal-payout-settle').classList.remove('hidden');
            lucide.createIcons();
        }

        function closePayoutSettleModal() {
            document.getElementById('modal-payout-settle').classList.add('hidden');
        }

        async function submitPayoutSettleConfirm() {
            const utr = document.getElementById('settle-modal-utr').value.trim();
            const evidenceNotes = document.getElementById('settle-modal-evidence').value.trim();
            if (utr.length < 8) {
                showToast('Bank IMPS/UPI UTR (min 8 chars) is mandatory for transfer record', 'error');
                return;
            }
            if (evidenceNotes.length < 12) {
                showToast('Transfer evidence notes (min 12 characters) are required', 'error');
                return;
            }
            const payoutId = STATE.activeSettlePayout.id;
            closePayoutSettleModal();
            showToast(`Recording manual transfer for payout #${payoutId.slice(0, 8)} with UTR ${utr}...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payouts/${payoutId}/manual-transfer`, {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify({ settlement_reference: utr, evidence_notes: evidenceNotes })
                });
                if (res.ok) {
                    showToast(`Manual transfer recorded (AWAITING_MANUAL_TRANSFER). Confirm completion once bank clears.`);
                    await loadPayoutsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Recording manual transfer failed', 'error');
                }
            } catch (err) {
                showToast('Network error while recording manual transfer', 'error');
            }
        }

        async function confirmManualTransfer(payoutId) {
            const confirmationNotes = window.prompt('Enter independent bank-statement / transfer confirmation evidence (minimum 12 characters):');
            if (!confirmationNotes || confirmationNotes.trim().length < 12) {
                if (confirmationNotes !== null) showToast('Independent transfer evidence (min 12 characters) is required', 'error');
                return;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payouts/${payoutId}/confirm-manual-transfer`, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ confirmation_notes: confirmationNotes.trim() })
                });
                if (res.ok) {
                    showToast(`Payout #${payoutId.slice(0, 8)} confirmed PAID!`);
                    await loadPayoutsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Confirmation failed', 'error');
                }
            } catch (err) {
                showToast('Network error confirming manual transfer', 'error');
            }
        }

        async function executeProviderPayout(payoutId) {
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payouts/${payoutId}/execute`, { method: 'POST', headers });
                if (res.ok) {
                    const body = await res.json();
                    showToast(`Payout #${payoutId.slice(0, 8)} status: ${body.status}`);
                    await loadPayoutsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Provider execution failed', 'error');
                }
            } catch (err) {
                showToast('Network error executing provider payout', 'error');
            }
        }

        async function reconcilePayout(payoutId) {
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payouts/${payoutId}/reconcile`, { method: 'POST', headers });
                if (res.ok) {
                    const body = await res.json();
                    showToast(`Reconciled payout #${payoutId.slice(0, 8)}: ${body.status}`);
                    await loadPayoutsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Reconciliation failed', 'error');
                }
            } catch (err) {
                showToast('Network error reconciling payout', 'error');
            }
        }

        async function failPayoutPrompt(payoutId) {
            const reason = window.prompt('Enter failure reason (min 4 characters):');
            if (!reason || reason.trim().length < 4) return;
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payouts/${payoutId}/fail`, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ failure_reason: reason.trim() })
                });
                if (res.ok) {
                    showToast(`Payout #${payoutId.slice(0, 8)} marked FAILED and wallet hold reversed.`);
                    await loadPayoutsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Failed to mark payout failed', 'error');
                }
            } catch (err) {
                showToast('Network error marking payout failed', 'error');
            }
        }

        async function retryPayout(payoutId) {
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payouts/${payoutId}/retry`, { method: 'POST', headers });
                if (res.ok) {
                    showToast(`Payout #${payoutId.slice(0, 8)} moved back to APPROVED for retry.`);
                    await loadPayoutsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Retry failed', 'error');
                }
            } catch (err) {
                showToast('Network error retrying payout', 'error');
            }
        }

        function openPayoutRejectModal(id) {
            STATE.activeRejectPayoutId = id;
            document.getElementById('reject-modal-reason').value = '';
            document.getElementById('modal-payout-reject').classList.remove('hidden');
            lucide.createIcons();
        }

        function closePayoutRejectModal() {
            document.getElementById('modal-payout-reject').classList.add('hidden');
        }

        async function submitPayoutRejectConfirm() {
            const reason = document.getElementById('reject-modal-reason').value.trim();
            if (!reason) {
                showToast('Mandatory rejection reason required for audit & driver notification', 'error');
                return;
            }
            const payoutId = STATE.activeRejectPayoutId;
            closePayoutRejectModal();
            showToast(`Rejecting payout #${payoutId.slice(0, 8)} & executing compensating wallet reversal...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payouts/${payoutId}/reject`, {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify({ rejection_reason: reason })
                });
                if (res.ok) {
                    showToast(`Payout #${payoutId.slice(0, 8)} rejected. Held funds reversed to driver wallet!`);
                    await loadPayoutsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Rejection failed', 'error');
                }
            } catch (err) {
                showToast('Network error while rejecting payout', 'error');
            }
        }

        // --- Payout Accounts Manual Verification Functions ---
        async function loadPayoutAccountsData() {
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const filter = document.getElementById('payout-accounts-filter-status')?.value || 'ALL';
                const qs = filter && filter !== 'ALL' ? `?status_filter=${encodeURIComponent(filter)}` : '';
                const res = await fetch(`/api/v1/admin/payout-accounts${qs}`, { headers });
                if (res.ok) {
                    STATE.payoutAccounts = await res.json();
                    renderPayoutAccountsTable();
                } else {
                    showToast('Failed to load payout accounts', 'error');
                }
            } catch (err) {
                console.error('Error loading payout accounts:', err);
            }
        }

        function renderPayoutAccountsTable() {
            const tbody = document.getElementById('payout-accounts-table-body');
            if (!tbody) return;
            const accounts = STATE.payoutAccounts || [];
            tbody.innerHTML = '';
            if (accounts.length === 0) {
                tbody.innerHTML = `<tr><td colspan="7" class="py-6 text-center text-slate-500 font-mono">No payout accounts found for this filter.</td></tr>`;
                return;
            }
            accounts.forEach(a => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                let statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">PENDING_VERIFICATION</span>';
                if (a.verification_status === 'VERIFIED') {
                    statusBadge = '<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">VERIFIED</span>';
                } else if (a.verification_status === 'REJECTED') {
                    statusBadge = '<span class="px-2 py-0.5 rounded-md bg-crimson-dim text-crimson-glow font-mono text-[10px] font-bold">REJECTED</span>';
                }

                const destText = a.upi_vpa || `${a.account_number_mask || '****'}${a.ifsc_code ? ' • ' + a.ifsc_code : ''}`;
                const provenanceText = a.verification_status === 'VERIFIED'
                    ? `${a.verification_method || 'MANUAL_ADMIN_REVIEW'} • Ref: ${a.verification_reference || 'N/A'}`
                    : (a.verification_status === 'REJECTED'
                        ? `Rejected: ${a.rejection_reason || 'N/A'}`
                        : 'Awaiting manual admin review');

                let actions = `
                    <div class="flex items-center justify-end gap-1.5">
                        ${a.verification_status === 'VERIFIED'
                            ? `<button type="button" data-pa-reject class="px-2.5 py-1 rounded-lg bg-crimson-dim text-crimson-glow border border-crimson-glow/30 text-[11px] font-bold">${a.is_primary ? 'Revoke' : 'Reject'}</button>`
                            : `<button type="button" data-pa-verify class="px-2.5 py-1 rounded-lg bg-emerald-glow text-black font-extrabold text-[11px]">Verify</button>
                               <button type="button" data-pa-reject class="px-2.5 py-1 rounded-lg bg-crimson-dim text-crimson-glow border border-crimson-glow/30 text-[11px] font-bold">Reject</button>`}
                    </div>`;

                tr.innerHTML = `
                    <td class="py-3.5 px-4">
                        <div class="text-white font-medium">${escHtml(a.driver_name || 'Pilot')}</div>
                        <span class="text-[10px] text-slate-500 font-mono">${escHtml((a.driver_id || '').slice(0, 12))}</span>
                    </td>
                    <td class="py-3.5 px-4">
                        <div class="text-white font-mono text-[11px]">${escHtml(a.account_type || 'BANK_ACCOUNT')}</div>
                        <span class="text-[10px] text-slate-400">${escHtml(a.bank_name || '')}</span>
                    </td>
                    <td class="py-3.5 px-4 font-mono text-cyan-glow">${escHtml(destText)}</td>
                    <td class="py-3.5 px-4 text-slate-300">${escHtml(a.beneficiary_name || '')}</td>
                    <td class="py-3.5 px-4">${statusBadge}</td>
                    <td class="py-3.5 px-4 text-[11px] text-slate-400 font-mono">${escHtml(provenanceText)}</td>
                    <td class="py-3.5 px-4 text-right">${actions}</td>
                `;
                tr.querySelector('[data-pa-verify]')?.addEventListener('click', () => openPayoutAccountVerifyModal(a.id, destText));
                tr.querySelector('[data-pa-reject]')?.addEventListener('click', () => openPayoutAccountRejectModal(a.id));
                tbody.appendChild(tr);
            });
            lucide.createIcons();
        }

        function openPayoutAccountVerifyModal(accountId, destText) {
            STATE.activeVerifyPayoutAccountId = accountId;
            document.getElementById('verify-acct-modal-id').innerText = accountId;
            document.getElementById('verify-acct-modal-dest').innerText = destText;
            document.getElementById('verify-acct-modal-ref').value = '';
            document.getElementById('verify-acct-modal-notes').value = '';
            document.getElementById('modal-payout-account-verify').classList.remove('hidden');
        }

        function closePayoutAccountVerifyModal() {
            document.getElementById('modal-payout-account-verify').classList.add('hidden');
        }

        async function submitPayoutAccountVerify() {
            const accountId = STATE.activeVerifyPayoutAccountId;
            const ref = (document.getElementById('verify-acct-modal-ref')?.value || '').trim();
            const notes = (document.getElementById('verify-acct-modal-notes')?.value || '').trim();
            if (ref.length < 6) {
                showToast('Enter a valid verification evidence reference (min 6 chars)', 'error');
                return;
            }
            closePayoutAccountVerifyModal();
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payout-accounts/${accountId}/verify`, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ verification_reference: ref, verification_notes: notes || null })
                });
                if (res.ok) {
                    showToast('Payout account manually verified with audit record!');
                    await loadPayoutAccountsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Verification failed', 'error');
                }
            } catch (err) {
                showToast('Network error while verifying payout account', 'error');
            }
        }

        function openPayoutAccountRejectModal(accountId) {
            STATE.activeRejectPayoutAccountId = accountId;
            document.getElementById('reject-acct-modal-id').innerText = accountId;
            document.getElementById('reject-acct-modal-reason').value = '';
            document.getElementById('modal-payout-account-reject').classList.remove('hidden');
        }

        function closePayoutAccountRejectModal() {
            document.getElementById('modal-payout-account-reject').classList.add('hidden');
        }

        async function submitPayoutAccountReject() {
            const accountId = STATE.activeRejectPayoutAccountId;
            const reason = (document.getElementById('reject-acct-modal-reason')?.value || '').trim();
            if (reason.length < 6) {
                showToast('Enter a rejection reason (min 6 chars)', 'error');
                return;
            }
            closePayoutAccountRejectModal();
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/payout-accounts/${accountId}/reject`, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ rejection_reason: reason })
                });
                if (res.ok) {
                    showToast('Payout account rejected with audit record.');
                    await loadPayoutAccountsData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Rejection failed', 'error');
                }
            } catch (err) {
                showToast('Network error while rejecting payout account', 'error');
            }
        }

        // --- Welfare Relief Board Functions ---
        async function loadWelfareData() {
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/drivers/financials/admin/support-requests', { headers });
                if (res.ok) {
                    STATE.welfare = await res.json();
                    renderWelfareTable();
                    const elWelfare = document.getElementById('payout-stat-welfare');
                    if (elWelfare) elWelfare.innerText = `${STATE.welfare.length} Requests`;
                }
            } catch (err) {
                console.error('Error loading welfare requests:', err);
            }
        }

        function renderWelfareTable() {
            const tbody = document.getElementById('welfare-table-body');
            if (!tbody) return;
            const list = STATE.welfare || [];
            tbody.innerHTML = '';
            if (list.length === 0) {
                tbody.innerHTML = `<tr><td colspan="8" class="py-6 text-center text-slate-500 font-mono">No welfare relief requests currently submitted.</td></tr>`;
                return;
            }
            list.forEach(r => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                let statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">SUBMITTED</span>';
                if (r.status === 'APPROVED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-cyan-dim text-cyan-glow font-mono text-[10px] font-bold">APPROVED</span>';
                if (r.status === 'DISBURSED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">DISBURSED</span>';
                if (r.status === 'REJECTED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-crimson-dim text-crimson-glow font-mono text-[10px] font-bold">REJECTED</span>';

                tr.innerHTML = `
                    <td class="py-3.5 px-4 font-mono font-bold text-white">#${escHtml(String(r.id || '').slice(0, 8))}</td>
                    <td class="py-3.5 px-4">
                        <div class="text-white font-medium">Pilot #${escHtml((r.driver_id || '').slice(0, 8))}</div>
                    </td>
                    <td class="py-3.5 px-4 text-cyan-glow font-semibold">${escHtml(r.support_type || 'EMERGENCY_REPAIR')}</td>
                    <td class="py-3.5 px-4 font-mono font-bold text-emerald-glow">₹${(Number(r.amount_rupees) || 0).toLocaleString()}</td>
                    <td class="py-3.5 px-4 font-mono text-slate-400">${escHtml(r.repayment_terms_weeks || 4)} wks (0% APR)</td>
                    <td class="py-3.5 px-4 text-slate-300 text-xs max-w-xs truncate" title="${escHtml(r.reason || '')}">${escHtml(r.reason || 'N/A')}</td>
                    <td class="py-3.5 px-4">${statusBadge}</td>
                    <td class="py-3.5 px-4 text-right">
                        <button type="button" data-welfare-review class="px-3 py-1 rounded-lg bg-amber-dim hover:bg-amber-glow hover:text-black text-amber-glow border border-amber-glow/30 font-bold text-[11px] transition-all">
                            Review Board
                        </button>
                    </td>
                `;
                tr.querySelector('[data-welfare-review]')?.addEventListener('click', () => {
                    openWelfareReviewModal(r.id, r.support_type, r.amount_rupees, r.reason || '');
                });
                tbody.appendChild(tr);
            });
            lucide.createIcons();
        }

        function openWelfareReviewModal(id, type, amount, reason) {
            STATE.activeWelfareReview = { id, type, amount, reason };
            document.getElementById('welfare-modal-id').innerText = id;
            document.getElementById('welfare-modal-type').innerText = type;
            document.getElementById('welfare-modal-amount').innerText = `₹${amount}`;
            document.getElementById('welfare-modal-reason').innerText = reason;
            document.getElementById('welfare-modal-notes').value = '';
            document.getElementById('modal-welfare-review').classList.remove('hidden');
            lucide.createIcons();
        }

        function closeWelfareReviewModal() {
            document.getElementById('modal-welfare-review').classList.add('hidden');
        }

        async function submitWelfareReviewConfirm() {
            const status = document.getElementById('welfare-modal-status').value;
            const notes = document.getElementById('welfare-modal-notes').value.trim();
            if (!notes) {
                showToast('Board review notes & repayment terms are required', 'error');
                return;
            }
            const id = STATE.activeWelfareReview.id;
            closeWelfareReviewModal();
            showToast(`Submitting Board decision: ${status} for application #${id.slice(0, 8)}...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/drivers/financials/admin/support-requests/${id}/review`, {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify({ status: status, admin_notes: notes })
                });
                if (res.ok) {
                    showToast(`Welfare request #${id.slice(0, 8)} decision recorded: ${status}!`);
                    await loadWelfareData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Welfare review failed', 'error');
                }
            } catch (err) {
                showToast('Network error during welfare review', 'error');
            }
        }

        // --- Driver Gross Earnings & Deferred Commission ---
        async function loadDriverEarningsData(offset = 0) {
            const tbody = document.getElementById('driver-earnings-table-body');
            STATE.driverEarningsOffset = Math.max(0, Number(offset) || 0);
            if (tbody) tbody.innerHTML = '<tr><td colspan="8" class="py-6 text-center text-slate-500 font-mono">Loading driver financial summaries...</td></tr>';
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/driver-earnings?limit=100&offset=${STATE.driverEarningsOffset}`, { headers });
                if (!res.ok) throw new Error(`Driver earnings request failed: HTTP ${res.status}`);
                const payload = await res.json();
                STATE.driverEarnings = Array.isArray(payload.items) ? payload.items : [];
                STATE.driverEarningsTotal = Number(payload.total) || 0;
                renderDriverEarningsTable();
                updateDriverEarningsPagination();
            } catch (err) {
                if (tbody) tbody.innerHTML = '<tr><td colspan="8" class="py-6 text-center text-rose-400 font-mono">Driver earnings could not be loaded.</td></tr>';
                console.error('Error loading driver earnings:', err);
            }
        }

        function changeDriverEarningsPage(direction) {
            const nextOffset = STATE.driverEarningsOffset + (direction * 100);
            if (nextOffset < 0 || nextOffset >= STATE.driverEarningsTotal) return;
            loadDriverEarningsData(nextOffset);
        }

        function updateDriverEarningsPagination() {
            const info = document.getElementById('driver-earnings-page-info');
            const previous = document.getElementById('driver-earnings-prev');
            const next = document.getElementById('driver-earnings-next');
            const total = STATE.driverEarningsTotal || 0;
            const offset = STATE.driverEarningsOffset || 0;
            const count = (STATE.driverEarnings || []).length;
            if (info) info.textContent = total === 0 ? 'No active drivers' : `Showing ${offset + 1}–${offset + count} of ${total} active drivers`;
            if (previous) previous.disabled = offset <= 0;
            if (next) next.disabled = offset + count >= total;
        }

        function renderDriverEarningsTable() {
            const tbody = document.getElementById('driver-earnings-table-body');
            if (!tbody) return;
            tbody.innerHTML = '';
            const rows = STATE.driverEarnings || [];
            if (rows.length === 0) {
                tbody.innerHTML = '<tr><td colspan="8" class="py-6 text-center text-slate-500 font-mono">No active driver financial records found.</td></tr>';
                return;
            }
            rows.forEach(item => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                const money = cents => new Intl.NumberFormat('en-IN', {
                    style: 'currency', currency: item.currency || 'INR', minimumFractionDigits: 2
                }).format((Number.isFinite(Number(cents)) ? Number(cents) : 0) / 100);
                const cells = [
                    `${item.driver_name || 'Driver'} · #${String(item.driver_id || '').slice(0, 8)}`,
                    money(item.gross_earnings_cents),
                    money(item.commission_accrued_cents),
                    money(item.commission_outstanding_cents),
                    money(item.wallet_balance_cents),
                    money(item.withdrawable_balance_cents),
                    `Payable: ${money(item.commission_payable_cents)} · Receivable: ${money(item.commission_receivable_cents)}`,
                    `${Number(item.completed_trips) || 0} trips · ${Number(item.commission_snapshot_missing_count) || 0} missing`
                ];
                cells.forEach((value, index) => {
                    const td = document.createElement('td');
                    td.className = 'py-3 px-4 font-mono text-slate-300';
                    td.textContent = value;
                    if (index === 1 || index === 5) td.classList.add('text-emerald-glow', 'font-bold');
                    if (index === 2 || index === 3) td.classList.add('text-amber-glow');
                    if (index === 7 && Number(item.commission_snapshot_missing_count) > 0) td.classList.add('text-amber-glow');
                    tr.appendChild(td);
                });
                tbody.appendChild(tr);
            });
        }

        // --- Super Admin Category-wise Commission Management ---
        async function refreshCommissionManagementAccess() {
            const tab = document.getElementById('payout-subtab-btn-commission');
            if (tab) tab.classList.add('hidden');
            STATE.commissionAccess = { can_manage: false, can_review: false, categories: [] };
            if (!STATE.adminToken) return false;

            try {
                let headers = { Authorization: 'Bearer ' + STATE.adminToken };
                let response = await _nativeFetch('/api/v1/admin/commissions/access', { headers });
                if (response.status === 401 && STATE.adminRefreshToken) {
                    const refreshed = await refreshAdminSession();
                    if (refreshed && STATE.adminToken) {
                        headers = { Authorization: 'Bearer ' + STATE.adminToken };
                        response = await _nativeFetch('/api/v1/admin/commissions/access', { headers });
                    }
                }
                if (!response.ok) {
                    if (response.status === 401) openAdminLoginModal();
                    return false;
                }

                const access = await response.json();
                STATE.commissionAccess = {
                    can_manage: access.can_manage === true,
                    can_review: access.can_review === true,
                    categories: Array.isArray(access.categories) ? access.categories : []
                };
                if (tab && STATE.commissionAccess.can_review) tab.classList.remove('hidden');

                const createPanel = document.getElementById('commission-create-panel');
                if (createPanel) createPanel.classList.toggle('hidden', !STATE.commissionAccess.can_manage);
                const reviewerPanel = document.getElementById('commission-reviewer-access-panel');
                if (reviewerPanel) reviewerPanel.classList.toggle('hidden', !STATE.commissionAccess.can_manage);

                const reviewerOnly = STATE.commissionAccess.can_review && !STATE.commissionAccess.can_manage;
                ['withdrawals', 'accounts', 'welfare', 'earnings'].forEach(panel => {
                    const button = document.getElementById('payout-subtab-btn-' + panel);
                    const section = document.getElementById('payout-subpanel-' + panel);
                    if (button) button.classList.toggle('hidden', reviewerOnly);
                    if (section && reviewerOnly) section.classList.add('hidden');
                });
                const financeSummary = document.getElementById('payout-financial-summary');
                if (financeSummary) financeSummary.classList.toggle('hidden', reviewerOnly);
                const refreshButton = document.getElementById('payout-refresh-ledger-button');
                if (refreshButton) refreshButton.classList.toggle('hidden', reviewerOnly);
                const title = document.getElementById('payouts-section-title');
                const description = document.getElementById('payouts-section-description');
                if (title) title.textContent = reviewerOnly
                    ? 'Commission Review'
                    : 'Driver Payouts, Settlement Gateway & Chauffeur Welfare Board';
                if (description) description.textContent = reviewerOnly
                    ? 'Read category rates and independently approve or reject pending commission versions.'
                    : 'Two-phase IMPS/UPI banking settlements, compensating ledger reversals & 0% APR relief aid';

                const categorySelect = document.getElementById('new-commission-category');
                if (categorySelect) {
                    const selected = categorySelect.value;
                    categorySelect.replaceChildren();
                    const placeholder = document.createElement('option');
                    placeholder.value = '';
                    placeholder.textContent = 'Select active vehicle category';
                    categorySelect.appendChild(placeholder);
                    STATE.commissionAccess.categories.forEach(category => {
                        const option = document.createElement('option');
                        option.value = category.id;
                        option.textContent = category.name + ' (' + category.code + ')';
                        categorySelect.appendChild(option);
                    });
                    if (STATE.commissionAccess.categories.some(category => category.id === selected)) {
                        categorySelect.value = selected;
                    }
                }

                if (STATE.commissionAccess.can_manage) await loadCommissionReviewers();
                if (reviewerOnly && STATE.currentTab === 'payouts') switchPayoutSubtab('commission');
                return true;
            } catch (err) {
                console.error('Commission access could not be loaded:', err);
                return false;
            }
        }

        async function loadCommissionReviewers() {
            if (!STATE.commissionAccess?.can_manage) return;
            const tbody = document.getElementById('commission-reviewers-table-body');
            if (tbody) tbody.innerHTML = '<tr><td colspan="4" class="py-4 text-center text-slate-500">Loading administrator access...</td></tr>';
            try {
                const response = await fetch('/api/v1/admin/commissions/reviewers');
                const data = await response.json().catch(() => []);
                if (!response.ok || !Array.isArray(data)) {
                    throw new Error(data.detail || 'Commission reviewer list could not be loaded.');
                }
                STATE.commissionReviewers = data;
                renderCommissionReviewersTable();
            } catch (err) {
                console.error('Commission reviewer list failed:', err);
                if (tbody) tbody.innerHTML = '<tr><td colspan="4" class="py-4 text-center text-rose-300">Reviewer access list unavailable.</td></tr>';
            }
        }

        function renderCommissionReviewersTable() {
            const tbody = document.getElementById('commission-reviewers-table-body');
            if (!tbody) return;
            tbody.replaceChildren();
            const reviewers = STATE.commissionReviewers || [];
            if (!reviewers.length) {
                const row = document.createElement('tr');
                const cell = document.createElement('td');
                cell.colSpan = 4;
                cell.className = 'py-4 text-center text-slate-500';
                cell.textContent = 'No other active administrator account is available for independent review.';
                row.appendChild(cell);
                tbody.appendChild(row);
                return;
            }

            reviewers.forEach(reviewer => {
                const row = document.createElement('tr');
                row.className = 'hover:bg-surface/50';
                const name = document.createElement('td');
                name.className = 'py-3 px-3 font-semibold text-white';
                name.textContent = reviewer.full_name || 'Administrator';
                const email = document.createElement('td');
                email.className = 'py-3 px-3 text-slate-400';
                email.textContent = reviewer.email || 'Not provided';
                const status = document.createElement('td');
                status.className = 'py-3 px-3';
                status.textContent = reviewer.is_commission_reviewer ? 'Assigned' : 'Not assigned';
                status.classList.add(reviewer.is_commission_reviewer ? 'text-emerald-glow' : 'text-slate-400');
                const actionCell = document.createElement('td');
                actionCell.className = 'py-3 px-3';
                const action = document.createElement('button');
                action.type = 'button';
                action.className = reviewer.is_commission_reviewer
                    ? 'px-3 py-1.5 rounded-lg bg-crimson-dim text-crimson-glow hover:bg-crimson-dim/80'
                    : 'px-3 py-1.5 rounded-lg bg-cyan-dim text-cyan-glow hover:bg-cyan-dim/80';
                action.textContent = reviewer.is_commission_reviewer ? 'Revoke access' : 'Grant review access';
                action.addEventListener('click', () => toggleCommissionReviewerAccess(
                    reviewer.user_id, !reviewer.is_commission_reviewer
                ));
                actionCell.appendChild(action);
                row.append(name, email, status, actionCell);
                tbody.appendChild(row);
            });
        }

        async function toggleCommissionReviewerAccess(userId, enabled) {
            if (!STATE.commissionAccess?.can_manage) return;
            const decision = enabled ? 'grant' : 'revoke';
            if (!window.confirm('Are you sure you want to ' + decision + ' Commission Reviewer access?')) return;
            try {
                const response = await fetch('/api/v1/admin/commissions/reviewers/' + encodeURIComponent(userId), {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: enabled })
                });
                const body = await response.json().catch(() => ({}));
                if (!response.ok) {
                    showToast(body.detail || 'Commission reviewer access update failed.', 'error');
                    return;
                }
                showToast(enabled ? 'Commission review access granted.' : 'Commission review access revoked.');
                await loadCommissionReviewers();
            } catch (err) {
                showToast('Network error while updating commission reviewer access.', 'error');
            }
        }

        async function loadCommissionsData() {
            if (!STATE.commissionAccess?.can_review) return;
            try {
                const res = await fetch('/api/v1/admin/commissions');
                if (res.ok) {
                    STATE.commissions = await res.json();
                    renderCommissionsTable();
                    renderCommissionActiveRates();
                    const activeCount = STATE.commissions.filter(c => c.is_active && c.approval_status === 'ACTIVE').length;
                    const el = document.getElementById('payout-stat-commission');
                    if (el) el.innerText = activeCount ? (activeCount + ' active rule' + (activeCount === 1 ? '' : 's')) : 'No active rule';
                } else {
                    const el = document.getElementById('payout-stat-commission');
                    if (el) el.innerText = 'Unavailable';
                }
            } catch (err) {
                const el = document.getElementById('payout-stat-commission');
                if (el) el.innerText = 'Unavailable';
                console.error('Error loading commissions:', err);
            }
        }

        function renderCommissionActiveRates() {
            const tbody = document.getElementById('commission-active-rates-body');
            if (!tbody) return;
            tbody.replaceChildren();
            const categories = STATE.commissionAccess?.categories || [];
            const rules = STATE.commissions || [];
            const globalFallback = rules.find(rule =>
                !rule.category_id && rule.is_active && rule.approval_status === 'ACTIVE'
            );

            if (!categories.length) {
                const row = document.createElement('tr');
                const cell = document.createElement('td');
                cell.colSpan = 5;
                cell.className = 'py-4 text-center text-slate-500';
                cell.textContent = 'No active vehicle categories are configured.';
                row.appendChild(cell);
                tbody.appendChild(row);
                return;
            }

            categories.forEach(category => {
                const row = document.createElement('tr');
                row.className = 'hover:bg-surface/50';
                const rule = rules.find(item =>
                    item.category_id === category.id &&
                    item.is_active &&
                    item.approval_status === 'ACTIVE'
                );
                const appliedRule = rule || globalFallback;
                const rawPercent = appliedRule
                    ? (appliedRule.platform_commission_percentage ?? appliedRule.commission_percentage)
                    : null;
                const percent = rawPercent === null || rawPercent === undefined ? NaN : Number(rawPercent);
                const values = [
                    category.name + ' (' + category.code + ')',
                    Number.isFinite(percent) ? percent.toFixed(2) + '%' : 'Not configured',
                    appliedRule ? ('v' + (appliedRule.version || '—')) : '—',
                    appliedRule ? (appliedRule.effective_from || '—').slice(0, 10) : '—',
                    rule ? 'CATEGORY RATE' : (globalFallback ? 'LEGACY GLOBAL FALLBACK' : 'NO ACTIVE RATE')
                ];
                values.forEach((value, index) => {
                    const cell = document.createElement('td');
                    cell.className = 'py-3 px-3';
                    cell.textContent = value;
                    if (index === 1 && appliedRule) cell.classList.add('font-mono', 'font-bold', 'text-purple-300');
                    if (index === 4) cell.classList.add(rule || globalFallback ? 'text-emerald-glow' : 'text-amber-glow');
                    row.appendChild(cell);
                });
                tbody.appendChild(row);
            });
        }

        function renderCommissionsTable() {
            const tbody = document.getElementById('commission-table-body');
            if (!tbody) return;
            tbody.replaceChildren();
            const list = STATE.commissions || [];
            if (!list.length) {
                const row = document.createElement('tr');
                const cell = document.createElement('td');
                cell.colSpan = 7;
                cell.className = 'py-4 text-center text-slate-500 font-mono';
                cell.textContent = 'No category commission versions created yet.';
                row.appendChild(cell);
                tbody.appendChild(row);
                return;
            }

            list.forEach(rule => {
                const row = document.createElement('tr');
                row.className = 'hover:bg-surface/50 transition-colors';
                const platformPct = Number(rule.platform_commission_percentage ?? rule.commission_percentage);
                const driverPct = Number(rule.driver_share_percentage ?? rule.driver_share_percent);
                const status = rule.approval_status || (rule.is_active ? 'ACTIVE' : 'DRAFT');
                const category = rule.category_name
                    ? rule.category_name + (rule.category_code ? ' (' + rule.category_code + ')' : '')
                    : (rule.category_id ? 'Retired / unknown category' : 'Legacy global rule');
                const values = [
                    'v' + (rule.version || '?'),
                    category,
                    Number.isFinite(platformPct) ? platformPct.toFixed(2) + '%' : 'N/A',
                    Number.isFinite(driverPct) ? driverPct.toFixed(2) + '%' : 'N/A',
                    status,
                    (rule.effective_from || '').slice(0, 10) || '—'
                ];
                values.forEach((value, index) => {
                    const cell = document.createElement('td');
                    cell.className = 'py-2.5 px-3';
                    cell.textContent = value;
                    if (index === 0) cell.classList.add('font-mono', 'font-bold', 'text-white');
                    if (index === 2) cell.classList.add('font-mono', 'font-bold', 'text-purple-300');
                    if (index === 3) cell.classList.add('font-mono', 'font-bold', 'text-emerald-glow');
                    if (index === 4) {
                        cell.classList.add('font-mono', 'text-[10px]', 'font-bold');
                        if (status === 'ACTIVE') cell.classList.add('text-emerald-glow');
                        else if (status === 'PENDING') cell.classList.add('text-amber-glow');
                        else if (status === 'REJECTED') cell.classList.add('text-crimson-glow');
                        else cell.classList.add('text-slate-400');
                    }
                    row.appendChild(cell);
                });

                const actions = document.createElement('td');
                actions.className = 'py-2.5 px-3';
                if (status === 'PENDING') {
                    const createdByCurrentAdmin = Boolean(
                        rule.created_by && STATE.adminUser?.id &&
                        String(rule.created_by) === String(STATE.adminUser.id)
                    );
                    if (createdByCurrentAdmin) {
                        actions.textContent = 'Awaiting a different admin';
                        actions.classList.add('text-amber-glow', 'text-[10px]');
                    } else {
                        const approve = document.createElement('button');
                        approve.type = 'button';
                        approve.textContent = 'Approve';
                        approve.className = 'px-2 py-1 rounded bg-emerald-dim text-emerald-glow mr-1';
                        approve.addEventListener('click', () => reviewCommissionRule(rule.id, true));
                        const reject = document.createElement('button');
                        reject.type = 'button';
                        reject.textContent = 'Reject';
                        reject.className = 'px-2 py-1 rounded bg-crimson-dim text-crimson-glow';
                        reject.addEventListener('click', () => reviewCommissionRule(rule.id, false));
                        actions.append(approve, reject);
                    }
                } else {
                    actions.textContent = '—';
                    actions.classList.add('text-slate-500');
                }
                row.appendChild(actions);
                tbody.appendChild(row);
            });
        }

        async function reviewCommissionRule(ruleId, approve) {
            const decision = approve ? 'approve' : 'reject';
            const reason = window.prompt('Reason to ' + decision + ' commission rule ' + ruleId + ':');
            if (!reason || reason.trim().length < 10) {
                showToast('A review reason of at least 10 characters is required.', 'error');
                return;
            }
            try {
                const res = await fetch('/api/v1/admin/commissions/' + encodeURIComponent(ruleId) + '/review', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ approve: approve, reason: reason.trim() })
                });
                const body = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(body.detail || 'Commission rule review failed', 'error');
                    return;
                }
                showToast('Commission rule ' + (approve ? 'approved' : 'rejected') + '.');
                await loadCommissionsData();
            } catch (err) {
                showToast('Network error while reviewing commission rule', 'error');
            }
        }

        async function submitNewCommissionRule() {
            if (!STATE.commissionAccess?.can_manage) {
                showToast('Only the Super Administrator can propose a platform commission rate.', 'error');
                return;
            }
            const categoryId = document.getElementById('new-commission-category')?.value || '';
            const category = (STATE.commissionAccess.categories || []).find(item => item.id === categoryId);
            const percent = Number(document.getElementById('new-commission-percent')?.value);
            const reason = document.getElementById('new-commission-reason')?.value.trim() || '';
            if (!category) {
                showToast('Select an active vehicle category.', 'error');
                return;
            }
            if (!Number.isFinite(percent) || percent < 0 || percent > 100) {
                showToast('Enter a valid platform commission percentage from 0 to 100.', 'error');
                return;
            }
            if (reason.length < 12) {
                showToast('Business justification must be at least 12 characters.', 'error');
                return;
            }

            try {
                const response = await fetch('/api/v1/admin/commissions', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        rule_name: category.name + ' Platform Commission ' + percent + '%',
                        category_id: category.id,
                        commission_percentage: percent,
                        reason: reason
                    })
                });
                const body = await response.json().catch(() => ({}));
                if (!response.ok) {
                    showToast(body.detail || 'Category commission draft could not be created.', 'error');
                    return;
                }
                showToast(category.name + ' commission rate ' + percent + '% submitted for independent review.');
                document.getElementById('new-commission-reason').value = '';
                await loadCommissionsData();
            } catch (err) {
                showToast('Network error while submitting category commission rate.', 'error');
            }
        }

        // =========================================================================
        // DOMAIN: GEOFENCES & DYNAMIC SURGE PRICING SCHEDULER
        // =========================================================================
        let OPERATING_CITY_REGIONS = [];
        let OPERATING_CITIES_LIST = [];
        let OPERATING_CITIES_LOADED = false;
        let ACTIVE_EDIT_OPERATING_CITY_ID = null;
        let GEO_CITY_FILTER = '';
        let ACTIVE_EDIT_GEOFENCE_ID = null;
        let ACTIVE_EDIT_GEOFENCE_IS_ACTIVE = false;

        async function ensureOperatingCitiesLoaded(force = false) {
            if (!OPERATING_CITIES_LOADED || force) {
                await loadOperatingCities();
            }
        }

        function populateOperatingCitySelectors() {
            const cities = Array.isArray(OPERATING_CITIES_LIST) ? OPERATING_CITIES_LIST : [];
            const activeCities = cities.filter((c) => Boolean(c.catalog_active));

            const geoType = document.getElementById('geo-type')?.value || 'SERVICE_AREA';
            const geoSelect = document.getElementById('geo-city-code');
            if (geoSelect) {
                const prev = geoSelect.value;
                const placeholderLabel = geoType === 'SERVICE_AREA'
                    ? 'Select registered active operating city'
                    : 'Optional: link to registered operating city';
                geoSelect.innerHTML = `<option value="">${placeholderLabel}</option>` + cities.map((c) => {
                    const inactiveAttr = (!c.catalog_active && geoType === 'SERVICE_AREA') ? ' disabled' : '';
                    const suffix = c.catalog_active ? '' : ' [INACTIVE]';
                    return `<option value="${escHtml(c.city_code)}"${inactiveAttr}>${escHtml(c.city_name)} (${escHtml(c.city_code)})${suffix}</option>`;
                }).join('');
                if (prev && cities.some((c) => c.city_code === prev && (geoType !== 'SERVICE_AREA' || c.catalog_active))) {
                    geoSelect.value = prev;
                }
            }

            const tariffFilter = document.getElementById('tariff-city-filter');
            if (tariffFilter) {
                tariffFilter.innerHTML = '<option value="">All Registered Operating Cities</option>' + cities.map((c) => (
                    `<option value="${escHtml(c.city_code)}">${escHtml(c.city_name)} (${escHtml(c.city_code)})${c.catalog_active ? '' : ' [INACTIVE]'}</option>`
                )).join('');
                if (TARIFF_CITY_FILTER && cities.some((c) => c.city_code === TARIFF_CITY_FILTER)) {
                    tariffFilter.value = TARIFF_CITY_FILTER;
                }
            }

            const draftCity = document.getElementById('fare-draft-city');
            if (draftCity) {
                const prevDraft = draftCity.value || TARIFF_CITY_FILTER;
                draftCity.innerHTML = '<option value="">Select active city</option>' + activeCities.map((c) => (
                    `<option value="${escHtml(c.city_code)}">${escHtml(c.city_name)} (${escHtml(c.city_code)})</option>`
                )).join('');
                if (prevDraft && activeCities.some((c) => c.city_code === prevDraft)) {
                    draftCity.value = prevDraft;
                }
            }

            const districtSelect = document.getElementById('fare-draft-district');
            if (districtSelect) {
                const prevDistrict = districtSelect.value;
                const districtMap = new Map();
                activeCities.forEach((city) => {
                    const code = String(city.district_code || '').trim().toUpperCase();
                    if (code) districtMap.set(code, String(city.district_name || code));
                });
                districtSelect.innerHTML = '<option value="">Select registered district</option>' +
                    Array.from(districtMap.entries()).sort((a, b) => a[1].localeCompare(b[1])).map(([code, name]) =>
                        '<option value="' + escHtml(code) + '">' + escHtml(name) + ' (' + escHtml(code) + ')</option>'
                    ).join('');
                if (prevDistrict && districtMap.has(prevDistrict)) districtSelect.value = prevDistrict;
            }
            onFareDraftScopeChange();

            const modalCity = document.getElementById('tariff-input-city');
            if (modalCity) {
                const prevModal = modalCity.value;
                modalCity.innerHTML = '<option value="">Select active operating city</option>' + activeCities.map((c) => (
                    `<option value="${escHtml(c.city_code)}">${escHtml(c.city_name)} (${escHtml(c.city_code)})</option>`
                )).join('');
                if (prevModal && activeCities.some((c) => c.city_code === prevModal)) {
                    modalCity.value = prevModal;
                }
            }
        }

        async function loadOperatingCities() {
            const body = document.getElementById('ops-city-table-body');
            try {
                if (body && !OPERATING_CITIES_LOADED) {
                    body.innerHTML = '<tr><td colspan="9" class="p-5 text-center text-slate-400">Loading operating cities...</td></tr>';
                }
                const headers = {};
                if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/admin/operating-cities', { credentials: 'same-origin', headers: headers });
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Unable to load operating-city directory.');
                OPERATING_CITY_REGIONS = data.supported_regions || [];
                OPERATING_CITIES_LIST = Array.isArray(data.cities) ? data.cities : [];
                OPERATING_CITIES_LOADED = true;

                const stateSelect = document.getElementById('ops-city-state');
                if (stateSelect && stateSelect.options.length <= 1) {
                    stateSelect.innerHTML = '<option value="">Select State / UT</option>' + OPERATING_CITY_REGIONS.map(function(region) {
                        return '<option value="' + escHtml(region.state_code) + '">' + escHtml(region.state_name) + ' (' + escHtml(region.state_code) + ')</option>';
                    }).join('');
                }
                populateOperatingCitySelectors();
                updateTariffCityScopeStatus();

                const summaryEl = document.getElementById('ops-city-summary');
                if (summaryEl) {
                    const readyCount = OPERATING_CITIES_LIST.filter((c) => c.booking_ready).length;
                    summaryEl.textContent = OPERATING_CITIES_LIST.length + ' registered (' + readyCount + ' ready) / ' + OPERATING_CITY_REGIONS.length + ' States & UTs';
                }

                if (!body) return;
                body.innerHTML = '';
                if (!OPERATING_CITIES_LIST.length) {
                    body.innerHTML = '<tr><td colspan="9" class="p-5 text-center text-slate-500">No operating cities registered.</td></tr>';
                    return;
                }

                OPERATING_CITIES_LIST.forEach((city) => {
                    const tr = document.createElement('tr');
                    tr.className = 'hover:bg-surface/40';
                    const reasons = Array.isArray(city.not_ready_reasons) ? city.not_ready_reasons : [];
                    const readinessHtml = city.booking_ready
                        ? '<span class="px-2 py-0.5 rounded bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">READY</span>'
                        : '<div class="space-y-1"><span class="px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 font-mono text-[10px] font-bold">NOT READY</span>' +
                          (reasons.length ? '<div class="text-[10px] text-amber-200/80">' + reasons.map((r) => escHtml(r)).join('<br>') + '</div>' : '') + '</div>';
                    const catalogBadge = city.catalog_active
                        ? '<span class="text-[10px] text-emerald-400 font-mono">ACTIVE</span>'
                        : '<span class="text-[10px] text-slate-500 font-mono">INACTIVE</span>';

                    tr.innerHTML = `
                        <td class="p-3">
                            <div class="font-semibold text-white">${escHtml(city.city_name || '')}</div>
                            <div class="text-[10px] font-mono text-slate-400">${escHtml(city.timezone || 'Asia/Kolkata')} · ${catalogBadge}</div>
                        </td>
                        <td class="p-3">
                            <div class="font-semibold text-slate-200">${escHtml(city.district_name || "Not mapped")}</div>
                            <div class="text-[10px] font-mono text-slate-500">${escHtml(city.district_code || "")}</div>
                        </td>
                        <td class="p-3">${escHtml(city.state_name || 'Multi-region / legacy')}${city.state_code ? ' <span class="text-[10px] font-mono text-slate-400">(' + escHtml(city.state_code) + ')</span>' : ''}</td>
                        <td class="p-3 font-mono text-cyan-glow">${escHtml(city.city_code || '')}</td>
                        <td class="p-3 font-mono">${Number(city.active_service_area_count || 0)}</td>
                        <td class="p-3 font-mono">${Number(city.active_fare_rule_count || 0)}</td>
                        <td class="p-3 font-mono">${Number(city.active_vehicle_category_count || 0)} / ${Number(city.total_active_vehicle_category_count ?? city.active_vehicle_category_count ?? 0)}</td>
                        <td class="p-3">${readinessHtml}</td>
                        <td class="p-3 text-right whitespace-nowrap space-x-1">
                            <button type="button" data-city-edit="${escHtml(city.id)}" class="px-2.5 py-1 rounded-lg bg-surface hover:bg-card border border-border text-[11px] text-slate-200 font-semibold">Edit</button>
                            <button type="button" data-city-areas="${escHtml(city.city_code || '')}" class="px-2.5 py-1 rounded-lg bg-surface hover:bg-card border border-border text-[11px] text-cyan-glow font-semibold">Manage Service Areas</button>
                            <button type="button" data-city-tariffs="${escHtml(city.city_code || '')}" class="px-2.5 py-1 rounded-lg bg-cyan-dim hover:bg-cyan-glow/20 border border-cyan-glow/30 text-[11px] text-cyan-glow font-semibold">Manage Tariffs</button>
                        </td>
                    `;
                    tr.querySelector('[data-city-edit]')?.addEventListener('click', () => openEditOperatingCityModal(city.id));
                    tr.querySelector('[data-city-areas]')?.addEventListener('click', () => manageCityServiceAreas(city.city_code));
                    tr.querySelector('[data-city-tariffs]')?.addEventListener('click', () => manageCityTariffs(city.city_code));
                    body.appendChild(tr);
                });
            } catch (error) {
                if (body) {
                    body.innerHTML = '<tr><td colspan="9" class="p-5 text-center text-rose-400">' + escHtml(error.message || 'Directory request failed') + '</td></tr>';
                }
            }
        }

        function openEditOperatingCityModal(cityId) {
            const city = OPERATING_CITIES_LIST.find((c) => c.id === cityId);
            if (!city) return;
            ACTIVE_EDIT_OPERATING_CITY_ID = city.id;
            document.getElementById('opcity-edit-code').textContent = city.city_code || '';
            document.getElementById('opcity-edit-name').value = city.city_name || '';
            document.getElementById('opcity-edit-district-code').value = city.district_code || '';
            document.getElementById('opcity-edit-district-name').value = city.district_name || '';
            document.getElementById('opcity-edit-timezone').value = city.timezone || 'Asia/Kolkata';
            document.getElementById('opcity-edit-active').checked = Boolean(city.catalog_active);
            const stateSelect = document.getElementById('opcity-edit-state');
            if (stateSelect) {
                stateSelect.innerHTML = OPERATING_CITY_REGIONS.map((region) => (
                    `<option value="${escHtml(region.state_code)}">${escHtml(region.state_name)} (${escHtml(region.state_code)})</option>`
                )).join('');
                if (city.state_code) stateSelect.value = city.state_code;
            }
            const errBox = document.getElementById('opcity-edit-error');
            if (errBox) {
                errBox.classList.add('hidden');
                errBox.textContent = '';
            }
            document.getElementById('modal-operating-city-edit').classList.remove('hidden');
            if (window.lucide) lucide.createIcons();
        }

        function closeEditOperatingCityModal() {
            document.getElementById('modal-operating-city-edit').classList.add('hidden');
            ACTIVE_EDIT_OPERATING_CITY_ID = null;
        }

        async function submitEditOperatingCity() {
            if (!ACTIVE_EDIT_OPERATING_CITY_ID) return;
            const cityName = document.getElementById('opcity-edit-name').value.trim();
            const districtCode = document.getElementById('opcity-edit-district-code').value.trim().toUpperCase();
            const districtName = document.getElementById('opcity-edit-district-name').value.trim();
            const stateCode = document.getElementById('opcity-edit-state').value;
            const tz = document.getElementById('opcity-edit-timezone').value.trim();
            const isActive = Boolean(document.getElementById('opcity-edit-active').checked);
            const errBox = document.getElementById('opcity-edit-error');
            if (cityName.length < 2 || !stateCode || !tz || Boolean(districtCode) !== Boolean(districtName)) {
                if (errBox) {
                    errBox.textContent = 'City, State / UT, timezone are required. District code and name must both be supplied or both left blank.';
                    errBox.classList.remove('hidden');
                }
                return;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
                const response = await fetch(`/api/v1/admin/operating-cities/${encodeURIComponent(ACTIVE_EDIT_OPERATING_CITY_ID)}`, {
                    method: 'PATCH',
                    credentials: 'same-origin',
                    headers,
                    body: JSON.stringify({
                        city_name: cityName,
                        district_code: districtCode || null,
                        district_name: districtName || null,
                        state_code: stateCode,
                        timezone: tz,
                        is_active: isActive,
                    })
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) {
                    if (errBox) {
                        errBox.textContent = data.detail || 'Unable to update operating city.';
                        errBox.classList.remove('hidden');
                    }
                    showToast(data.detail || 'Unable to update operating city.', 'error');
                    return;
                }
                closeEditOperatingCityModal();
                showToast(`Updated operating city ${data.city_name} (${data.city_code}).`);
                await loadOperatingCities();
            } catch (e) {
                showToast('Network error while updating operating city.', 'error');
            }
        }

        async function manageCityServiceAreas(cityCode) {
            const cleanCode = String(cityCode || '').trim().toUpperCase();
            GEO_CITY_FILTER = cleanCode;
            resetGeofenceEditor();
            await ensureOperatingCitiesLoaded();
            document.getElementById('geo-type').value = 'SERVICE_AREA';
            populateOperatingCitySelectors();
            const cityEl = document.getElementById('geo-city-code');
            if (cityEl && cleanCode) cityEl.value = cleanCode;
            onGeoTypeChange();
            updateGeofenceScopeBanner();
            switchTab('geofences');
            const city = OPERATING_CITIES_LIST.find((c) => c.city_code === cleanCode);
            if (city && !city.catalog_active) {
                showToast(`${cleanCode} is currently inactive in the directory. Activate the city before creating an operational SERVICE_AREA.`, 'error');
            }
        }

        function manageCityTariffs(cityCode) {
            const cleanCode = String(cityCode || '').trim().toUpperCase();
            TARIFF_CITY_FILTER = cleanCode;
            switchTab('tariffs');
        }

        function clearGeofenceCityFilter() {
            GEO_CITY_FILTER = '';
            updateGeofenceScopeBanner();
            renderGeofencesTable();
        }

        function updateGeofenceScopeBanner() {
            const banner = document.getElementById('geo-city-scope-banner');
            const label = document.getElementById('geo-city-scope-label');
            if (!banner || !label) return;
            if (GEO_CITY_FILTER) {
                label.textContent = `City Filter: ${GEO_CITY_FILTER}`;
                banner.classList.remove('hidden');
                banner.classList.add('flex');
            } else {
                banner.classList.add('hidden');
                banner.classList.remove('flex');
            }
        }

        async function createOperatingCity() {
            const cityCode = document.getElementById('ops-city-code').value.trim().toUpperCase();
            const cityName = document.getElementById('ops-city-name').value.trim();
            const districtCode = document.getElementById('ops-city-district-code').value.trim().toUpperCase();
            const districtName = document.getElementById('ops-city-district-name').value.trim();
            const stateCode = document.getElementById('ops-city-state').value;
            if (!cityCode || !cityName || !stateCode || Boolean(districtCode) !== Boolean(districtName)) {
                showToast('City code, city name, State / UT are required. District code and name must both be supplied or both left blank.', 'error');
                return;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers.Authorization = 'Bearer ' + STATE.adminToken;
                const response = await fetch('/api/v1/admin/operating-cities', {
                    method: 'POST', headers: headers,
                    body: JSON.stringify({
                        city_code: cityCode, city_name: cityName,
                        district_code: districtCode || null, district_name: districtName || null,
                        state_code: stateCode, timezone: 'Asia/Kolkata'
                    })
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'City registration failed.');
                document.getElementById('ops-city-code').value = '';
                document.getElementById('ops-city-name').value = '';
                document.getElementById('ops-city-district-code').value = '';
                document.getElementById('ops-city-district-name').value = '';
                document.getElementById('ops-city-state').value = '';
                showToast(data.city_name + ' added to India operating directory. Bookings remain disabled until service area and fares are configured.');
                await loadOperatingCities();
            } catch (error) {
                showToast(error.message || 'City registration failed.', 'error');
            }
        }


        function onGeoTypeChange() {
            populateOperatingCitySelectors();
        }

        function onGeoCoordsInput() {
            hideGeofenceOverlapPreview();
        }

        function hideGeofenceOverlapPreview() {
            const box = document.getElementById('geo-overlap-preview');
            if (box) {
                box.classList.add('hidden');
                box.textContent = '';
            }
        }

        function _parseAndValidateGeoCoords(coordsText, zoneType) {
            if (!coordsText) {
                throw new Error('Administrator-supplied polygon coordinates JSON is required.');
            }
            let coords;
            try {
                coords = JSON.parse(coordsText);
            } catch (e) {
                throw new Error('Invalid JSON coordinate format. Use [{"lat": ..., "lng": ...}, ...]');
            }
            if (coords && typeof coords === 'object' && !Array.isArray(coords)) {
                if (!['Polygon', 'MultiPolygon'].includes(coords.type) || !Array.isArray(coords.coordinates)) {
                    throw new Error('GeoJSON boundary must be a Polygon or MultiPolygon geometry.');
                }
                // The backend performs authoritative ring, vertex-limit, and
                // topology checks. Keep the complete GeoJSON geometry intact.
                return coords;
            }
            if (!Array.isArray(coords) || coords.length < 3 || coords.length > 10000) {
                throw new Error('A boundary requires 3 to 10000 valid coordinate vertices.');
            }
            const normalized = [];
            const distinct = new Set();
            for (const pt of coords) {
                if (!pt || typeof pt !== 'object') {
                    throw new Error('Each vertex must be a {"lat": number, "lng": number} object.');
                }
                const lat = Number(pt.lat);
                const lng = Number(pt.lng);
                if (!Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) {
                    throw new Error('All polygon coordinates must have finite lat in [-90, 90] and lng in [-180, 180].');
                }
                distinct.add(`${lat}:${lng}`);
                normalized.push({ lat, lng });
            }
            if (distinct.size < 3) {
                throw new Error('Boundary requires at least 3 distinct coordinate points.');
            }
            let area2 = 0;
            for (let i = 0; i < normalized.length; i += 1) {
                const a = normalized[i];
                const b = normalized[(i + 1) % normalized.length];
                area2 += (a.lng * b.lat) - (b.lng * a.lat);
            }
            if (Math.abs(area2) <= 1e-12) {
                throw new Error('Boundary polygon vertices cannot be collinear.');
            }
            return normalized;
        }


        async function previewGeofenceBoundary() {
            const zoneType = document.getElementById('geo-type').value;
            const coordsText = document.getElementById('geo-coords').value.trim();
            const box = document.getElementById('geo-overlap-preview');
            let coords;
            try {
                coords = _parseAndValidateGeoCoords(coordsText, zoneType);
            } catch (err) {
                showToast(err.message, 'error');
                if (box) {
                    box.className = 'p-2.5 rounded-xl border border-rose-500/30 bg-rose-500/10 text-rose-300 text-xs font-mono';
                    box.textContent = err.message;
                }
                return null;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/geofences/preview', {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers,
                    body: JSON.stringify({
                        coordinates: coords,
                        zone_id: ACTIVE_EDIT_GEOFENCE_ID || null
                    })
                });
                const payload = await res.json().catch(() => ({}));
                if (!res.ok) {
                    const msg = payload.detail || 'Overlap preview failed (fail-closed validation).';
                    showToast(msg, 'error');
                    if (box) {
                        box.className = 'p-2.5 rounded-xl border border-rose-500/30 bg-rose-500/10 text-rose-300 text-xs font-mono';
                        box.textContent = msg;
                    }
                    return null;
                }
                const warnings = Array.isArray(payload.overlap_warnings) ? payload.overlap_warnings : [];
                if (box) {
                    if (warnings.length === 0) {
                        box.className = 'p-2.5 rounded-xl border border-emerald-glow/30 bg-emerald-dim text-emerald-glow text-xs font-mono';
                        box.textContent = 'Preview OK: No overlaps with existing active geofence zones.';
                    } else {
                        const hasServiceAreaOverlap = warnings.some((w) => String(w.zone_type || '').toUpperCase() === 'SERVICE_AREA');
                        box.className = 'p-2.5 rounded-xl border border-amber-500/40 bg-amber-500/10 text-amber-300 text-xs font-mono';
                        box.textContent = `Overlap warnings (${warnings.length}): ` +
                            warnings.map((w) => `${w.name} (${w.zone_type})`).join(', ') +
                            (hasServiceAreaOverlap && zoneType === 'SERVICE_AREA' ? ' — Overlapping SERVICE_AREA zones are blocked on save.' : '');
                    }
                }
                return warnings;
            } catch (e) {
                showToast('Network error during geofence overlap preview', 'error');
                return null;
            }
        }

        function resetGeofenceEditor() {
            ACTIVE_EDIT_GEOFENCE_ID = null;
            ACTIVE_EDIT_GEOFENCE_IS_ACTIVE = false;
            const titleEl = document.getElementById('geo-editor-title');
            if (titleEl) {
                titleEl.innerHTML = '<i data-lucide="shield-check" class="w-4 h-4 text-cyan-glow"></i> Create High-Precision Geofence Zone';
            }
            const submitBtn = document.getElementById('geo-submit-btn');
            if (submitBtn) submitBtn.textContent = 'Deploy Geofence Polygon';
            document.getElementById('geo-cancel-edit-btn')?.classList.add('hidden');
            document.getElementById('geo-name').value = '';
            document.getElementById('geo-coords').value = '';
            document.getElementById('geo-surge').value = '1.0';
            if (document.getElementById('geo-max-distance')) document.getElementById('geo-max-distance').value = '50';
            if (document.getElementById('geo-outside-policy')) document.getElementById('geo-outside-policy').value = 'DENY';
            if (document.getElementById('geo-allow-cross')) document.getElementById('geo-allow-cross').checked = true;
            if (document.getElementById('geo-allow-city')) document.getElementById('geo-allow-city').checked = true;
            if (document.getElementById('geo-allow-state')) document.getElementById('geo-allow-state').checked = false;
            if (!GEO_CITY_FILTER) {
                document.getElementById('geo-city-code').value = '';
            }
            hideGeofenceOverlapPreview();
            onGeoTypeChange();
        }

        async function loadAndEditGeofenceZone(zoneId) {
            const headers = {};
            if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
            try {
                const response = await fetch('/api/v1/admin/geofences/' + encodeURIComponent(zoneId), { headers });
                const payload = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(payload.detail || 'Could not load district geometry.');
                editGeofenceZone(payload);
            } catch (error) {
                showToast(error.message || 'Unable to load geofence geometry', 'error');
            }
        }

        function editGeofenceZone(zone) {
            if (!zone) return;
            ACTIVE_EDIT_GEOFENCE_ID = zone.id;
            ACTIVE_EDIT_GEOFENCE_IS_ACTIVE = zone.is_active !== false;
            const titleEl = document.getElementById('geo-editor-title');
            if (titleEl) {
                titleEl.innerHTML = `<i data-lucide="shield-check" class="w-4 h-4 text-cyan-glow"></i> Edit Geofence: ${escHtml(zone.name || '')}`;
            }
            const submitBtn = document.getElementById('geo-submit-btn');
            if (submitBtn) submitBtn.textContent = 'Save Geofence Changes';
            document.getElementById('geo-cancel-edit-btn')?.classList.remove('hidden');
            document.getElementById('geo-name').value = zone.name || '';
            document.getElementById('geo-type').value = zone.zone_type || 'SERVICE_AREA';
            onGeoTypeChange();
            const citySelect = document.getElementById('geo-city-code');
            if (citySelect) citySelect.value = zone.city_code || '';
            document.getElementById('geo-surge').value = String(zone.surge_multiplier ?? 1.0);
            if (document.getElementById('geo-max-distance')) document.getElementById('geo-max-distance').value = String(zone.max_trip_distance_km ?? 50);
            if (document.getElementById('geo-outside-policy')) document.getElementById('geo-outside-policy').value = zone.outside_destination_policy || 'DENY';
            if (document.getElementById('geo-allow-cross')) document.getElementById('geo-allow-cross').checked = zone.allow_cross_area_trips !== false;
            if (document.getElementById('geo-allow-city')) document.getElementById('geo-allow-city').checked = zone.allow_inter_city_trips !== false;
            if (document.getElementById('geo-allow-state')) document.getElementById('geo-allow-state').checked = Boolean(zone.allow_inter_state_trips);
            const coordsObj = typeof zone.coordinates === 'string' ? JSON.parse(zone.coordinates) : (zone.coordinates || []);
            document.getElementById('geo-coords').value = JSON.stringify(coordsObj, null, 2);
            hideGeofenceOverlapPreview();
            document.getElementById('geo-name')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }

        let _indiaDistrictStatusPollJobId = null;
        let _indiaDistrictStatusPollPromise = null;
        let _indiaDistrictStatusRestorePromise = null;

        function renderIndiaDistrictImportStatus(state) {
            const statusEl = document.getElementById('india-districts-import-status');
            if (!statusEl || !state) return;

            const jobId = state.job_id || 'unknown';
            const status = String(state.status || 'UNKNOWN').toUpperCase();
            if (status === 'PROCESSING') {
                statusEl.textContent = 'Import job ' + jobId + ' is processing (attempt ' + (state.attempts || 0) + '). Existing booking areas and fares remain protected.';
            } else if (status === 'QUEUED') {
                statusEl.textContent = 'Import job ' + jobId + ' is queued and will resume automatically if the service restarts.';
            } else if (status === 'FAILED') {
                statusEl.textContent = state.error || ('District import failed. Job ID: ' + jobId);
            } else if (status === 'COMPLETED') {
                const payload = state.result || {};
                statusEl.textContent = payload.status === 'ALREADY_IMPORTED'
                    ? 'This exact district dataset was already imported; no records were changed.'
                    : 'Imported ' + (payload.districts_imported ?? '—') + ' districts across ' + (payload.states_and_union_territories ?? '—') + ' States/UTs; activated ' + (payload.service_areas_activated ?? '—') + ' booking areas and created ' + (payload.default_district_fare_rules_created ?? '—') + ' district/category tariff rows.';
            } else {
                statusEl.textContent = 'Import job ' + jobId + ': ' + status + '.';
            }
        }

        async function pollIndiaDistrictImportJob(job) {
            const jobId = job?.job_id;
            const statusUrl = job?.status_url;
            if (!jobId || !statusUrl) throw new Error('District import status reference is incomplete.');

            if (_indiaDistrictStatusPollPromise && _indiaDistrictStatusPollJobId === jobId) {
                return _indiaDistrictStatusPollPromise;
            }

            const pollPromise = (async () => {
                for (let attempt = 0; attempt < 360; attempt++) {
                    await new Promise(resolve => setTimeout(resolve, 5000));
                    const poll = await fetch(statusUrl, { cache: 'no-store' });
                    const state = await poll.json().catch(() => ({}));
                    if (!poll.ok) {
                        throw new Error(state.detail || ('Could not read import status (HTTP ' + poll.status + '). Job ID: ' + jobId));
                    }
                    renderIndiaDistrictImportStatus(state);
                    if (['COMPLETED', 'FAILED'].includes(String(state.status || '').toUpperCase())) return state;
                }
                throw new Error('Import is still running. Job ID: ' + jobId + '. Reopen this panel and refresh the import status before submitting another file.');
            })();

            _indiaDistrictStatusPollJobId = jobId;
            _indiaDistrictStatusPollPromise = pollPromise;
            try {
                return await pollPromise;
            } finally {
                if (_indiaDistrictStatusPollJobId === jobId) {
                    _indiaDistrictStatusPollJobId = null;
                    _indiaDistrictStatusPollPromise = null;
                }
            }
        }

        async function restoreLatestIndiaDistrictImportStatus() {
            if (!STATE.adminToken) return;
            if (_indiaDistrictStatusRestorePromise) return _indiaDistrictStatusRestorePromise;

            _indiaDistrictStatusRestorePromise = (async () => {
                const statusEl = document.getElementById('india-districts-import-status');
                if (!statusEl) return;
                try {
                    statusEl.textContent = 'Restoring latest district import status...';
                    const headers = {};
                    if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                    const body = await fetchAdminJsonWithRetry(
                        '/api/v1/admin/geofences/import/india-districts/latest',
                        { headers, cache: 'no-store' },
                        { timeoutMs: 10000, maxAttempts: 2, retryDelayMs: 500 }
                    );
                    const job = body.job;
                    if (!job) {
                        statusEl.textContent = 'No district import job was found for this administrator. Existing active booking areas remain unchanged.';
                        return;
                    }

                    renderIndiaDistrictImportStatus(job);
                    const state = String(job.status || '').toUpperCase();
                    if (state === 'QUEUED' || state === 'PROCESSING') {
                        const finalState = await pollIndiaDistrictImportJob(job);
                        if (finalState?.status === 'COMPLETED') {
                            await loadGeofencesData();
                            await loadOperatingCities();
                            await loadFareWorkflowRules();
                        }
                    }
                } catch (error) {
                    statusEl.textContent = error.message || 'Unable to restore the latest district import status.';
                    console.warn('Unable to restore district import status:', error);
                }
            })();

            try {
                await _indiaDistrictStatusRestorePromise;
            } finally {
                _indiaDistrictStatusRestorePromise = null;
            }
        }

        async function importIndiaDistrictAreas() {
            const fileInput = document.getElementById('india-districts-file');
            const statusEl = document.getElementById('india-districts-import-status');
            const button = document.getElementById('india-districts-import-btn');
            const file = fileInput?.files?.[0];
            if (!file) {
                showToast('Select the India district GeoJSON.GZ file first.', 'error');
                return;
            }
            if (file.size > 60 * 1024 * 1024) {
                showToast('The compressed district file must be 60 MiB or smaller.', 'error');
                return;
            }
            const form = new FormData();
            form.append('file', file, file.name);
            const headers = {};
            if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
            if (button) button.disabled = true;
            if (statusEl) statusEl.textContent = 'Uploading ' + file.name + ' (' + (file.size / 1048576).toFixed(1) + ' MiB). The import will continue safely in the background.';
            try {
                const response = await fetch('/api/v1/admin/geofences/import/india-districts', {
                    method: 'POST', headers, body: form
                });
                const queued = await response.json().catch(() => ({}));
                if (!response.ok) {
                    if (response.status === 409 && queued.detail?.job_id && queued.detail?.status_url) {
                        queued.job_id = queued.detail.job_id;
                        queued.status_url = queued.detail.status_url;
                    } else {
                        const detail = typeof queued.detail === 'string' ? queued.detail : (queued.detail?.message || 'District import request failed.');
                        throw new Error(detail + ' (HTTP ' + response.status + ').');
                    }
                }
                if (statusEl) statusEl.textContent = 'Import job ' + queued.job_id + ' accepted or already active. Checking durable job status…';
                const finalState = await pollIndiaDistrictImportJob(queued);
                if (finalState.status === 'FAILED') throw new Error(finalState.error || ('District import failed. Job ID: ' + queued.job_id));
                const payload = finalState.result || {};
                if (statusEl) {
                    statusEl.textContent = payload.status === 'ALREADY_IMPORTED'
                        ? 'This exact district dataset was already imported; no records were changed.'
                        : 'Imported ' + payload.districts_imported + ' districts across ' + payload.states_and_union_territories + ' States/UTs; activated ' + payload.service_areas_activated + ' booking areas and created ' + payload.default_district_fare_rules_created + ' district/category tariff rows. Starting tariffs: ' + Object.entries(payload.starting_tariffs || {}).map(([code, rate]) => code + ' ₹' + rate.base_fare_rupees + ' base, ₹' + rate.per_km_rupees + '/km, ₹' + rate.per_minute_rupees + '/min, minimum ₹' + rate.minimum_fare_rupees).join(' | ');
                }
                showToast(payload.status === 'ALREADY_IMPORTED' ? 'District dataset already imported' : 'India district booking areas imported');
                await loadGeofencesData();
                await loadOperatingCities();
                await loadFareWorkflowRules();
                if (fileInput) fileInput.value = '';
            } catch (error) {
                if (statusEl) statusEl.textContent = error.message || 'District import failed. Check the job status before retrying.';
                showToast(error.message || 'District import failed', 'error');
            } finally {
                if (button) button.disabled = false;
            }
        }

        async function loadGeofencesData() {
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/geofences', { headers });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    showToast(err.detail || 'Failed to load geofences', 'error');
                    return;
                }
                STATE.geofences = await res.json();
                const fareAreaSelect = document.getElementById('fare-draft-area');
                if (fareAreaSelect) fareAreaSelect.dataset.loaded = 'false';
                renderGeofencesTable();
                renderGeofencePolygons();
                updateSurgeZoneDropdown();
                loadCorridorsAndCoverageMonitor();
                loadDriverAreaRequests();
            } catch (err) {
                console.error('Error loading geofences:', err);
                showToast('Network error loading geofences', 'error');
            }
        }

        function updateSurgeZoneDropdown() {
            const select = document.getElementById('surge-zone-select');
            if (!select) return;
            select.innerHTML = '<option value="">All City Corridors (Citywide)</option>';
            const serviceAreaSelect = document.getElementById('service-area-driver-zone');
            if (serviceAreaSelect) {
                serviceAreaSelect.innerHTML = '<option value="">Select active service area</option>';
                (STATE.geofences || []).filter(z => z.zone_type === 'SERVICE_AREA' && z.is_active && String(z.workflow_status || '').toUpperCase() === 'ACTIVE').forEach(z => {
                    const serviceOption = document.createElement('option');
                    serviceOption.value = z.id;
                    serviceOption.innerText = `${z.name} (${z.city_code || 'No city code'})`;
                    serviceAreaSelect.appendChild(serviceOption);
                });
            }
            (STATE.geofences || []).forEach(z => {
                const opt = document.createElement('option');
                opt.value = z.id;
                opt.innerText = `${z.name} (${z.zone_type})`;
                select.appendChild(opt);
            });
        }

        async function assignDriverToServiceArea() {
            const driverId = document.getElementById('service-area-driver-id').value.trim();
            const zoneId = document.getElementById('service-area-driver-zone').value;
            if (!driverId || !zoneId) {
                showToast('Enter a driver profile ID and select a service area', 'error');
                return;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/drivers/${encodeURIComponent(driverId)}/service-areas/${encodeURIComponent(zoneId)}`, {
                    method: 'PUT', headers
                });
                if (!res.ok) {
                    const err = await res.json();
                    showToast(err.detail || 'Driver assignment failed', 'error');
                    return;
                }
                showToast('Driver assigned to service area');
            } catch (err) {
                showToast('Network error while assigning driver', 'error');
            }
        }

        async function revokeDriverFromServiceArea() {
            const driverId = document.getElementById('service-area-driver-id').value.trim();
            const zoneId = document.getElementById('service-area-driver-zone').value;
            if (!driverId || !zoneId) {
                showToast('Enter a driver profile ID and select a service area', 'error');
                return;
            }
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/drivers/${encodeURIComponent(driverId)}/service-areas/${encodeURIComponent(zoneId)}`, {
                    method: 'DELETE', headers
                });
                if (!res.ok) {
                    const err = await res.json();
                    showToast(err.detail || 'Driver revocation failed', 'error');
                    return;
                }
                showToast('Driver service-area assignment revoked');
                await loadDriverServiceAreas();
            } catch (err) {
                showToast('Network error while revoking driver assignment', 'error');
            }
        }

        async function loadDriverServiceAreas() {
            const driverId = document.getElementById('service-area-driver-id').value.trim();
            const target = document.getElementById('service-area-driver-assignments');
            if (!driverId) {
                showToast('Enter a driver profile ID', 'error');
                return;
            }
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/drivers/${encodeURIComponent(driverId)}/service-areas`, { headers });
                if (!res.ok) {
                    const err = await res.json();
                    showToast(err.detail || 'Could not load assignments', 'error');
                    return;
                }
                const rows = await res.json();
                target.textContent = rows.length ? rows.map(item => `${item.name} (${item.city_code}) — ${item.is_active ? 'ACTIVE' : 'REVOKED'}`).join(' | ') : 'No service-area assignments';
            } catch (err) {
                showToast('Network error while loading driver assignments', 'error');
            }
        }


        async function loadDriverAreaRequests() {
            const tbody = document.getElementById('driver-area-requests-body');
            if (!tbody) return;
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const response = await fetch('/api/v1/admin/service-area-requests?status=PENDING', { headers });
                if (!response.ok) throw new Error('Could not load locality requests');
                const requests = await response.json();
                tbody.replaceChildren();
                if (!requests.length) {
                    const row = document.createElement('tr');
                    const cell = document.createElement('td');
                    cell.colSpan = 5;
                    cell.className = 'py-5 text-center text-slate-500';
                    cell.textContent = 'No pending locality requests.';
                    row.appendChild(cell);
                    tbody.appendChild(row);
                    return;
                }
                requests.forEach(request => {
                    const row = document.createElement('tr');
                    const driverCell = document.createElement('td');
                    driverCell.className = 'py-3 px-3';
                    driverCell.textContent = `${request.driver_name || 'Driver'} · ${request.driver_phone || ''} · ${request.driver_approval_status || 'UNKNOWN'}`;
                    const localityCell = document.createElement('td');
                    localityCell.className = 'py-3 px-3';
                    localityCell.textContent = `${request.locality_name}, ${request.district_name}, ${request.state_name}${request.postal_code ? ' - ' + request.postal_code : ''}`;
                    const coordinatesCell = document.createElement('td');
                    coordinatesCell.className = 'py-3 px-3 font-mono';
                    coordinatesCell.textContent = `${Number(request.latitude).toFixed(5)}, ${Number(request.longitude).toFixed(5)}`;
                    const areaCell = document.createElement('td');
                    areaCell.className = 'py-3 px-3';
                    const areaSelect = document.createElement('select');
                    areaSelect.className = 'bg-card border border-border rounded-lg px-2 py-1 text-xs text-white max-w-56';
                    const placeholder = document.createElement('option');
                    placeholder.value = '';
                    placeholder.textContent = 'Select active SERVICE_AREA';
                    areaSelect.appendChild(placeholder);
                    (STATE.geofences || []).filter(zone => zone.zone_type === 'SERVICE_AREA' && zone.is_active && String(zone.workflow_status || '').toUpperCase() === 'ACTIVE' && zone.city_code).forEach(zone => {
                        const option = document.createElement('option');
                        option.value = zone.id;
                        option.textContent = `${zone.name} · ${zone.city_code}`;
                        areaSelect.appendChild(option);
                    });
                    areaCell.appendChild(areaSelect);
                    const actionCell = document.createElement('td');
                    actionCell.className = 'py-3 px-3 whitespace-nowrap';
                    const approve = document.createElement('button');
                    approve.className = 'px-2 py-1 rounded bg-emerald-500/15 text-emerald-300 font-bold mr-2';
                    approve.textContent = 'Approve';
                    approve.disabled = areaSelect.options.length < 2 || request.driver_approval_status !== 'APPROVED';
                    approve.title = approve.disabled ? 'An approved driver and active service-area polygon are required' : 'Assign driver to selected area';
                    approve.onclick = () => approveDriverAreaRequest(request.request_id, areaSelect.value);
                    const reject = document.createElement('button');
                    reject.className = 'px-2 py-1 rounded bg-rose-500/15 text-rose-300 font-bold';
                    reject.textContent = 'Reject';
                    reject.onclick = () => rejectDriverAreaRequest(request.request_id);
                    actionCell.append(approve, reject);
                    row.append(driverCell, localityCell, coordinatesCell, areaCell, actionCell);
                    tbody.appendChild(row);
                });
            } catch (error) {
                console.error('Locality request load failed:', error);
                showToast(error.message || 'Could not load locality requests', 'error');
            }
        }

        async function approveDriverAreaRequest(requestId, serviceAreaId) {
            if (!serviceAreaId) {
                showToast('Select an active service area first', 'error');
                return;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const response = await fetch(`/api/v1/admin/service-area-requests/${encodeURIComponent(requestId)}/approve`, {
                    method: 'POST', headers, body: JSON.stringify({ service_area_id: serviceAreaId })
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) {
                    showToast(result.detail || 'Locality request approval failed', 'error');
                    return;
                }
                showToast('Driver assigned to the verified service area');
                await loadDriverAreaRequests();
            } catch (error) {
                showToast('Network error while approving locality request', 'error');
            }
        }

        async function rejectDriverAreaRequest(requestId) {
            const reason = prompt('Enter a reason for rejecting this locality request (minimum 8 characters):');
            if (!reason || reason.trim().length < 8) return;
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const response = await fetch(`/api/v1/admin/service-area-requests/${encodeURIComponent(requestId)}/reject`, {
                    method: 'POST', headers, body: JSON.stringify({ reason: reason.trim() })
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok) {
                    showToast(result.detail || 'Locality request rejection failed', 'error');
                    return;
                }
                showToast('Locality request rejected');
                await loadDriverAreaRequests();
            } catch (error) {
                showToast('Network error while rejecting locality request', 'error');
            }
        }

        function renderGeofencesTable() {
            const tbody = document.getElementById('geofences-table-body');
            if (!tbody) return;
            const rawList = STATE.geofences || [];
            const list = GEO_CITY_FILTER
                ? rawList.filter((z) => String(z.city_code || '').trim().toUpperCase() === GEO_CITY_FILTER)
                : rawList;
            tbody.innerHTML = '';
            if (list.length === 0) {
                const emptyText = GEO_CITY_FILTER
                    ? `No geofence boundaries configured for ${escHtml(GEO_CITY_FILTER)}. Enter administrator-supplied polygon coordinates above.`
                    : 'No geofence boundaries configured yet.';
                tbody.innerHTML = `<tr><td colspan="7" class="py-6 text-center text-slate-500 font-mono">${emptyText}</td></tr>`;
                return;
            }
            list.forEach(z => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                let coordsCount = 'On demand';
                try {
                    const geometry = _extractZoneGeometry(z);
                    if (geometry) coordsCount = _countGeometryVertices(geometry.coordinates);
                } catch (e) { }

                const safeZoneName = escHtml(z.name || '');
                const safeZoneId = escHtml(String(z.id || '').slice(0, 8));
                const safeZoneType = escHtml(z.zone_type || '');
                const safeCityCode = escHtml(z.city_code || '—');
                const workflowStatus = String(z.workflow_status || (z.is_active ? 'ACTIVE' : 'DRAFT')).toUpperCase();
                const toggleBtn = z.zone_type === 'SERVICE_AREA'
                    ? (workflowStatus === 'DRAFT'
                        ? '<button type="button" data-submit-zone-id="' + escHtml(z.id || '') + '" class="px-2.5 py-1 rounded-lg bg-cyan-dim text-cyan-glow text-[11px] font-semibold mr-1.5">Submit for Review</button>'
                        : workflowStatus === 'IN_REVIEW'
                            ? '<button type="button" data-approve-zone-id="' + escHtml(z.id || '') + '" class="px-2.5 py-1 rounded-lg bg-amber-dim text-amber-glow text-[11px] font-semibold mr-1.5">Approve</button>'
                            : workflowStatus === 'APPROVED'
                                ? '<button type="button" data-activate-zone-id="' + escHtml(z.id || '') + '" class="px-2.5 py-1 rounded-lg bg-emerald-dim text-emerald-glow text-[11px] font-semibold mr-1.5">Activate</button>'
                                : workflowStatus === 'ACTIVE'
                                    ? '<button type="button" data-toggle-zone-id="' + escHtml(z.id || '') + '" class="px-2.5 py-1 rounded-lg bg-crimson-dim text-crimson-glow text-[11px] font-semibold mr-1.5">Deactivate</button>'
                                    : '')
                    : '';

                tr.innerHTML = `
                    <td class="py-3 px-4 font-semibold text-white flex items-center gap-2">
                        <i data-lucide="map-pin" class="w-4 h-4 text-cyan-glow"></i>
                        <div>
                            <div>${safeZoneName}</div>
                            <span class="text-[10px] text-slate-500 font-mono">#${safeZoneId}</span>
                        </div>
                    </td>
                    <td class="py-3 px-4 text-cyan-glow font-mono text-xs">${safeZoneType}</td>
                    <td class="py-3 px-4 font-mono text-xs text-slate-200">${safeCityCode}</td>
                    <td class="py-3 px-4 font-mono font-bold text-amber-glow">${(z.surge_multiplier || 1.0).toFixed(1)}x</td>
                    <td class="py-3 px-4 font-mono text-slate-300">${typeof coordsCount === "number" ? coordsCount + " Vertices" : coordsCount}</td>
                    <td class="py-3 px-4">
                        <span class="px-2 py-0.5 rounded-md ${z.is_active ? 'bg-emerald-dim text-emerald-glow' : 'bg-crimson-dim text-crimson-glow'} font-mono text-[10px] font-bold">
                            ${escHtml(workflowStatus)}
                        </span>
                    </td>
                    <td class="py-3 px-4 text-right whitespace-nowrap">
                        <button type="button" data-edit-zone-id="${escHtml(z.id || '')}" class="px-2.5 py-1 rounded-lg bg-surface hover:bg-card border border-border text-slate-200 hover:text-cyan-glow text-[11px] mr-1.5">
                            Edit
                        </button>
                        ${toggleBtn}
                        <button type="button" data-preview-zone-name="${safeZoneName}" class="px-2.5 py-1 rounded-lg bg-surface hover:bg-card border border-border text-slate-300 hover:text-cyan-glow text-[11px]">
                            View Map
                        </button>
                    </td>
                `;
                const editControl = tr.querySelector('[data-edit-zone-id]');
                if (editControl && z.zone_type === 'SERVICE_AREA' && workflowStatus !== 'DRAFT') {
                    editControl.disabled = true;
                    editControl.title = 'Only DRAFT service areas can be edited.';
                    editControl.classList.add('opacity-40', 'cursor-not-allowed');
                }
                if (editControl && !editControl.disabled) editControl.addEventListener('click', () => loadAndEditGeofenceZone(z.id));
                const toggleControl = tr.querySelector('[data-toggle-zone-id]');
                if (toggleControl) toggleControl.addEventListener('click', () => toggleServiceAreaStatus(z.id));
                tr.querySelector('[data-submit-zone-id]')?.addEventListener('click', () => submitServiceAreaForReview(z.id));
                tr.querySelector('[data-approve-zone-id]')?.addEventListener('click', () => approveServiceArea(z.id));
                tr.querySelector('[data-activate-zone-id]')?.addEventListener('click', () => activateServiceArea(z.id));
                const previewControl = tr.querySelector('[data-preview-zone-name]');
                if (previewControl) {
                    previewControl.addEventListener('click', async () => {
                        const headers = {};
                        if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                        try {
                            const response = await fetch('/api/v1/admin/geofences/' + encodeURIComponent(z.id), { headers });
                            const payload = await response.json().catch(() => ({}));
                            if (!response.ok) throw new Error(payload.detail || 'Could not load district geometry.');
                            focusGeofenceOnMap(payload);
                        } catch (error) {
                            showToast(error.message || 'Unable to load district map', 'error');
                        }
                    });
                }
                tbody.appendChild(tr);
            });
            lucide.createIcons();
        }

        async function toggleServiceAreaStatus(zoneId) {
            const zone = (STATE.geofences || []).find(item => item.id === zoneId);
            if (!zone || zone.zone_type !== 'SERVICE_AREA') return;
            if (!zone.is_active) {
                showToast('Service areas must pass Draft -> Review -> Approval before activation.', 'error');
                return;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                const options = zone.is_active
                    ? { method: 'DELETE', headers }
                    : { method: 'PUT', headers, body: JSON.stringify({
                        name: zone.name, zone_type: zone.zone_type, city_code: zone.city_code,
                        coordinates: zone.coordinates, surge_multiplier: zone.surge_multiplier || 1.0,
                        is_active: true
                    }) };
                const res = await fetch('/api/v1/admin/geofences/' + encodeURIComponent(zoneId), options);
                const payload = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showToast(payload.detail || 'Service-area update failed', 'error');
                    return;
                }
                const refreshed = await fetch('/api/v1/admin/geofences', { headers });
                if (!refreshed.ok) {
                    const refreshErr = await refreshed.json().catch(() => ({}));
                    showToast(refreshErr.detail || 'Service area updated, but refreshing list failed', 'error');
                    return;
                }
                STATE.geofences = await refreshed.json();
                renderGeofencesTable();
                renderGeofencePolygons();
                updateSurgeZoneDropdown();
                await loadOperatingCities();
                const updatedZone = (STATE.geofences || []).find(item => item.id === zoneId);
                const isNowActive = updatedZone ? Boolean(updatedZone.is_active) : Boolean(payload.is_active);
                showToast(isNowActive ? 'Service area activated' : 'Service area deactivated');
            } catch (err) {
                showToast('Network error while updating service area', 'error');
            }
        }
        async function refreshGeofenceWorkflowList() {
            const headers = {};
            if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
            const response = await fetch('/api/v1/admin/geofences', { headers });
            if (!response.ok) throw new Error('Could not refresh service-area list');
            STATE.geofences = await response.json();
            renderGeofencesTable();
            renderGeofencePolygons();
            updateSurgeZoneDropdown();
            loadDriverAreaRequests();
        }

        async function runGeofenceWorkflowAction(zoneId, action, body) {
            const headers = { 'Content-Type': 'application/json' };
            if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
            const response = await fetch('/api/v1/admin/geofences/' + encodeURIComponent(zoneId) + '/' + action, {
                method: 'POST', headers: headers, body: body ? JSON.stringify(body) : undefined
            });
            const payload = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(payload.detail || 'Service-area workflow action failed');
            await refreshGeofenceWorkflowList();
            return payload;
        }

        async function submitServiceAreaForReview(zoneId) {
            try {
                await runGeofenceWorkflowAction(zoneId, 'submit');
                showToast('Service-area draft submitted for independent review.');
            } catch (error) { showToast(error.message, 'error'); }
        }

        async function approveServiceArea(zoneId) {
            const reason = prompt('Enter the approval reason (minimum 10 characters):');
            if (!reason || reason.trim().length < 10) return;
            try {
                await runGeofenceWorkflowAction(zoneId, 'approve', { reason: reason.trim() });
                showToast('Service-area boundary approved. Activation is still a separate step.');
            } catch (error) { showToast(error.message, 'error'); }
        }

        async function activateServiceArea(zoneId) {
            if (!confirm('Activate this approved service-area boundary for live bookings and dispatch?')) return;
            try {
                await runGeofenceWorkflowAction(zoneId, 'activate');
                showToast('Approved service area activated.');
            } catch (error) { showToast(error.message, 'error'); }
        }

        async function submitCreateGeofence() {
            const name = document.getElementById('geo-name').value.trim();
            const zoneType = document.getElementById('geo-type').value;
            const surge = parseFloat(document.getElementById('geo-surge').value) || 1.0;
            const coordsText = document.getElementById('geo-coords').value.trim();
            const cityCode = (document.getElementById('geo-city-code').value || '').trim().toUpperCase() || null;

            if (!name) {
                showToast('Please enter a zone identifier name', 'error');
                return;
            }
            if (zoneType === 'SERVICE_AREA') {
                if (!cityCode) {
                    showToast('Select a registered active operating city before saving a SERVICE_AREA.', 'error');
                    return;
                }
                const dirCity = OPERATING_CITIES_LIST.find((c) => c.city_code === cityCode && c.catalog_active);
                if (!dirCity) {
                    showToast(`City '${cityCode}' must be registered and active in India Operations before configuring SERVICE_AREA.`, 'error');
                    return;
                }
            }
            let coords;
            try {
                coords = _parseAndValidateGeoCoords(coordsText, zoneType);
            } catch (err) {
                showToast(err.message, 'error');
                return;
            }

            const isEdit = Boolean(ACTIVE_EDIT_GEOFENCE_ID);
            const url = isEdit
                ? `/api/v1/admin/geofences/${encodeURIComponent(ACTIVE_EDIT_GEOFENCE_ID)}`
                : '/api/v1/admin/geofences';
            const method = isEdit ? 'PUT' : 'POST';

            showToast(`${isEdit ? 'Updating' : 'Deploying'} geofence "${name}"...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(url, {
                    method,
                    credentials: 'same-origin',
                    headers: headers,
                    body: JSON.stringify({
                        name: name,
                        zone_type: zoneType,
                        city_code: cityCode,
                        surge_multiplier: surge,
                        max_trip_distance_km: parseFloat(document.getElementById('geo-max-distance')?.value) || 50,
                        allow_cross_area_trips: document.getElementById('geo-allow-cross')?.checked ?? true,
                        allow_inter_city_trips: document.getElementById('geo-allow-city')?.checked ?? true,
                        allow_inter_state_trips: document.getElementById('geo-allow-state')?.checked ?? false,
                        outside_destination_policy: document.getElementById('geo-outside-policy')?.value || 'DENY',
                        coordinates: coords,
                        is_active: zoneType === 'SERVICE_AREA' ? false : (isEdit ? ACTIVE_EDIT_GEOFENCE_IS_ACTIVE : true)
                    })
                });
                if (res.ok) {
                    showToast(`Geofence "${name}" ${isEdit ? 'updated' : 'saved as draft'}!`);
                    resetGeofenceEditor();
                    await loadGeofencesData();
                    await loadOperatingCities();
                } else {
                    const err = await res.json().catch(() => ({}));
                    showToast(err.detail || 'Geofence save failed', 'error');
                }
            } catch (err) {
                showToast('Network error while saving geofence', 'error');
            }
        }

        async function fetchAdminJsonWithRetry(url, init = {}, options = {}) {
            const timeoutMs = Number.isFinite(options.timeoutMs) ? options.timeoutMs : 12000;
            const maxAttempts = Number.isInteger(options.maxAttempts) ? Math.max(1, options.maxAttempts) : 2;
            const retryDelayMs = Number.isFinite(options.retryDelayMs) ? options.retryDelayMs : 400;
            const retryableStatusCodes = [429, 500, 502, 503, 504];
            let lastError = null;

            for (let attempt = 0; attempt < maxAttempts; attempt++) {
                const controller = new AbortController();
                const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
                try {
                    const response = await fetch(url, {
                        ...init,
                        cache: init.cache || 'no-store',
                        signal: controller.signal,
                    });
                    let payload;
                    try {
                        payload = await response.json();
                    } catch (_) {
                        const error = new Error('Invalid JSON response (HTTP ' + response.status + ').');
                        error.status = response.status;
                        throw error;
                    }

                    if (response.ok) return payload;

                    const detail = typeof payload?.detail === 'string'
                        ? payload.detail
                        : (payload?.detail?.message || 'HTTP ' + response.status);
                    const error = new Error(String(detail));
                    error.status = response.status;
                    if (!retryableStatusCodes.includes(response.status) || attempt + 1 >= maxAttempts) {
                        throw error;
                    }
                    lastError = error;
                } catch (error) {
                    lastError = error.name === 'AbortError'
                        ? new Error('Request timed out after ' + timeoutMs + ' ms.')
                        : error;
                    const retryable = error.name === 'AbortError'
                        || retryableStatusCodes.includes(error.status)
                        || (!error.status && error.name === 'TypeError');
                    if (!retryable || attempt + 1 >= maxAttempts) throw lastError;
                } finally {
                    clearTimeout(timeoutId);
                }

                if (attempt + 1 < maxAttempts) {
                    await new Promise(resolve => setTimeout(resolve, retryDelayMs * (attempt + 1)));
                }
            }

            throw lastError || new Error('Request failed without a response.');
        }

        let _corridorCoverageLoadPromise = null;

        async function loadCorridorsAndCoverageMonitor() {
            if (_corridorCoverageLoadPromise) return _corridorCoverageLoadPromise;

            const corBox = document.getElementById('corridors-list-body');
            const monBox = document.getElementById('coverage-monitor-body');
            const headers = {};
            if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;

            if (corBox) corBox.textContent = 'Loading permitted corridors...';
            if (monBox) monBox.textContent = 'Loading service-area driver supply...';

            const renderCorridors = corridors => {
                if (!Array.isArray(corridors)) {
                    throw new Error('Unexpected API response: expected a corridor array.');
                }
                const rows = corridors.map(c =>
                    '<div class="p-2 rounded bg-surface border border-border flex justify-between">' +
                    '<span>' + escHtml(c.name) + ' (' + escHtml(c.corridor_type) + ') · ' +
                    escHtml(c.origin_city_code || '-') + ' → ' +
                    escHtml(c.destination_city_code || 'OUTSIDE') + '</span>' +
                    '<span class="' + (c.is_active ? 'text-emerald-glow' : 'text-slate-500') + '">' +
                    (c.is_active ? 'ACTIVE' : 'INACTIVE') + '</span></div>'
                );
                const updated = new Date().toLocaleTimeString();
                corBox.innerHTML = '<div class="text-[10px] text-slate-500 mb-1">' +
                    corridors.length + ' corridor(s) · Updated ' + escHtml(updated) + '</div>' +
                    (rows.length ? rows.join('') : 'No cross-area corridors configured yet.');
            };

            const renderCoverageMonitor = monitor => {
                if (!monitor || !Array.isArray(monitor.service_areas)) {
                    throw new Error('Unexpected API response: service_areas must be an array.');
                }
                const areas = monitor.service_areas;
                const shortageCount = Number.isFinite(Number(monitor.insufficient_supply_count))
                    ? Number(monitor.insufficient_supply_count)
                    : areas.filter(area => area.insufficient_supply).length;
                const rows = areas.map(area =>
                    '<div class="p-2 rounded bg-surface border border-border flex justify-between">' +
                    '<span>' + escHtml(area.name) + ' (' + escHtml(area.city_code || '') + ')</span>' +
                    '<span class="' + (area.insufficient_supply ? 'text-rose-400' : 'text-emerald-glow') + '">' +
                    'Online: ' + escHtml(area.online_driver_count ?? 0) +
                    ' / Approved: ' + escHtml(area.approved_driver_count ?? 0) + '</span></div>'
                );
                const updated = new Date().toLocaleTimeString();
                const summary = '<div class="text-[10px] text-slate-500 mb-1">' +
                    areas.length + ' service area(s) monitored · ' + shortageCount +
                    ' below online-driver threshold · Updated ' + escHtml(updated) + '</div>';
                const emptyState = areas.length
                    ? ''
                    : '<div class="text-amber-300">Coverage API returned zero SERVICE_AREA rows. Verify service-area configuration.</div>';
                monBox.innerHTML = summary + (rows.length ? rows.join('') : emptyState);
            };

            const loadPromise = (async () => {
                // Render each panel as soon as its own request settles. A slow supply query
                // must not keep a successful corridor response hidden behind a shared wait.
                const corridorRequest = corBox
                    ? fetchAdminJsonWithRetry(
                        '/api/v1/admin/service-area-corridors',
                        { headers },
                        { timeoutMs: 12000, maxAttempts: 2, retryDelayMs: 400 }
                    ).then(corridors => {
                        try {
                            renderCorridors(corridors);
                        } catch (error) {
                            corBox.textContent = 'Corridor data could not be rendered: ' +
                                (error.message || 'Unexpected response') + '. Use Refresh to retry.';
                            console.warn('Corridor list rendering failed:', error);
                        }
                    }).catch(error => {
                        corBox.textContent = 'Corridor data unavailable: ' +
                            (error.message || 'Network or response error') + '. Use Refresh to retry.';
                        console.warn('Corridor list load failed:', error);
                    })
                    : Promise.resolve();

                const monitorRequest = monBox
                    ? fetchAdminJsonWithRetry(
                        '/api/v1/admin/service-areas/coverage-monitor',
                        { headers },
                        { timeoutMs: 12000, maxAttempts: 2, retryDelayMs: 400 }
                    ).then(monitor => {
                        try {
                            renderCoverageMonitor(monitor);
                        } catch (error) {
                            monBox.textContent = 'Supply monitor data could not be rendered: ' +
                                (error.message || 'Unexpected response') + '. Use Refresh to retry.';
                            console.warn('Service-area supply monitor rendering failed:', error);
                        }
                    }).catch(error => {
                        monBox.textContent = 'Supply monitor unavailable: ' +
                            (error.message || 'Network or response error') + '. Use Refresh to retry.';
                        console.warn('Service-area supply monitor load failed:', error);
                    })
                    : Promise.resolve();

                await Promise.all([corridorRequest, monitorRequest]);
            })();

            _corridorCoverageLoadPromise = loadPromise;
            try {
                await loadPromise;
            } finally {
                if (_corridorCoverageLoadPromise === loadPromise) {
                    _corridorCoverageLoadPromise = null;
                }
            }
        }

        async function submitCreateCorridor() {
            const name = document.getElementById('corridor-name')?.value.trim();
            if (!name) {
                showToast('Enter a corridor name', 'error');
                return;
            }
            const headers = { 'Content-Type': 'application/json' };
            if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
            const res = await fetch('/api/v1/admin/service-area-corridors', {
                method: 'POST',
                headers,
                body: JSON.stringify({
                    name,
                    corridor_type: document.getElementById('corridor-type')?.value || 'INTER_CITY',
                    origin_city_code: (document.getElementById('corridor-origin-city')?.value || '').trim().toUpperCase() || null,
                    destination_city_code: (document.getElementById('corridor-dest-city')?.value || '').trim().toUpperCase() || null,
                    max_distance_km: parseFloat(document.getElementById('corridor-max-km')?.value) || 60,
                    inter_area_surcharge_rupees: parseFloat(document.getElementById('corridor-surcharge')?.value) || 0,
                    allow_inactive_destination: Boolean(document.getElementById('corridor-allow-inactive')?.checked),
                }),
            });
            if (res.ok) {
                showToast('Cross-area corridor saved');
                await loadCorridorsAndCoverageMonitor();
            } else {
                const err = await res.json().catch(() => ({}));
                showToast(err.detail || 'Corridor save failed', 'error');
            }
        }

        async function loadSurgeRulesData() {
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/surge/rules', { headers });
                if (res.ok) {
                    STATE.surgeRules = await res.json();
                    renderSurgeRulesTable();
                }
            } catch (err) {
                console.error('Error loading surge rules:', err);
            }
        }

        function renderSurgeRulesTable() {
            const tbody = document.getElementById('surge-rules-table-body');
            if (!tbody) return;
            const list = STATE.surgeRules || [];
            tbody.innerHTML = '';
            if (list.length === 0) {
                tbody.innerHTML = `<tr><td colspan="5" class="py-6 text-center text-slate-500 font-mono">No active dynamic surge rules scheduled.</td></tr>`;
                return;
            }
            list.forEach(r => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                const zoneLabel = r.zone_name || r.zone_id || 'Citywide';
                const endsLabel = r.ends_at
                    ? ('Until ' + escHtml(String(r.ends_at).slice(0, 16).replace('T', ' ')))
                    : ('Expires in ' + escHtml(r.duration_hours || 4) + 'h');
                const activeBadge = r.is_active === false
                    ? '<span class="px-2 py-0.5 rounded-md bg-slate-800 text-slate-400 font-mono text-[10px] font-bold">INACTIVE</span>'
                    : '<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">SCHEDULED ACTIVE</span>';
                tr.innerHTML = `
                    <td class="py-3 px-4 font-semibold text-white">
                        <div>${escHtml(r.reason || 'Peak Mobility Demand')}</div>
                        <span class="text-[10px] text-slate-500 font-mono">Zone: ${escHtml(zoneLabel)}</span>
                    </td>
                    <td class="py-3 px-4 font-mono font-bold text-amber-glow text-sm">${(Number(r.multiplier) || 1.0).toFixed(1)}x</td>
                    <td class="py-3 px-4 font-mono text-slate-300">${Number(r.max_multiplier || 5.0).toFixed(1)}x Cap</td>
                    <td class="py-3 px-4">${activeBadge}</td>
                    <td class="py-3 px-4 text-right font-mono text-slate-400 text-[11px]">${endsLabel}</td>
                `;
                tbody.appendChild(tr);
            });
        }

        async function submitCreateSurgeRule() {
            const mult = parseFloat(document.getElementById('surge-multiplier').value);
            const zoneId = document.getElementById('surge-zone-select').value || null;
            const reason = document.getElementById('surge-reason').value.trim();
            const durationHrs = parseInt(document.getElementById('surge-duration-hrs').value) || 4;

            if (isNaN(mult) || mult < 1.0 || mult > 5.0) {
                showToast('Surge multiplier must be between 1.0x and 5.0x', 'error');
                return;
            }
            if (!reason || reason.trim().length < 5) {
                showToast('Operational reason must be at least 5 characters', 'error');
                return;
            }

            const endsAt = new Date(Date.now() + durationHrs * 3600 * 1000).toISOString();

            showToast(`Activating ${mult}x Dynamic Surge...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/surge/rules', {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify({
                        multiplier: mult,
                        zone_id: zoneId,
                        zone_name: null,
                        category_id: null,
                        reason: reason,
                        ends_at: endsAt
                    })
                });
                if (res.ok) {
                    showToast(`Surge rule ${mult}x activated successfully for ${durationHrs}h!`);
                    document.getElementById('surge-reason').value = '';
                    await loadSurgeRulesData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Surge rule activation failed', 'error');
                }
            } catch (err) {
                showToast('Network error while activating surge rule', 'error');
            }
        }

        // =========================================================================
        // DOMAIN: CUSTOMER DISPUTES, REFUNDS & WALLET COMPENSATION
        // =========================================================================
        function escHtml(v) {
            return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
        }

        async function loadDisputesData() {
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/disputes', { headers });
                if (res.ok) {
                    STATE.disputes = await res.json();
                    renderDisputesTable();
                }
            } catch (err) {
                console.error('Error loading disputes:', err);
            }
            await loadAdminFinanceConsole();
        }

        async function loadAdminFinanceConsole() {
            await Promise.all([
                loadAdminPayments(),
                loadAdminRefunds(),
                loadAdminWebhooks(),
                loadAdminAnomalies(),
            ]);
        }

        function _adminHeaders(json = false) {
            const h = {};
            if (json) h['Content-Type'] = 'application/json';
            if (STATE.adminToken) h['Authorization'] = `Bearer ${STATE.adminToken}`;
            return h;
        }

        async function loadAdminPayments() {
            const tbody = document.getElementById('admin-payments-table-body');
            if (!tbody) return;
            const q = document.getElementById('fin-pay-search')?.value?.trim() || '';
            try {
                const url = q ? `/api/v1/admin/payments?q=${encodeURIComponent(q)}` : '/api/v1/admin/payments?limit=50';
                const res = await fetch(url, { headers: _adminHeaders() });
                if (!res.ok) return;
                const rows = await res.json();
                tbody.innerHTML = rows.length ? '' : '<tr><td colspan="5" class="py-4 text-center text-slate-500 font-mono">No payments found.</td></tr>';
                rows.forEach(p => {
                    const tr = document.createElement('tr');
                    const canRefund = ['CAPTURED', 'PARTIALLY_REFUNDED', 'REFUND_PENDING', 'PAID', 'SETTLED', 'SUCCESS'].includes(p.status) && p.remaining_refundable_cents > 0 && p.provider_name === 'RAZORPAY';
                    tr.innerHTML = `
                        <td class="py-2.5 px-3"><div class="font-mono font-bold text-white">#${escHtml(p.id.slice(0, 8))}</div><div class="text-[10px] text-slate-400">${escHtml(p.purpose || 'RIDE_FARE')} • ${escHtml(p.payment_method)}</div></td>
                        <td class="py-2.5 px-3 font-mono text-[10px]"><div>O: ${escHtml(p.provider_order_id || '—')}</div><div class="text-slate-400">P: ${escHtml(p.provider_payment_id || '—')}</div></td>
                        <td class="py-2.5 px-3 font-mono"><div>₹${(p.amount_cents / 100).toFixed(2)}</div><div class="text-[10px] text-amber-glow">Ref: ₹${(p.refunded_amount_cents / 100).toFixed(2)}</div></td>
                        <td class="py-2.5 px-3"><span class="px-2 py-0.5 rounded bg-surface font-mono text-[10px]">${escHtml(p.status)}</span></td>
                        <td class="py-2.5 px-3 text-right">${canRefund ? `<button onclick="initiateAdminRefund('${escHtml(p.id)}', ${p.remaining_refundable_cents}, this)" class="px-2.5 py-1 rounded bg-purple-600 hover:bg-purple-500 text-white text-[10px] font-bold">Refund</button>` : '<span class="text-[10px] text-slate-500">—</span>'}</td>
                    `;
                    tbody.appendChild(tr);
                });
            } catch (e) { console.error('loadAdminPayments error:', e); }
        }

        const _inflightAdminRefundKeys = new Map();
        async function initiateAdminRefund(paymentId, maxCents, btnEl = null) {
            const amountStr = prompt(`Enter refund amount in rupees (Max ₹${(maxCents / 100).toFixed(2)}):`, (maxCents / 100).toFixed(2));
            if (!amountStr) return;
            const rupees = parseFloat(amountStr);
            if (isNaN(rupees) || rupees <= 0) { showToast('Invalid refund amount', 'error'); return; }
            const reason = prompt('Enter mandatory refund audit reason (min 5 chars):', 'Admin console authorized refund');
            if (!reason || reason.trim().length < 5) { showToast('Refund reason is required', 'error'); return; }
            const amountCents = Math.round(rupees * 100);
            const scopeKey = `${paymentId}:${amountCents}:${reason.trim()}`;
            let idem = _inflightAdminRefundKeys.get(scopeKey);
            if (!idem) {
                idem = `adm_${paymentId.slice(0, 12)}_${amountCents}_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`.slice(0, 128);
                _inflightAdminRefundKeys.set(scopeKey, idem);
            }
            if (btnEl) btnEl.disabled = true;
            try {
                const res = await fetch(`/api/v1/admin/payments/${encodeURIComponent(paymentId)}/refund`, {
                    method: 'POST',
                    headers: _adminHeaders(true),
                    body: JSON.stringify({ amount_cents: amountCents, reason: reason.trim(), is_partial: amountCents < maxCents, idempotency_key: idem })
                });
                const body = await res.json();
                if (res.ok) {
                    _inflightAdminRefundKeys.delete(scopeKey);
                    showToast(`Refund ${body.status}: ${body.refund_id}`);
                    await loadAdminFinanceConsole();
                } else {
                    if (res.status >= 400 && res.status < 500) _inflightAdminRefundKeys.delete(scopeKey);
                    showToast(body.detail || 'Refund execution failed', 'error');
                }
            } catch (e) {
                showToast('Network error initiating refund — safe to retry with preserved key', 'error');
            } finally {
                if (btnEl) btnEl.disabled = false;
            }
        }

        async function loadAdminRefunds() {
            const tbody = document.getElementById('admin-refunds-table-body');
            if (!tbody) return;
            try {
                const res = await fetch('/api/v1/admin/refund-requests', { headers: _adminHeaders() });
                if (!res.ok) return;
                const rows = await res.json();
                tbody.innerHTML = rows.length ? '' : '<tr><td colspan="5" class="py-4 text-center text-slate-500 font-mono">No refunds recorded.</td></tr>';
                rows.forEach(r => {
                    const tr = document.createElement('tr');
                    const canReview = r.approval_status === 'PENDING' && r.status === 'PENDING_APPROVAL';
                    tr.innerHTML = `
                        <td class="py-2.5 px-3 font-mono">#${escHtml(r.id.slice(0, 8))}</td>
                        <td class="py-2.5 px-3 font-mono text-emerald-glow">₹${((r.amount_cents || 0) / 100).toFixed(2)}</td>
                        <td class="py-2.5 px-3 font-mono text-[10px]">${escHtml(r.arn_reference || r.provider_refund_id || 'Pending')}</td>
                        <td class="py-2.5 px-3"><span class="px-2 py-0.5 rounded bg-surface font-mono text-[10px]">${escHtml(r.status)}</span></td>
                        <td class="py-2.5 px-3 text-right">${canReview ? `<button onclick="reviewAdminRefund('${escHtml(r.id)}', true, this)" class="px-2 py-1 rounded bg-emerald-glow text-black text-[10px] font-bold mr-1">Approve</button><button onclick="reviewAdminRefund('${escHtml(r.id)}', false, this)" class="px-2 py-1 rounded bg-crimson-dim text-crimson-glow text-[10px] font-bold">Reject</button>` : `<span class="text-[10px] text-slate-400">${escHtml(r.approval_status || '')}</span>`}</td>
                    `;
                    tbody.appendChild(tr);
                });
            } catch (e) { console.error('loadAdminRefunds error:', e); }
        }

        async function reviewAdminRefund(refundId, approve, btnEl = null) {
            const reason = prompt(`Enter review justification (min 10 chars) to ${approve ? 'APPROVE & EXECUTE' : 'REJECT'}:`, approve ? 'Verified ride cancellation / dispute evidence approved' : 'Insufficient dispute evidence for refund');
            if (!reason || reason.trim().length < 10) { showToast('Review reason must be at least 10 characters', 'error'); return; }
            if (btnEl) btnEl.disabled = true;
            try {
                const res = await fetch(`/api/v1/admin/refunds/${encodeURIComponent(refundId)}/review`, {
                    method: 'POST',
                    headers: _adminHeaders(true),
                    body: JSON.stringify({ approve, reason: reason.trim() })
                });
                const body = await res.json();
                if (res.ok) {
                    showToast(body.message || 'Refund review submitted');
                    await loadAdminFinanceConsole();
                } else {
                    showToast(body.detail || 'Review failed', 'error');
                }
            } catch (e) {
                showToast('Network error reviewing refund', 'error');
            } finally {
                if (btnEl) btnEl.disabled = false;
            }
        }

        async function loadAdminWebhooks() {
            const tbody = document.getElementById('admin-webhooks-table-body');
            if (!tbody) return;
            try {
                const res = await fetch('/api/v1/admin/webhooks', { headers: _adminHeaders() });
                if (!res.ok) return;
                const rows = await res.json();
                tbody.innerHTML = rows.length ? '' : '<tr><td colspan="4" class="py-4 text-center text-slate-500 font-mono">No webhook deliveries logged.</td></tr>';
                rows.slice(0, 50).forEach(w => {
                    const tr = document.createElement('tr');
                    const canReplay = w.signature_verified && ['FAILED', 'RECONCILIATION_REQUIRED', 'UNMATCHED_PAYMENT'].includes(w.status);
                    tr.innerHTML = `
                        <td class="py-2.5 px-3"><div class="font-mono text-white">${escHtml(w.event_type || 'unknown')}</div><div class="text-[10px] text-slate-500 font-mono">${escHtml(w.merchant_account_id || '')}</div></td>
                        <td class="py-2.5 px-3 font-mono text-[10px]">${w.signature_verified ? 'VERIFIED' : 'INVALID'} • ${w.attempts}x</td>
                        <td class="py-2.5 px-3"><span class="px-2 py-0.5 rounded bg-surface font-mono text-[10px]">${escHtml(w.status)}</span></td>
                        <td class="py-2.5 px-3 text-right">${canReplay ? `<button onclick="replayAdminWebhook('${escHtml(w.id)}')" class="px-2.5 py-1 rounded bg-cyan-glow text-black text-[10px] font-bold">Replay</button>` : '<span class="text-[10px] text-slate-500">—</span>'}</td>
                    `;
                    tbody.appendChild(tr);
                });
            } catch (e) { console.error('loadAdminWebhooks error:', e); }
        }

        async function replayAdminWebhook(inboxId) {
            try {
                const res = await fetch(`/api/v1/admin/webhooks/${encodeURIComponent(inboxId)}/replay`, {
                    method: 'POST',
                    headers: _adminHeaders()
                });
                const body = await res.json();
                if (res.ok) {
                    showToast(`Webhook replayed cleanly (${body.status})`);
                    await loadAdminFinanceConsole();
                } else {
                    showToast(body.detail || 'Replay failed', 'error');
                }
            } catch (e) { showToast('Network error replaying webhook', 'error'); }
        }

        async function loadAdminAnomalies() {
            const tbody = document.getElementById('admin-anomalies-table-body');
            if (!tbody) return;
            try {
                const res = await fetch('/api/v1/admin/reconciliation/anomalies', { headers: _adminHeaders() });
                if (!res.ok) return;
                const rows = await res.json();
                tbody.innerHTML = rows.length ? '' : '<tr><td colspan="4" class="py-4 text-center text-slate-500 font-mono">No reconciliation anomalies recorded.</td></tr>';
                rows.slice(0, 50).forEach(a => {
                    const tr = document.createElement('tr');
                    tr.innerHTML = `
                        <td class="py-2.5 px-3 font-mono text-amber-glow text-[10px]">${escHtml(a.anomaly_type)}</td>
                        <td class="py-2.5 px-3 text-[11px] text-slate-300">${escHtml((a.reason || '').slice(0, 90))}</td>
                        <td class="py-2.5 px-3"><span class="px-2 py-0.5 rounded bg-surface font-mono text-[10px]">${escHtml(a.status)}</span></td>
                        <td class="py-2.5 px-3 text-right">${a.status === 'OPEN' ? `<button onclick="resolveAdminAnomaly('${escHtml(a.id)}')" class="px-2.5 py-1 rounded bg-purple-600 text-white text-[10px] font-bold">Resolve</button>` : '<span class="text-[10px] text-slate-500">Resolved</span>'}</td>
                    `;
                    tbody.appendChild(tr);
                });
            } catch (e) { console.error('loadAdminAnomalies error:', e); }
        }

        async function resolveAdminAnomaly(anomalyId) {
            const notes = prompt('Enter investigation resolution notes (min 5 chars):', 'Verified against Razorpay Dashboard settlement report');
            if (!notes || notes.trim().length < 5) return;
            try {
                const res = await fetch(`/api/v1/admin/reconciliation/anomalies/${encodeURIComponent(anomalyId)}/resolve`, {
                    method: 'POST',
                    headers: _adminHeaders(true),
                    body: JSON.stringify({ resolution_notes: notes.trim() })
                });
                if (res.ok) { showToast('Anomaly resolved'); await loadAdminAnomalies(); }
                else { const b = await res.json(); showToast(b.detail || 'Resolve failed', 'error'); }
            } catch (e) { showToast('Network error resolving anomaly', 'error'); }
        }

        async function triggerAdminReconciliation() {
            showToast('Running payment & refund reconciliation batch...');
            try {
                const res = await fetch('/api/v1/admin/reconciliation/run', { method: 'POST', headers: _adminHeaders() });
                const body = await res.json();
                if (res.ok) {
                    showToast(`Reconciled: lost_orders=${body.lost_orders?.recovered_orders || 0}, refunds=${body.refunds?.settled_refunds || 0}`);
                    await loadAdminFinanceConsole();
                } else {
                    showToast(body.detail || 'Reconciliation failed', 'error');
                }
            } catch (e) { showToast('Network error triggering reconciliation', 'error'); }
        }

        function renderDisputesTable() {
            const tbody = document.getElementById('disputes-table-body');
            if (!tbody) return;
            const list = STATE.disputes || [];
            tbody.innerHTML = '';
            if (list.length === 0) {
                tbody.innerHTML = `<tr><td colspan="6" class="py-6 text-center text-slate-500 font-mono">No customer fare disputes currently recorded.</td></tr>`;
                return;
            }
            list.forEach(d => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                let statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">OPEN</span>';
                if (d.status === 'RESOLVED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">RESOLVED</span>';
                if (d.status === 'REJECTED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-crimson-dim text-crimson-glow font-mono text-[10px] font-bold">REJECTED</span>';

                tr.innerHTML = `
                    <td class="py-3 px-4 font-mono font-bold text-white">#${escHtml(String(d.id || '').slice(0, 8))}</td>
                    <td class="py-3 px-4">
                        <div class="text-white font-medium">Ride #${escHtml((d.ride_id || '').slice(0, 8))}</div>
                        <span class="text-[10px] text-slate-500 font-mono">User: ${escHtml((d.customer_id || '').slice(0, 8))}</span>
                    </td>
                    <td class="py-3 px-4 text-purple-400 font-semibold">${escHtml(d.dispute_reason || 'FARE_OVERCHARGE')}</td>
                    <td class="py-3 px-4 font-mono font-bold text-emerald-glow">₹${(Number(d.claimed_amount_rupees) || 0).toFixed(2)}</td>
                    <td class="py-3 px-4">${statusBadge}</td>
                    <td class="py-3 px-4 text-right">
                        ${d.status === 'OPEN' || d.status === 'PENDING' ? `
                            <button type="button" data-dispute-resolve class="px-3 py-1 rounded-lg bg-purple-600 hover:bg-purple-500 text-white font-bold text-[11px] transition-all shadow-sm">
                                Resolve Dispute
                            </button>
                        ` : `
                            <span class="text-[10px] text-slate-400 font-mono">${escHtml((d.admin_resolution_notes || 'Resolved').slice(0, 20))}</span>
                        `}
                    </td>
                `;
                tr.querySelector('[data-dispute-resolve]')?.addEventListener('click', () => openDisputeResolveModal(d.id, d.claimed_amount_rupees || 0));
                tbody.appendChild(tr);
            });
            lucide.createIcons();
        }

        function openDisputeResolveModal(id, amount) {
            STATE.activeDisputeResolve = { id, amount };
            document.getElementById('dispute-modal-id').innerText = id;
            document.getElementById('dispute-modal-amount').innerText = `₹${amount}`;
            document.getElementById('dispute-modal-notes').value = '';
            document.getElementById('modal-dispute-resolve').classList.remove('hidden');
            lucide.createIcons();
        }

        function closeDisputeResolveModal() {
            document.getElementById('modal-dispute-resolve').classList.add('hidden');
        }

        async function submitDisputeResolveConfirm() {
            const resolution = document.getElementById('dispute-modal-resolution').value;
            const notes = document.getElementById('dispute-modal-notes').value.trim();
            if (!notes) {
                showToast('Concierge investigation notes are required', 'error');
                return;
            }
            const id = STATE.activeDisputeResolve.id;
            const amountRupees = parseFloat(STATE.activeDisputeResolve.amount) || 0;
            const refundCents = resolution === 'APPROVE_REFUND' ? Math.round(amountRupees * 100) : 0;

            closeDisputeResolveModal();
            showToast(`Applying resolution ${resolution} for dispute #${id.slice(0, 8)}...`);
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(`/api/v1/admin/disputes/${id}/resolve`, {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify({
                        resolution: resolution,
                        resolution_notes: notes,
                        refund_amount_cents: refundCents
                    })
                });
                if (res.ok) {
                    showToast(`Dispute #${id.slice(0, 8)} successfully resolved (${resolution})!`);
                    await loadDisputesData();
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Dispute resolution failed', 'error');
                }
            } catch (err) {
                showToast('Network error while resolving dispute', 'error');
            }
        }

        async function submitWalletCompensation() {
            const userIdentifier = document.getElementById('comp-user-id').value.trim();
            const rupees = parseFloat(document.getElementById('comp-amount-rupees').value);
            const reason = document.getElementById('comp-reason').value.trim();

            if (!userIdentifier) {
                showToast('Please enter target User ID or +91 mobile number', 'error');
                return;
            }
            if (isNaN(rupees) || rupees <= 0) {
                showToast('Please enter a valid compensation amount in ₹', 'error');
                return;
            }
            if (!reason) {
                showToast('Please enter concierge investigation reason', 'error');
                return;
            }

            const amountPaise = Math.round(rupees * 100);
            showToast(`Crediting ₹${rupees} directly to user wallet...`);

            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/wallets/admin/compensate', {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify({
                        user_id: userIdentifier,
                        amount_cents: amountPaise,
                        reason: reason
                    })
                });
                if (res.ok) {
                    showToast(`₹${rupees} successfully credited to wallet with audit ledger entry!`);
                    document.getElementById('comp-user-id').value = '';
                    document.getElementById('comp-reason').value = '';
                } else {
                    const err = await res.json();
                    showToast(err.detail || 'Compensation failed', 'error');
                }
            } catch (err) {
                showToast('Network error while issuing wallet compensation', 'error');
            }
        }

        // =========================================================================
        // DOMAIN: IMMUTABLE AUDIT TRAIL & CLOUD DISASTER RECOVERY
        // =========================================================================
        async function loadAuditLogsData() {
            try {
                const filterAction = document.getElementById('audit-filter-action')?.value.trim() || '';
                const url = filterAction ? `/api/v1/admin/audit-logs?limit=50&action=${encodeURIComponent(filterAction)}` : '/api/v1/admin/audit-logs?limit=50';
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch(url, { headers });
                if (res.ok) {
                    const payload = await res.json();
                    STATE.auditLogs = Array.isArray(payload) ? payload : (payload.logs || []);
                    renderAuditLogsTable();
                }
            } catch (err) {
                console.error('Error loading audit logs:', err);
            }
        }

        function renderAuditLogsTable() {
            const tbody = document.getElementById('audit-table-body');
            if (!tbody) return;
            const payload = STATE.auditLogs;
            const list = Array.isArray(payload) ? payload : (payload?.logs || []);
            tbody.innerHTML = '';
            if (list.length === 0) {
                tbody.innerHTML = `<tr><td colspan="6" class="py-6 text-center text-slate-500 font-mono">No operator audit log entries found.</td></tr>`;
                return;
            }
            list.forEach(a => {
                const tr = document.createElement('tr');
                tr.className = 'hover:bg-surface/50 transition-colors';
                let diffText = '';
                try {
                    const rawDiff = a.metadata || a.changes || a.details || {};
                    diffText = typeof rawDiff === 'object' ? JSON.stringify(rawDiff) : String(rawDiff || '{}');
                } catch (e) {
                    diffText = '{}';
                }

                tr.innerHTML = `
                    <td class="py-3 px-4 text-slate-400 font-mono text-[11px]">${escHtml((a.timestamp || a.created_at || '').replace('T', ' ').slice(0, 19))}</td>
                    <td class="py-3 px-4 text-white font-medium">
                        <div>${escHtml(a.actor_email || a.actor_role || 'Admin Superuser')}</div>
                        <span class="text-[10px] text-slate-500 font-mono">${escHtml((a.actor_id || a.admin_user_id || '').slice(0, 8))}</span>
                    </td>
                    <td class="py-3 px-4 text-cyan-glow font-bold">${escHtml(a.action || 'ACTION')}</td>
                    <td class="py-3 px-4 text-slate-300">${escHtml(a.target_resource || a.resource_type || '--')}</td>
                    <td class="py-3 px-4 text-slate-400 font-mono">${escHtml((a.target_id || a.resource_id || '--').slice(0, 12))}</td>
                    <td class="py-3 px-4 text-slate-400 font-mono text-[10px] max-w-xs truncate" title="${escHtml(diffText)}">${escHtml(diffText)}</td>
                `;
                tbody.appendChild(tr);
            });
        }

        async function loadSystemHealth() {
            const elDbStatus = document.getElementById('sys-db-status');
            const elDbLat = document.getElementById('sys-db-latency');
            const elRedisStatus = document.getElementById('sys-redis-status');
            const elRedisLat = document.getElementById('sys-redis-latency');
            try {
                const start = performance.now();
                const res = await fetch('/health/ready');
                const roundtripMs = Math.round(performance.now() - start);
                const body = await res.json().catch(() => ({}));
                const checks = (body && body.checks) || (body && body.detail && body.detail.checks) || {};
                const dbCheck = checks.database || {};
                const redisCheck = checks.redis_cache || {};
                if (elDbStatus) elDbStatus.innerText = dbCheck.status === 'HEALTHY' ? 'ONLINE • HEALTHY' : 'DEGRADED';
                if (elDbLat) elDbLat.innerText = dbCheck.latency_ms != null ? `Latency: ${dbCheck.latency_ms} ms (RT ${roundtripMs} ms)` : 'Latency unavailable';
                if (elRedisStatus) elRedisStatus.innerText = redisCheck.status || 'UNKNOWN';
                if (elRedisLat) elRedisLat.innerText = redisCheck.latency_ms != null ? `Backend: ${redisCheck.backend || 'redis'} • ${redisCheck.latency_ms} ms` : `Backend: ${redisCheck.backend || 'fallback'}`;
            } catch (e) {
                if (elDbStatus) elDbStatus.innerText = 'UNREACHABLE';
                if (elRedisStatus) elRedisStatus.innerText = 'UNREACHABLE';
            }
            try {
                const bRes = await fetch('/api/v1/admin/backups');
                if (bRes.ok) {
                    const bData = await bRes.json();
                    const latest = Array.isArray(bData) ? bData[0] : (bData.backups && bData.backups[0]);
                    const elTime = document.getElementById('sys-backup-time');
                    const elMeta = document.getElementById('sys-backup-meta');
                    if (latest) {
                        if (elTime) elTime.innerText = String(latest.created_at || latest.timestamp || 'Recorded').replace('T', ' ').slice(0, 19);
                        if (elMeta) elMeta.innerText = `${latest.status || 'COMPLETED'} • ${latest.storage_path || 'Verified Snapshot'}`;
                    } else {
                        if (elTime) elTime.innerText = 'No Snapshots Yet';
                        if (elMeta) elMeta.innerText = 'Click Trigger Cloud Backup to create one';
                    }
                }
            } catch (e) { }

            // Payment diagnostics are admin-only and intentionally contain
            // configuration flags/counters, never gateway credentials or payloads.
            const elPaymentStatus = document.getElementById('sys-payment-status');
            const elPaymentMeta = document.getElementById('sys-payment-meta');
            const elPaymentActivity = document.getElementById('sys-payment-activity');
            try {
                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
                const paymentRes = await fetch('/health/metrics', { headers, cache: 'no-store' });
                const paymentBody = await paymentRes.json().catch(() => ({}));
                if (!paymentRes.ok) throw new Error(paymentBody.detail || 'Payment diagnostics unavailable');
                const payment = paymentBody.payments || {};
                const events = payment.webhook_events_last_24h || {};
                const status = String(payment.status || 'UNKNOWN').toUpperCase();
                const displayStatus = status === 'CONFIGURED_UNVERIFIED'
                    ? 'CONFIGURED • LIVE CHECK REQUIRED'
                    : status.replaceAll('_', ' ');
                if (elPaymentStatus) elPaymentStatus.innerText = displayStatus;
                if (elPaymentMeta) {
                    elPaymentMeta.innerText = 'Mode: ' + String(payment.mode || 'UNKNOWN') +
                        ' • Webhooks: ' + Number(events.pending || 0) + ' pending / ' +
                        Number(events.failed || 0) + ' failed';
                }
                if (elPaymentActivity) {
                    elPaymentActivity.innerText = Number(payment.stale_unsettled_payments || 0) +
                        ' stale payments • ' + Number(payment.open_reconciliation_anomalies || 0) +
                        ' open reconciliation anomalies';
                }
            } catch (e) {
                if (elPaymentStatus) elPaymentStatus.innerText = 'UNAVAILABLE';
                if (elPaymentMeta) elPaymentMeta.innerText = String(e.message || 'Payment diagnostics unavailable');
                if (elPaymentActivity) elPaymentActivity.innerText = 'Live payment verification required';
            }
        }

        async function loadSafetyCasesData() {
            const tbody = document.getElementById('safety-cases-table-body');
            const badge = document.getElementById('soc-active-badge');
            if (!tbody) return;
            try {
                const res = await fetch('/api/v1/safety/admin/cases');
                if (!res.ok) {
                    tbody.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500 font-mono">Unable to load safety cases (HTTP ' + res.status + ').</td></tr>';
                    return;
                }
                const data = await res.json();
                const cases = Array.isArray(data) ? data : (data.incident_cases || data.cases || data.items || []);
                const sosAlerts = Array.isArray(data?.emergency_sos_alerts) ? data.emergency_sos_alerts : [];
                const driverBlocks = Array.isArray(data?.driver_blocks) ? data.driver_blocks : [];
                const openIncidents = cases.filter(c => !['RESOLVED', 'CLOSED'].includes((c.status || '').toUpperCase())).length;
                const openSos = sosAlerts.filter(a => !['RESOLVED', 'CLOSED', 'FALSE_ALARM'].includes((a.status || '').toUpperCase())).length;
                const openCount = openIncidents + openSos;
                if (badge) {
                    badge.textContent = openCount > 0
                        ? `${openCount} ACTIVE SAFETY CASE(S)${openSos > 0 ? ` • ${openSos} SOS` : ''}`
                        : 'ALL SYSTEMS SECURE (0 ACTIVE SOS)';
                }
                tbody.innerHTML = '';
                if (cases.length === 0 && sosAlerts.length === 0 && driverBlocks.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500 font-mono">No active SOS alerts or safety incidents recorded.</td></tr>';
                    return;
                }
                sosAlerts.forEach(a => {
                    const tr = document.createElement('tr');
                    tr.className = 'bg-crimson-dim/20 hover:bg-crimson-dim/30 transition-colors';
                    const hasCoords = a.latitude != null && a.longitude != null && Number.isFinite(Number(a.latitude)) && Number.isFinite(Number(a.longitude));
                    const detailsText = [
                        hasCoords ? `GPS ${Number(a.latitude).toFixed(5)}, ${Number(a.longitude).toFixed(5)}` : null,
                        a.contacts_notified_count != null ? `${a.contacts_notified_count} contact(s) notified` : null,
                        a.soc_agent_notes || null,
                    ].filter(Boolean).join(' • ') || 'Emergency SOS trigger';
                    tr.innerHTML = `
                        <td class="py-3.5 px-4 font-bold text-crimson-glow">🚨 SOS • ${escHtml(a.alert_type || 'EMERGENCY')} <span class="text-[10px] font-mono text-slate-400">#${escHtml(String(a.id || '').slice(0, 8))}</span></td>
                        <td class="py-3.5 px-4 text-slate-200 font-mono text-[11px]">USER ${escHtml(String(a.triggered_by_user_id || '').slice(0, 8))} • Ride #${escHtml(String(a.ride_id || 'N/A').slice(0, 8))}</td>
                        <td class="py-3.5 px-4 text-xs text-slate-200 max-w-xs truncate" title="${escHtml(detailsText)}">${escHtml(detailsText)}</td>
                        <td class="py-3.5 px-4 text-slate-400 font-mono text-[11px]">${escHtml(String(a.created_at || '').replace('T', ' ').slice(0, 19))}</td>
                        <td class="py-3.5 px-4"><span class="px-2 py-0.5 rounded bg-crimson-dim text-crimson-glow font-mono text-[10px] font-bold">${escHtml(a.status || 'ACTIVE')}</span></td>
                        <td class="py-3.5 px-4 text-right">${hasCoords ? '<button type="button" data-locate-sos class="px-2.5 py-1 rounded-lg bg-surface border border-border text-cyan-glow text-[11px] font-bold">Locate SOS</button>' : '<span class="text-[10px] text-slate-400 font-mono">SOS Alert</span>'}</td>
                    `;
                    tr.querySelector('[data-locate-sos]')?.addEventListener('click', () => {
                        flyToSearchedPlace({ name: `SOS #${String(a.id || '').slice(0, 8)}`, latitude: a.latitude, longitude: a.longitude });
                    });
                    tbody.appendChild(tr);
                });
                cases.forEach(c => {
                    const tr = document.createElement('tr');
                    tr.className = 'hover:bg-surface/50 transition-colors';
                    const ticketNo = c.ticket_number || c.id || '';
                    tr.innerHTML = `
                        <td class="py-3.5 px-4 font-bold text-amber-glow">${escHtml(c.category || c.alert_type || 'SAFETY_CASE')} <span class="text-[10px] font-mono text-slate-500">#${escHtml(String(ticketNo).slice(0, 12))}</span></td>
                        <td class="py-3.5 px-4 text-slate-200 font-mono text-[11px]">${escHtml(c.reporter_role || 'USER')} • Ride #${escHtml(String(c.ride_id || 'N/A').slice(0, 8))}</td>
                        <td class="py-3.5 px-4 text-xs text-slate-300 max-w-xs truncate" title="${escHtml(c.description || '')}">${escHtml(c.description || '—')}</td>
                        <td class="py-3.5 px-4 text-slate-400 font-mono text-[11px]">${escHtml(String(c.created_at || '').replace('T', ' ').slice(0, 19))}</td>
                        <td class="py-3.5 px-4"><span class="px-2 py-0.5 rounded bg-surface font-mono text-[10px]">${escHtml(c.status || 'OPEN')}</span></td>
                        <td class="py-3.5 px-4 text-right">${c.status !== 'RESOLVED' ? '<button type="button" data-resolve-safety class="px-2.5 py-1 rounded-lg bg-crimson-dim text-crimson-glow border border-crimson-glow/30 text-[11px] font-bold">Resolve</button>' : '<span class="text-[10px] text-emerald-glow font-mono">Resolved</span>'}</td>
                    `;
                    tr.querySelector('[data-resolve-safety]')?.addEventListener('click', async () => {
                        const notes = prompt('Enter resolution notes for safety case ' + ticketNo + ':');
                        if (!notes || notes.trim().length < 5) return;
                        const r = await fetch(`/api/v1/safety/admin/cases/${encodeURIComponent(ticketNo)}/resolve`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ resolution_notes: notes.trim(), follow_up_action: 'CASE_CLOSED_BY_SOC' })
                        });
                        if (r.ok) { showToast('Safety case resolved'); loadSafetyCasesData(); }
                        else { showToast('Failed to resolve safety case', 'error'); }
                    });
                    tbody.appendChild(tr);
                });
                driverBlocks.forEach(b => {
                    const tr = document.createElement('tr');
                    tr.className = 'hover:bg-surface/50 transition-colors';
                    tr.innerHTML = `
                        <td class="py-3.5 px-4 font-bold text-slate-200">DRIVER_BLOCK <span class="text-[10px] font-mono text-slate-500">#${escHtml(String(b.id || '').slice(0, 8))}</span></td>
                        <td class="py-3.5 px-4 text-slate-300 font-mono text-[11px]">Driver ${escHtml(String(b.driver_id || '').slice(0, 8))} • Ride #${escHtml(String(b.ride_id || 'N/A').slice(0, 8))}</td>
                        <td class="py-3.5 px-4 text-xs text-slate-300 max-w-xs truncate" title="${escHtml(b.reason || '')}">${escHtml(b.reason || '—')}</td>
                        <td class="py-3.5 px-4 text-slate-400 font-mono text-[11px]">${escHtml(String(b.created_at || '').replace('T', ' ').slice(0, 19))}</td>
                        <td class="py-3.5 px-4"><span class="px-2 py-0.5 rounded bg-surface font-mono text-[10px]">${b.is_active ? 'BLOCKED' : 'INACTIVE'}</span></td>
                        <td class="py-3.5 px-4 text-right"><span class="text-[10px] text-slate-500 font-mono">Block Record</span></td>
                    `;
                    tbody.appendChild(tr);
                });
            } catch (e) {
                tbody.innerHTML = '<tr><td colspan="6" class="py-6 text-center text-slate-500 font-mono">Error loading safety cases.</td></tr>';
            }
        }

        async function triggerDatabaseBackup() {
            showToast('Triggering Cloud Disaster Recovery Snapshot via FastAPI & Supabase...');
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;
                const res = await fetch('/api/v1/admin/backups/trigger', {
                    method: 'POST',
                    headers: headers
                });
                if (res.ok) {
                    const data = await res.json();
                    showToast('Disaster Recovery point-in-time snapshot committed successfully!');
                    const elTime = document.getElementById('sys-backup-time');
                    if (elTime) elTime.innerText = new Date().toLocaleTimeString();
                    await loadAuditLogsData();
                } else {
                    const err = await res.json().catch(() => ({}));
                    showToast(err.detail || err.message || 'Database backup failed', 'error');
                }
            } catch (err) {
                showToast(err.message || 'Network error while triggering database backup', 'error');
            }
        }
        let adminSupportTickets = [];
        let activeAdminSupportTicketId = '';
        let activeAdminSupportTicket = null;
        let adminSupportPollingHandle = null;
        let adminSupportPollInFlight = false;

        function adminSupportHeaders(json = false) {
            const headers = {};
            if (STATE.adminToken) headers['Authorization'] = 'Bearer ' + STATE.adminToken;
            if (json) headers['Content-Type'] = 'application/json';
            return headers;
        }

        async function loadAdminSupportInbox(silent = false) {
            const root = document.getElementById('support-ticket-list');
            const count = document.getElementById('support-inbox-count');
            if (root && !silent) root.innerHTML = '<div class="p-5 text-xs text-slate-500">Loading conversations...</div>';
            const audience = document.getElementById('support-audience-filter')?.value || '';
            const status = document.getElementById('support-status-filter')?.value || '';
            let url = '/api/v1/admin/support/tickets?limit=200';
            if (audience) url += '&audience=' + encodeURIComponent(audience);
            if (status) url += '&status=' + encodeURIComponent(status);
            try {
                const response = await fetch(url, { headers: adminSupportHeaders() });
                if (!response.ok) {
                    const detail = await response.json().catch(() => ({}));
                    throw new Error(detail.detail || 'Support inbox request failed (' + response.status + ').');
                }
                adminSupportTickets = await response.json();
                if (count) count.textContent = adminSupportTickets.length + ' conversations';
                renderAdminSupportTicketList();
                const unread = adminSupportTickets.reduce((sum, item) => sum + (Number(item.unread_count) || 0), 0);
                const badge = document.getElementById('badge-support-unread');
                if (badge) {
                    badge.textContent = unread > 99 ? '99+' : String(unread);
                    badge.classList.toggle('hidden', unread < 1);
                }
                if (activeAdminSupportTicketId && adminSupportTickets.some(item => item.id === activeAdminSupportTicketId)) {
                    // Keep the open thread visible while refreshing the ticket list.
                } else if (activeAdminSupportTicketId) {
                    activeAdminSupportTicketId = '';
                    activeAdminSupportTicket = null;
                    resetAdminSupportThread();
                }
            } catch (error) {
                if (root) root.innerHTML = '<div class="p-5 text-xs text-rose-300">' + escHtml(error.message || 'Could not load support inbox.') + '</div>';
                if (count) count.textContent = 'Inbox unavailable';
            }
        }

        async function refreshAdminSupportConversation() {
            const ticketId = activeAdminSupportTicketId;
            if (!ticketId) return;
            try {
                const response = await fetch('/api/v1/admin/support/tickets/' + encodeURIComponent(ticketId), {
                    headers: adminSupportHeaders()
                });
                const detail = await response.json().catch(() => ({}));
                if (!response.ok || ticketId !== activeAdminSupportTicketId) return;
                activeAdminSupportTicket = detail;
                renderAdminSupportMessages(detail.messages || []);
                const input = document.getElementById('support-reply-input');
                const send = document.getElementById('support-reply-send');
                const closed = ['RESOLVED', 'CLOSED'].includes(String(detail.status || '').toUpperCase());
                if (input) input.disabled = closed;
                if (send) send.disabled = closed;
                const statusSelect = document.getElementById('support-status-select');
                if (statusSelect) statusSelect.value = detail.status || 'OPEN';
                if (!detail.legacy) {
                    await fetch('/api/v1/admin/support/tickets/' + encodeURIComponent(ticketId) + '/read', {
                        method: 'POST', headers: adminSupportHeaders()
                    });
                }
            } catch (error) {
                // Keep the last confirmed thread visible during a temporary refresh failure.
            }
        }

        function startAdminSupportPolling() {
            if (adminSupportPollingHandle) return;
            adminSupportPollingHandle = window.setInterval(async () => {
                const section = document.getElementById('section-support');
                if (!section || section.classList.contains('hidden') || adminSupportPollInFlight) return;
                adminSupportPollInFlight = true;
                try {
                    await loadAdminSupportInbox(true);
                    await refreshAdminSupportConversation();
                } finally {
                    adminSupportPollInFlight = false;
                }
            }, 5000);
        }

        function renderAdminSupportTicketList() {
            const root = document.getElementById('support-ticket-list');
            if (!root) return;
            root.innerHTML = '';
            if (!adminSupportTickets.length) {
                root.innerHTML = '<div class="p-6 text-xs text-slate-500 text-center">No support conversations match this filter.</div>';
                return;
            }
            adminSupportTickets.forEach(ticket => {
                const item = document.createElement('button');
                item.type = 'button';
                item.className = 'w-full text-left p-4 hover:bg-surface/70 transition-colors ' +
                    (ticket.id === activeAdminSupportTicketId ? 'bg-cyan-glow/10 border-l-2 border-cyan-glow' : '');
                const role = ticket.user_role === 'DRIVER' ? 'DRIVER' : 'CUSTOMER';
                const statusClass = ['RESOLVED', 'CLOSED'].includes(String(ticket.status).toUpperCase())
                    ? 'text-emerald-glow' : 'text-amber-glow';
                item.innerHTML =
                    '<div class="flex items-center justify-between gap-2">' +
                        '<span class="text-[10px] font-mono text-cyan-glow">' + role + (ticket.legacy ? ' • LEGACY' : '') + '</span>' +
                        '<span class="text-[10px] font-mono ' + statusClass + '">' + escHtml(ticket.status || 'OPEN') + '</span>' +
                    '</div>' +
                    '<div class="mt-2 text-xs font-bold text-white">' + escHtml(ticket.subject || 'Support request') + '</div>' +
                    '<div class="mt-1 text-[10px] text-slate-400">' + escHtml(ticket.user_name || 'App user') + ' · ' + escHtml(ticket.phone_masked || '') + '</div>' +
                    '<div class="mt-2 text-[11px] text-slate-400 line-clamp-2">' + escHtml(ticket.last_message || 'No message preview') + '</div>' +
                    '<div class="mt-2 flex items-center justify-between"><span class="text-[10px] text-slate-500">' + escHtml(ticket.ticket_number || '') + '</span>' +
                    (Number(ticket.unread_count) > 0 ? '<span class="rounded-full bg-crimson-dim text-crimson-glow text-[10px] px-2 py-0.5">' + Number(ticket.unread_count) + ' new</span>' : '') +
                    '</div>';
                item.addEventListener('click', () => openAdminSupportTicket(ticket.id));
                root.appendChild(item);
            });
        }

        function resetAdminSupportThread() {
            const header = document.getElementById('support-thread-header');
            const messages = document.getElementById('support-thread-messages');
            if (header) header.innerHTML = '<h3 class="text-sm font-bold text-white">Select a conversation</h3><p class="text-xs text-slate-500 mt-1">Customer and driver messages will appear here.</p>';
            if (messages) messages.innerHTML = '<div class="h-full flex items-center justify-center text-xs text-slate-500">Choose a customer or driver ticket from the inbox.</div>';
            const input = document.getElementById('support-reply-input');
            const send = document.getElementById('support-reply-send');
            const status = document.getElementById('support-status-save');
            if (input) input.disabled = true;
            if (send) send.disabled = true;
            if (status) status.disabled = true;
        }

        async function openAdminSupportTicket(ticketId) {
            activeAdminSupportTicketId = ticketId;
            renderAdminSupportTicketList();
            const header = document.getElementById('support-thread-header');
            const messagesRoot = document.getElementById('support-thread-messages');
            if (messagesRoot) messagesRoot.innerHTML = '<div class="text-xs text-slate-500">Loading conversation...</div>';
            try {
                const response = await fetch('/api/v1/admin/support/tickets/' + encodeURIComponent(ticketId), {
                    headers: adminSupportHeaders()
                });
                const detail = await response.json();
                if (!response.ok) throw new Error(detail.detail || 'Could not open support ticket.');
                activeAdminSupportTicket = detail;
                const listItem = adminSupportTickets.find(item => item.id === ticketId) || detail;
                if (header) {
                    header.innerHTML =
                        '<div class="flex flex-col sm:flex-row sm:items-center justify-between gap-2">' +
                        '<div><h3 class="text-sm font-bold text-white">' + escHtml(detail.subject || listItem.subject || 'Support conversation') + '</h3>' +
                        '<p class="text-[10px] text-slate-400 mt-1">' + escHtml(detail.user_name || listItem.user_name || '') + ' · ' + escHtml(detail.user_role || listItem.user_role || '') +
                        ' · ' + escHtml(detail.ticket_number || listItem.ticket_number || '') + '</p></div>' +
                        '<span class="text-[10px] text-cyan-glow font-mono">' + escHtml(detail.category || listItem.category || '') + '</span></div>';
                }
                renderAdminSupportMessages(detail.messages || []);
                const input = document.getElementById('support-reply-input');
                const send = document.getElementById('support-reply-send');
                const status = document.getElementById('support-status-save');
                const statusSelect = document.getElementById('support-status-select');
                if (input) input.disabled = ['RESOLVED', 'CLOSED'].includes(String(detail.status || '').toUpperCase());
                if (send) send.disabled = ['RESOLVED', 'CLOSED'].includes(String(detail.status || '').toUpperCase());
                if (status) status.disabled = Boolean(detail.legacy);
                if (statusSelect) statusSelect.value = detail.status || 'OPEN';
                if (!detail.legacy) {
                    await fetch('/api/v1/admin/support/tickets/' + encodeURIComponent(ticketId) + '/read', {
                        method: 'POST', headers: adminSupportHeaders()
                    });
                    await loadAdminSupportInbox();
                    renderAdminSupportTicketList();
                }
            } catch (error) {
                if (messagesRoot) messagesRoot.innerHTML = '<div class="text-xs text-rose-300">' + escHtml(error.message || 'Unable to open conversation.') + '</div>';
            }
        }

        function renderAdminSupportMessages(messages) {
            const root = document.getElementById('support-thread-messages');
            if (!root) return;
            root.innerHTML = '';
            if (!messages.length) {
                root.innerHTML = '<div class="text-xs text-slate-500">No messages recorded for this ticket.</div>';
                return;
            }
            messages.forEach(message => {
                const role = String(message.sender_role || 'USER').toUpperCase();
                const internal = Boolean(message.is_internal_only);
                const outgoing = role === 'ADMIN';
                const row = document.createElement('div');
                row.className = 'flex ' + (outgoing ? 'justify-end' : 'justify-start');
                row.innerHTML =
                    '<div class="max-w-[88%] rounded-2xl p-3 border ' +
                    (internal ? 'bg-amber-dim/20 border-amber-glow/30' : outgoing ? 'bg-cyan-glow/10 border-cyan-glow/20' : 'bg-surface border-border') + '">' +
                    '<div class="text-[10px] font-mono ' + (internal ? 'text-amber-glow' : outgoing ? 'text-cyan-glow' : 'text-slate-400') + '">' +
                    escHtml(internal ? 'INTERNAL NOTE' : role) + ' · ' + escHtml(String(message.created_at || '').replace('T', ' ').slice(0, 19)) + '</div>' +
                    '<div class="text-xs text-white mt-2 whitespace-pre-wrap break-words">' + escHtml(message.message_text || message.message || '') + '</div></div>';
                root.appendChild(row);
            });
            root.scrollTop = root.scrollHeight;
        }

        async function sendAdminSupportReply() {
            if (!activeAdminSupportTicketId || !activeAdminSupportTicket) return;
            const input = document.getElementById('support-reply-input');
            const internalToggle = document.getElementById('support-internal-note');
            const message = String(input?.value || '').trim();
            if (!message) return;
            const isInternal = Boolean(internalToggle?.checked);
            if (activeAdminSupportTicket.legacy && isInternal) {
                showToast('Internal notes are not supported for historical driver tickets.', 'error');
                return;
            }
            const send = document.getElementById('support-reply-send');
            if (send) send.disabled = true;
            try {
                const endpoint = activeAdminSupportTicket.legacy
                    ? '/api/v1/admin/support/legacy-driver-tickets/' + encodeURIComponent(activeAdminSupportTicket.legacy_driver_ticket_id) + '/reply'
                    : '/api/v1/admin/support/tickets/' + encodeURIComponent(activeAdminSupportTicketId) + '/messages';
                const payload = activeAdminSupportTicket.legacy
                    ? { message_text: message, status: 'IN_REVIEW' }
                    : { message_text: message, is_internal_only: isInternal };
                const response = await fetch(endpoint, {
                    method: 'POST', headers: adminSupportHeaders(true), body: JSON.stringify(payload)
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.detail || 'Reply was not sent.');
                input.value = '';
                if (internalToggle) internalToggle.checked = false;
                await openAdminSupportTicket(activeAdminSupportTicketId);
                await loadAdminSupportInbox();
                showToast(isInternal ? 'Internal note added.' : 'Support reply sent.', 'success');
            } catch (error) {
                showToast(error.message || 'Could not send support reply.', 'error');
            } finally {
                if (send) send.disabled = false;
            }
        }

        async function updateAdminSupportStatus() {
            if (!activeAdminSupportTicketId || !activeAdminSupportTicket || activeAdminSupportTicket.legacy) return;
            const status = document.getElementById('support-status-select')?.value || 'OPEN';
            try {
                const response = await fetch(
                    '/api/v1/admin/support/tickets/' + encodeURIComponent(activeAdminSupportTicketId) + '/status?status_val=' + encodeURIComponent(status),
                    { method: 'PUT', headers: adminSupportHeaders() }
                );
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.detail || 'Ticket status update failed.');
                await openAdminSupportTicket(activeAdminSupportTicketId);
                await loadAdminSupportInbox();
                showToast('Support ticket status updated.', 'success');
            } catch (error) {
                showToast(error.message || 'Could not update ticket status.', 'error');
            }
        }

        async function loadGiftCards() {
            try {
                const statusFilter = document.getElementById('gc-filter-status')?.value || '';
                const searchQuery = document.getElementById('gc-search-query')?.value || '';
                let url = '/api/v1/gift-cards/admin/overview?limit=50';
                if (statusFilter) url += `&status_filter=${encodeURIComponent(statusFilter)}`;
                if (searchQuery) url += `&search=${encodeURIComponent(searchQuery)}`;

                const headers = {};
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;

                const res = await fetch(url, { headers });
                if (!res.ok) return;
                const data = await res.json();

                // Stats
                if (data.summary) {
                    const elIssued = document.getElementById('gc-stat-issued');
                    const elLiab = document.getElementById('gc-stat-liability');
                    const elRed = document.getElementById('gc-stat-redeemed');
                    const elCount = document.getElementById('gc-stat-count');
                    if (elIssued) elIssued.innerText = `₹${(data.summary.total_issued_rupees || 0).toFixed(2)}`;
                    if (elLiab) elLiab.innerText = `₹${(data.summary.active_liability_rupees || 0).toFixed(2)}`;
                    if (elRed) elRed.innerText = `₹${(data.summary.total_redeemed_rupees || 0).toFixed(2)}`;
                    if (elCount) elCount.innerText = data.summary.total_records || 0;
                }

                // Table
                const tbody = document.getElementById('giftcards-table-body');
                if (!tbody) return;
                tbody.innerHTML = '';

                const list = data.gift_cards || [];
                if (list.length === 0) {
                    tbody.innerHTML = `<tr><td colspan="8" class="py-6 text-center text-slate-500 font-mono">No gift cards matching query.</td></tr>`;
                    return;
                }

                list.forEach(c => {
                    const tr = document.createElement('tr');
                    tr.className = 'hover:bg-surface/50 transition-colors';

                    let statusBadge = '<span class="px-2 py-0.5 rounded-md bg-amber-dim text-amber-glow font-mono text-[10px] font-bold">ACTIVE</span>';
                    if (c.status === 'REDEEMED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-emerald-dim text-emerald-glow font-mono text-[10px] font-bold">REDEEMED</span>';
                    if (c.status === 'CANCELLED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-crimson-dim text-crimson-glow font-mono text-[10px] font-bold">CANCELLED</span>';
                    if (c.status === 'EXPIRED') statusBadge = '<span class="px-2 py-0.5 rounded-md bg-slate-800 text-slate-400 font-mono text-[10px] font-bold">EXPIRED</span>';

                    tr.innerHTML = `
                        <td class="py-3 px-4 font-mono font-bold text-white">${escHtml(c.masked_code || '')}</td>
                        <td class="py-3 px-4"><span class="px-2 py-0.5 rounded bg-surface border border-border text-[10px] text-slate-300 font-bold">${escHtml(c.card_design || 'ROYAL_GOLD')}</span></td>
                        <td class="py-3 px-4 font-mono text-white">₹${(Number(c.initial_value_rupees) || 0).toFixed(2)}</td>
                        <td class="py-3 px-4 font-mono font-bold text-cyan-glow">₹${(Number(c.remaining_value_rupees) || 0).toFixed(2)}</td>
                        <td class="py-3 px-4 text-slate-300">${escHtml(c.recipient_name || c.recipient_phone || 'General Commuter')}</td>
                        <td class="py-3 px-4">${statusBadge}</td>
                        <td class="py-3 px-4 text-slate-400 text-[10px]">${escHtml((c.expires_at || '').slice(0, 10))}</td>
                        <td class="py-3 px-4 text-right">
                            ${c.status === 'ACTIVE' ? `
                                <button type="button" data-gc-cancel class="px-2.5 py-1 rounded-lg bg-crimson-dim hover:bg-crimson-glow/20 border border-crimson-glow/30 text-crimson-glow text-[11px] font-bold transition-all">
                                    Void / Cancel
                                </button>
                            ` : `<span class="text-[10px] text-slate-600 font-mono">—</span>`}
                        </td>
                    `;
                    tr.querySelector('[data-gc-cancel]')?.addEventListener('click', () => adminCancelGiftCard(c.id));
                    tbody.appendChild(tr);
                });
                lucide.createIcons();
            } catch (err) {
                console.error('Error loading gift cards:', err);
            }
        }

        async function loadAudioSessions() {
            try {
                const res = await fetch('/api/v1/admin/audio-recordings');
                const tbody = document.getElementById('audio-sessions-tbody');
                if (!res.ok) {
                    tbody.innerHTML = '<tr><td colspan="7" class="p-6 text-center text-slate-500">Unable to load audio sessions.</td></tr>';
                    return;
                }
                const sessions = await res.json();
                if (!sessions || sessions.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="7" class="p-6 text-center text-slate-500">No recorded safety sessions available.</td></tr>';
                    return;
                }
                tbody.innerHTML = '';
                sessions.forEach(s => {
                    const tr = document.createElement('tr');
                    tr.className = 'border-b border-border/50 hover:bg-slate-900/30';
                    tr.innerHTML = `
                        <td class="p-3.5 font-mono text-cyan-glow">${escHtml(String(s.session_id || '').substring(0, 16))}...</td>
                        <td class="p-3.5 font-mono">${escHtml(String(s.ride_id || '').substring(0, 8))}...</td>
                        <td class="p-3.5"><span class="px-2 py-0.5 rounded text-[10px] bg-slate-800 text-slate-300">${escHtml(s.recording_status || '')}</span></td>
                        <td class="p-3.5">${Math.round(Number(s.total_duration_seconds) || 0)}s</td>
                        <td class="p-3.5 font-mono">${escHtml(s.total_segments ?? 0)}</td>
                        <td class="p-3.5 text-slate-400">${escHtml(new Date(s.created_at).toLocaleString())}</td>
                        <td class="p-3.5 text-right">
                            <button type="button" data-audio-play class="px-3 py-1 bg-crimson-glow/20 border border-crimson-glow/40 text-crimson-glow hover:bg-crimson-glow/30 rounded-lg text-xs font-semibold">
                                ▶ Authorize & Play
                            </button>
                        </td>
                    `;
                    tr.querySelector('[data-audio-play]')?.addEventListener('click', () => requestPlaybackPrompt(s.session_id));
                    tbody.appendChild(tr);
                });
            } catch (e) {
                console.error("Failed to load audio sessions", e);
            }
        }

        async function requestPlaybackPrompt(sessionId) {
            const reason = prompt("STATUTORY REQUIREMENT (DPDP Act):\nEnter formal justification for listening to this encrypted in-cabin audio recording (min 10 characters):");
            if (!reason || reason.trim().length < 10) {
                alert("Authorization denied: A valid reason of at least 10 characters is legally mandatory.");
                return;
            }
            try {
                const detailRes = await fetch(`/api/v1/admin/audio-recordings/${sessionId}`);
                const details = await detailRes.json();
                if (!details.segments || details.segments.length === 0) {
                    alert("No audio segments uploaded for this session.");
                    return;
                }
                const segmentId = details.segments[0].id;
                const playRes = await fetch(`/api/v1/admin/audio-recordings/${sessionId}/playback`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ segment_id: segmentId, justification_reason: reason.trim() })
                });
                const playData = await playRes.json();
                if (!playRes.ok) throw new Error(playData.detail || "Playback authorization failed");

                document.getElementById('audio-player-dock').classList.remove('hidden');
                document.getElementById('player-session-id').innerText = sessionId;
                const player = document.getElementById('html5-audio-player');
                player.src = playData.playback_url || playData.download_url || playData.authorized_playback_url || '';
                player.play();
            } catch (err) {
                alert("Playback error: " + err.message);
            }
        }
        function closeAudioPlayer() {
            const player = document.getElementById('html5-audio-player');
            player.pause();
            player.src = "";
            document.getElementById('audio-player-dock').classList.add('hidden');
        }

        async function adminCancelGiftCard(giftCardId) {
            const reason = prompt('Enter statutory reason for administrative cancellation / chargeback:');
            if (!reason || reason.trim().length < 5) {
                if (reason) alert('Reason must be at least 5 characters.');
                return;
            }
            try {
                const headers = { 'Content-Type': 'application/json' };
                if (STATE.adminToken) headers['Authorization'] = `Bearer ${STATE.adminToken}`;

                const res = await fetch(`/api/v1/gift-cards/admin/${encodeURIComponent(giftCardId)}/cancel`, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ reason: reason.trim() })
                });
                if (res.ok) {
           
                    showToast('Gift card cancellation completed.');
                    loadGiftCards();
                } else {
                    const body = await res.json().catch(() => ({}));
                    showToast(body.detail || 'Unable to cancel gift card.', 'error');
                }
            } catch (err) {
                console.error('adminCancelGiftCard failed:', err);
                showToast('Unable to cancel gift card. Please retry.', 'error');
            }
        }

        // Explicitly expose inline HTML tab handlers on the browser global.
        // This also keeps onclick handlers working if this script is later
        // changed to module scope.
        window.switchTab = switchTab;
