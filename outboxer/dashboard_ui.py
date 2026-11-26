def get_dashboard_html() -> str:
    return """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>outboxer — Webhook Platform</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://unpkg.com/vue@3/dist/vue.global.prod.js"></script>
    <style>
        body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
    </style>
</head>
<body class="bg-gray-900 text-gray-100 min-h-screen">
<div id="app" class="max-w-7xl mx-auto px-4 py-8">
    <header class="flex justify-between items-center mb-8 border-b border-gray-800 pb-4">
        <div>
            <h1 class="text-2xl font-bold tracking-tight text-white flex items-center gap-2">
                <span class="w-3 h-3 rounded-full bg-emerald-500 animate-pulse"></span>
                outboxer
            </h1>
            <p class="text-sm text-gray-400">Reliable Webhook Delivery & Event Management Platform</p>
        </div>
        <div class="flex items-center gap-3">
            <input type="text" v-model="apiKey" placeholder="Paste Tenant API Key"
                class="bg-gray-800 border border-gray-700 px-3 py-1.5 rounded text-sm text-gray-200 focus:outline-none focus:border-indigo-500 w-64" />
            <button @click="refreshAll" class="bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 rounded text-sm font-medium transition">
                Refresh
            </button>
        </div>
    </header>

    <!-- Metrics Cards -->
    <div class="grid grid-cols-1 md:grid-cols-4 gap-4 mb-8">
        <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-4">
            <div class="text-xs text-gray-400 uppercase tracking-wider font-semibold">Total Deliveries</div>
            <div class="text-2xl font-bold mt-1 text-white">{{ deliveries.length }}</div>
        </div>
        <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-4">
            <div class="text-xs text-gray-400 uppercase tracking-wider font-semibold">Successful (2xx)</div>
            <div class="text-2xl font-bold mt-1 text-emerald-400">
                {{ deliveries.filter(d => d.status === 'success').length }}
            </div>
        </div>
        <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-4">
            <div class="text-xs text-gray-400 uppercase tracking-wider font-semibold">In Flight / Retrying</div>
            <div class="text-2xl font-bold mt-1 text-amber-400">
                {{ deliveries.filter(d => ['pending', 'processing'].includes(d.status)).length }}
            </div>
        </div>
        <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-4">
            <div class="text-xs text-gray-400 uppercase tracking-wider font-semibold">Dead Letter / Failed</div>
            <div class="text-2xl font-bold mt-1 text-rose-400 flex items-center justify-between">
                <span>{{ deliveries.filter(d => ['dead_letter', 'failed'].includes(d.status)).length }}</span>
                <button v-if="deliveries.filter(d => ['dead_letter', 'failed'].includes(d.status)).length > 0"
                    @click="replayAllFailed" class="text-xs bg-rose-500/20 text-rose-300 hover:bg-rose-500/30 px-2 py-1 rounded">
                    Replay All
                </button>
            </div>
        </div>
    </div>

    <!-- Main Grid -->
    <div class="grid grid-cols-1 lg:grid-cols-3 gap-8">
        <!-- Left: Quick Actions -->
        <div class="space-y-6">
            <!-- Provision Tenant -->
            <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-5">
                <h2 class="text-base font-semibold text-white mb-3">1. Provision New Tenant</h2>
                <div class="space-y-3">
                    <input type="text" v-model="newTenantName" placeholder="Tenant Name (e.g. Acme Corp)"
                        class="w-full bg-gray-900 border border-gray-700 px-3 py-1.5 rounded text-sm text-gray-200" />
                    <button @click="createTenant" class="w-full bg-emerald-600 hover:bg-emerald-500 px-3 py-1.5 rounded text-sm font-medium transition">
                        Create Tenant & Get Key
                    </button>
                </div>
            </div>

            <!-- Register Endpoint -->
            <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-5">
                <h2 class="text-base font-semibold text-white mb-3">2. Register Webhook Endpoint</h2>
                <div class="space-y-3">
                    <input type="text" v-model="newEndpointUrl" placeholder="https://api.example.com/webhooks"
                        class="w-full bg-gray-900 border border-gray-700 px-3 py-1.5 rounded text-sm text-gray-200" />
                    <input type="text" v-model="newEndpointEvents" placeholder="Event types (comma-separated, default *)"
                        class="w-full bg-gray-900 border border-gray-700 px-3 py-1.5 rounded text-sm text-gray-200" />
                    <button @click="createEndpoint" class="w-full bg-blue-600 hover:bg-blue-500 px-3 py-1.5 rounded text-sm font-medium transition">
                        Register Endpoint
                    </button>
                </div>
            </div>

            <!-- Publish Event -->
            <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-5">
                <h2 class="text-base font-semibold text-white mb-3">3. Publish Event (Transactional Outbox)</h2>
                <div class="space-y-3">
                    <input type="text" v-model="newEventTopic" placeholder="Event Type (e.g. invoice.paid)"
                        class="w-full bg-gray-900 border border-gray-700 px-3 py-1.5 rounded text-sm text-gray-200" />
                    <input type="text" v-model="newEventIdempotency" placeholder="Idempotency Key (optional)"
                        class="w-full bg-gray-900 border border-gray-700 px-3 py-1.5 rounded text-sm text-gray-200" />
                    <textarea v-model="newEventPayload" rows="3" placeholder='{"amount": 4200, "currency": "usd"}'
                        class="w-full bg-gray-900 border border-gray-700 px-3 py-1.5 rounded text-sm text-gray-200 font-mono"></textarea>
                    <button @click="publishEvent" class="w-full bg-purple-600 hover:bg-purple-500 px-3 py-1.5 rounded text-sm font-medium transition">
                        Ingest Event
                    </button>
                </div>
            </div>
        </div>

        <!-- Right: Deliveries Stream & Inspection -->
        <div class="lg:col-span-2 space-y-6">
            <!-- Registered Endpoints -->
            <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-5">
                <h2 class="text-base font-semibold text-white mb-3">Active Endpoints</h2>
                <div v-if="endpoints.length === 0" class="text-sm text-gray-500">No endpoints registered yet.</div>
                <div v-else class="divide-y divide-gray-800">
                    <div v-for="ep in endpoints" :key="ep.id" class="py-2.5 flex justify-between items-center text-sm">
                        <div class="overflow-hidden">
                            <div class="font-mono text-gray-200 truncate">{{ ep.url }}</div>
                            <div class="text-xs text-gray-400 flex gap-2 mt-0.5">
                                <span>ID: {{ ep.id }}</span>
                                <span>•</span>
                                <span>Concurrency: {{ ep.max_concurrency }}</span>
                                <span>•</span>
                                <span>Subscribed: {{ ep.event_types.join(', ') }}</span>
                            </div>
                        </div>
                        <button @click="deleteEndpoint(ep.id)" class="text-xs text-rose-400 hover:text-rose-300 ml-4">
                            Remove
                        </button>
                    </div>
                </div>
            </div>

            <!-- Deliveries Table -->
            <div class="bg-gray-800/60 border border-gray-800 rounded-lg p-5">
                <div class="flex justify-between items-center mb-4">
                    <h2 class="text-base font-semibold text-white">Delivery History & Replay</h2>
                    <select v-model="statusFilter" @change="fetchDeliveries"
                        class="bg-gray-900 border border-gray-700 text-xs px-2.5 py-1 rounded text-gray-200">
                        <option value="">All Statuses</option>
                        <option value="pending">Pending</option>
                        <option value="processing">Processing</option>
                        <option value="success">Success</option>
                        <option value="failed">Failed</option>
                        <option value="dead_letter">Dead Letter</option>
                    </select>
                </div>

                <div v-if="deliveries.length === 0" class="text-sm text-gray-500 py-6 text-center">
                    No webhook deliveries found.
                </div>
                <div v-else class="overflow-x-auto">
                    <table class="w-full text-left text-xs text-gray-300">
                        <thead class="bg-gray-900/50 text-gray-400 uppercase tracking-wider font-semibold border-b border-gray-800">
                            <tr>
                                <th class="p-2.5">ID</th>
                                <th class="p-2.5">Status</th>
                                <th class="p-2.5">Attempts</th>
                                <th class="p-2.5">Next / Last Error</th>
                                <th class="p-2.5 text-right">Actions</th>
                            </tr>
                        </thead>
                        <tbody class="divide-y divide-gray-800">
                            <tr v-for="d in deliveries" :key="d.id" class="hover:bg-gray-800/30">
                                <td class="p-2.5 font-mono text-gray-400">{{ d.id }}</td>
                                <td class="p-2.5">
                                    <span :class="{
                                        'px-2 py-0.5 rounded text-[11px] font-medium': true,
                                        'bg-emerald-500/20 text-emerald-300': d.status === 'success',
                                        'bg-amber-500/20 text-amber-300': d.status === 'pending' || d.status === 'processing',
                                        'bg-rose-500/20 text-rose-300': d.status === 'failed' || d.status === 'dead_letter',
                                    }">
                                        {{ d.status }}
                                    </span>
                                </td>
                                <td class="p-2.5">{{ d.attempt_count }} / {{ d.max_attempts }}</td>
                                <td class="p-2.5 max-w-xs truncate text-gray-400">
                                    {{ d.last_error || (d.status === 'pending' ? 'Scheduled: ' + d.next_attempt_at : 'Delivered') }}
                                </td>
                                <td class="p-2.5 text-right space-x-2">
                                    <button @click="inspectAttempts(d.id)" class="text-indigo-400 hover:text-indigo-300 underline">
                                        Logs
                                    </button>
                                    <button @click="replayDelivery(d.id)" class="text-emerald-400 hover:text-emerald-300 underline">
                                        Replay
                                    </button>
                                </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
            </div>

            <!-- Attempt Logs Modal / Panel -->
            <div v-if="selectedDeliveryId" class="bg-gray-800/80 border border-gray-700 rounded-lg p-5">
                <div class="flex justify-between items-center mb-3">
                    <h3 class="text-sm font-semibold text-white">Attempt Audit Logs for {{ selectedDeliveryId }}</h3>
                    <button @click="selectedDeliveryId = null" class="text-xs text-gray-400 hover:text-gray-200">Close</button>
                </div>
                <div v-if="attempts.length === 0" class="text-xs text-gray-500">No attempts logged yet.</div>
                <div v-else class="space-y-2">
                    <div v-for="att in attempts" :key="att.id" class="p-2.5 bg-gray-900 rounded border border-gray-800 text-xs">
                        <div class="flex justify-between font-mono">
                            <span class="text-indigo-400">Attempt #{{ att.attempt_number }}</span>
                            <span :class="att.status_code && att.status_code < 300 ? 'text-emerald-400' : 'text-rose-400'">
                                HTTP {{ att.status_code || 'ERR' }} ({{ att.latency_ms }}ms)
                            </span>
                        </div>
                        <div v-if="att.error_message" class="text-rose-300 mt-1 font-mono">Error: {{ att.error_message }}</div>
                        <div v-if="att.response_body" class="text-gray-400 mt-1 font-mono text-[11px] truncate">Response: {{ att.response_body }}</div>
                    </div>
                </div>
            </div>
        </div>
    </div>
</div>

<script>
const { createApp, ref, onMounted } = Vue;

createApp({
    setup() {
        const apiKey = ref(localStorage.getItem('outboxer_api_key') || '');
        const newTenantName = ref('');
        const newEndpointUrl = ref('');
        const newEndpointEvents = ref('*');
        const newEventTopic = ref('order.created');
        const newEventIdempotency = ref('');
        const newEventPayload = ref('{\\n  "order_id": "ord_9901",\\n  "amount": 4900,\\n  "customer": "customer@example.com"\\n}');
        const endpoints = ref([]);
        const deliveries = ref([]);
        const statusFilter = ref('');
        const selectedDeliveryId = ref(null);
        const attempts = ref([]);

        const headers = () => ({
            'Content-Type': 'application/json',
            'X-API-Key': apiKey.value
        });

        const fetchEndpoints = async () => {
            if (!apiKey.value) return;
            try {
                const res = await fetch('/v1/endpoints', { headers: headers() });
                if (res.ok) endpoints.value = await res.json();
            } catch (e) { console.error(e); }
        };

        const fetchDeliveries = async () => {
            if (!apiKey.value) return;
            try {
                let url = '/v1/deliveries';
                if (statusFilter.value) url += `?status=${statusFilter.value}`;
                const res = await fetch(url, { headers: headers() });
                if (res.ok) deliveries.value = await res.json();
            } catch (e) { console.error(e); }
        };

        const refreshAll = async () => {
            await fetchEndpoints();
            await fetchDeliveries();
        };

        const createTenant = async () => {
            if (!newTenantName.value) return alert('Enter tenant name');
            const res = await fetch('/v1/tenants', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: newTenantName.value })
            });
            const data = await res.json();
            apiKey.value = data.api_key;
            localStorage.setItem('outboxer_api_key', data.api_key);
            alert(`Tenant created! Saved API Key: ${data.api_key}`);
            await refreshAll();
        };

        const createEndpoint = async () => {
            if (!newEndpointUrl.value) return alert('Enter endpoint URL');
            const event_types = newEndpointEvents.value.split(',').map(s => s.trim()).filter(Boolean);
            const res = await fetch('/v1/endpoints', {
                method: 'POST',
                headers: headers(),
                body: JSON.stringify({ url: newEndpointUrl.value, event_types })
            });
            if (res.ok) {
                newEndpointUrl.value = '';
                await fetchEndpoints();
            } else {
                const err = await res.json();
                alert(`Error registering endpoint: ${err.detail}`);
            }
        };

        const deleteEndpoint = async (id) => {
            if (!confirm('Remove this endpoint?')) return;
            await fetch(`/v1/endpoints/${id}`, { method: 'DELETE', headers: headers() });
            await fetchEndpoints();
        };

        const publishEvent = async () => {
            try {
                const payloadObj = JSON.parse(newEventPayload.value);
                const res = await fetch('/v1/events', {
                    method: 'POST',
                    headers: headers(),
                    body: JSON.stringify({
                        event_type: newEventTopic.value,
                        payload: payloadObj,
                        idempotency_key: newEventIdempotency.value || undefined
                    })
                });
                if (res.ok) {
                    await fetchDeliveries();
                } else {
                    const err = await res.json();
                    alert(`Publish error: ${err.detail}`);
                }
            } catch (e) {
                alert('Invalid JSON in payload: ' + e.message);
            }
        };

        const inspectAttempts = async (deliveryId) => {
            selectedDeliveryId.value = deliveryId;
            const res = await fetch(`/v1/deliveries/${deliveryId}/attempts`, { headers: headers() });
            if (res.ok) attempts.value = await res.json();
        };

        const replayDelivery = async (deliveryId) => {
            const res = await fetch(`/v1/deliveries/${deliveryId}/replay`, {
                method: 'POST',
                headers: headers()
            });
            if (res.ok) {
                await fetchDeliveries();
            } else {
                alert('Failed to replay delivery');
            }
        };

        const replayAllFailed = async () => {
            const res = await fetch('/v1/replay-batch', {
                method: 'POST',
                headers: headers(),
                body: JSON.stringify({})
            });
            if (res.ok) {
                const data = await res.json();
                alert(data.message);
                await fetchDeliveries();
            }
        };

        onMounted(() => {
            if (apiKey.value) refreshAll();
            setInterval(() => {
                if (apiKey.value) fetchDeliveries();
            }, 2000);
        });

        return {
            apiKey, newTenantName, newEndpointUrl, newEndpointEvents,
            newEventTopic, newEventIdempotency, newEventPayload,
            endpoints, deliveries, statusFilter, selectedDeliveryId, attempts,
            createTenant, createEndpoint, deleteEndpoint, publishEvent,
            inspectAttempts, replayDelivery, replayAllFailed, refreshAll, fetchDeliveries
        };
    }
}).mount('#app');
</script>
</body>
</html>
"""
