const _originalFetch = window.fetch.bind(window);
window.fetch = async function fetchWithSessionCheck(...args) {
    const response = await _originalFetch(...args);
    if (response.status === 401) {
        window.location.href = '/login';
        return new Promise(() => {});
    }
    return response;
};

document.getElementById('logout-btn').addEventListener('click', async () => {
    try {
        await fetch('/api/auth/logout', { method: 'POST' });
    } finally {
        window.location.href = '/login';
    }
});

// --- общие утилиты ---

const ROLE_TITLES = { barrier: 'барьерный', node: 'узловой', pass: 'проходной' };
const TYPE_TITLES = { bridge: 'мост', station: 'станция', stretch: 'перегон', tunnel: 'тоннель', other: 'объект' };
const STATUS_TITLES = { intact: 'Цел', damaged: 'Поражён', in_repair: 'В ремонте', restored: 'Восстановлен' };
const CLASS_COLORS = ['#c0392b', '#e67e22', '#d4ac0d', '#2980b9', '#7f8c8d', '#95a5a6'];

function showError(message) {
    alert(`Ошибка: ${message}`);
}

function esc(text) {
    const div = document.createElement('div');
    div.textContent = String(text ?? '');
    return div.innerHTML;
}

function fmt(value, digits = 1) {
    return Number(value).toLocaleString('ru-RU', { maximumFractionDigits: digits });
}

async function request(url, options = {}) {
    let response;
    try {
        response = await fetch(url, options);
    } catch (error) {
        showError(`не удалось связаться с сервером (${error.message})`);
        return null;
    }
    if (!response.ok) {
        const errorBody = await response.json().catch(() => ({}));
        const detail = typeof errorBody.detail === 'string' ? errorBody.detail : JSON.stringify(errorBody.detail);
        showError(detail || `сервер вернул статус ${response.status}`);
        return null;
    }
    return response.json();
}

function jsonOptions(method, body) {
    return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

// --- вкладки ---

document.querySelectorAll('.tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('is-active', b === btn));
        document.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('is-active', p.dataset.panel === btn.dataset.tab));
    });
});

// --- карта ---

const map = L.map('map').setView([55.6, 38.2], 9);
map.attributionControl.setPrefix(false);
const tileLayer = L.tileLayer('/tiles/{z}/{x}/{y}.png?v=2', { minZoom: 2, maxZoom: 18, attribution: 'СППР ТП · © OpenStreetMap' }).addTo(map);
const objectsLayer = L.layerGroup().addTo(map);
const brigadesLayer = L.layerGroup().addTo(map);
const routesLayer = L.layerGroup().addTo(map);
const depotLayer = L.layerGroup().addTo(map);
const hazardLayer = L.layerGroup().addTo(map);
const zonesLayer = L.layerGroup().addTo(map);
const suitLayer = L.layerGroup().addTo(map);
const HAZARD_TITLES = { chemical: 'химический', radiation: 'радиационный', dam: 'плотина', ammo: 'боеприпасы', fuel: 'топливо', other: 'другое' };
const mapContainer = document.getElementById('map');

let objects = [];
let brigades = [];
let plan = null;
let depotResult = null;

function fitAll() {
    map.invalidateSize();
    const points = [...objects.map((o) => [o.lat, o.lng]), ...brigades.map((b) => [b.lat, b.lng])];
    if (points.length > 0) {
        map.fitBounds(points, { padding: [40, 40], maxZoom: 13 });
    }
}

// если панель с картой была скрыта при загрузке, Leaflet считает её размер нулевым
let mapWasHidden = mapContainer.offsetWidth === 0;
new ResizeObserver(() => {
    map.invalidateSize();
    if (mapWasHidden && mapContainer.offsetWidth > 0) {
        mapWasHidden = false;
        fitAll();
    } else if (mapContainer.offsetWidth === 0) {
        mapWasHidden = true;
    }
}).observe(mapContainer);

// --- загрузка и план ---

async function loadAll({ fit = false } = {}) {
    const [objs, brs] = await Promise.all([request('/api/objects'), request('/api/brigades')]);
    if (!objs || !brs) {
        return;
    }
    objects = objs;
    brigades = brs;
    await calculatePlan();
    if (fit) {
        fitAll();
    }
}

async function calculatePlan() {
    const deadline = parseFloat(document.getElementById('plan-deadline').value);
    const params = Number.isFinite(deadline) && deadline > 0 ? `?deadline_days=${deadline}` : '';
    const result = await request(`/api/plan${params}`);
    if (!result) {
        return;
    }
    plan = result;
    render();
}

function render() {
    const queued = new Map((plan?.queue || []).map((item) => [item.id, item]));
    renderSummary();
    renderMap(queued);
    renderTable(queued);
    renderBrigadesList();
    onSituationChanged();
}

function renderSummary() {
    const summary = document.getElementById('plan-summary');
    const brigadesBox = document.getElementById('plan-brigades');
    if (!plan || plan.queue.length === 0) {
        summary.innerHTML = '<div class="queue-note">Поражённых объектов нет — план пуст.</div>';
        brigadesBox.innerHTML = '';
        return;
    }
    const active = plan.brigades.filter((b) => b.active).length;
    let verdict;
    if (active === 0) {
        verdict = '<div class="coverage-item fail">Нет боеспособных бригад — восстанавливать некому. Добавьте бригады на вкладке «Бригады».</div>';
    } else if (plan.feasible) {
        verdict = `<div class="coverage-item ok">Успеваем: движение откроется через ${fmt(plan.opening_days)} сут (срок ${fmt(plan.deadline_days)} сут).</div>`;
    } else {
        verdict = `<div class="coverage-item fail">Не успеваем: в срок ${fmt(plan.deadline_days)} сут укладываются ${plan.queue.length - plan.deferred.length} из ${plan.queue.length} объектов. Полное восстановление — ${fmt(plan.opening_days)} сут. В план входят самые важные, остальные отложены.</div>`;
    }
    const consistency = plan.consistent
        ? `<div class="queue-note">Согласованность экспертов W = ${fmt(plan.kendall_w, 2)} &gt; 0,5 — веса надёжны.</div>`
        : `<div class="coverage-item fail">W = ${fmt(plan.kendall_w, 2)} ≤ 0,5 — эксперты не согласны, очереди доверять нельзя.</div>`;
    const hazardHtml = (plan.hazard_warnings || [])
        .map((w) => `<div class="coverage-item fail">⚠ ${esc(w.name)} находится в красной зоне объекта «${esc(w.hazard)}» (${fmt(w.distance_km)} км при радиусе ${fmt(w.radius_km)} км) — вывести личный состав.</div>`)
        .join('');
    summary.innerHTML = verdict + consistency + hazardHtml;

    brigadesBox.innerHTML = plan.brigades
        .map((b) => {
            const tasks = b.tasks.length
                ? b.tasks.map((t) => `<li class="${t.in_time ? '' : 'late'}">${t.position}. ${esc(t.name)} — ${fmt(t.start_days)}–${fmt(t.finish_days)} сут${t.in_time ? '' : ' (за сроком)'}</li>`).join('')
                : '<li class="cell-sub">задач нет</li>';
            const state = b.active ? `${fmt(b.strength, 0)} %` : 'небоеспособна';
            return `<div class="brigade-plan"><b>${esc(b.name)}</b> <span class="cell-sub">(${state}, ${fmt(b.effective_productivity, 0)} чел·ч/сут)</span><ol>${tasks}</ol></div>`;
        })
        .join('');
}

function rankIcon(item) {
    if (!item) {
        return L.divIcon({ className: 'rank-marker rank-marker-idle', html: '', iconSize: [14, 14] });
    }
    const color = CLASS_COLORS[Math.min(item.klass, CLASS_COLORS.length) - 1];
    return L.divIcon({
        className: `rank-marker${item.in_time ? '' : ' rank-marker-late'}`,
        html: `<span style="background:${color}">${item.position}</span>`,
        iconSize: [28, 28],
    });
}

function brigadeIcon(brigade, index) {
    const dead = brigade.strength <= 0;
    return L.divIcon({
        className: `brigade-marker${dead ? ' brigade-marker-dead' : ''}`,
        html: `<span>Б${index + 1}</span><small>${fmt(brigade.strength, 0)}%</small>`,
        iconSize: [34, 34],
    });
}

function renderMap(queued) {
    objectsLayer.clearLayers();
    brigadesLayer.clearLayers();
    routesLayer.clearLayers();

    for (const obj of objects) {
        const item = queued.get(obj.id);
        const lines = [
            `<b>${esc(obj.name)}</b>`,
            `${TYPE_TITLES[obj.obj_type]}, ${ROLE_TITLES[obj.role]}`,
            `Груз: ${fmt(obj.cargo)} млн т·км/км, трудоёмкость: ${fmt(obj.labor, 0)} чел·ч`,
            `Состояние: ${STATUS_TITLES[obj.status]}`,
        ];
        if (item) {
            lines.unshift(`<b>№ ${item.position} в очереди</b>`);
            lines.push(esc(item.reason));
            lines.push(item.brigade ? `${esc(item.brigade)}: ${fmt(item.start_days)}–${fmt(item.finish_days)} сут${item.in_time ? '' : ' (за сроком)'}` : 'Бригада не назначена');
        }
        L.marker([obj.lat, obj.lng], { icon: rankIcon(item), zIndexOffset: item ? 1000 - item.position : 0 })
            .bindPopup(lines.join('<br>'))
            .addTo(objectsLayer);
    }

    hazardLayer.clearLayers();
    for (const obj of objects.filter((o) => o.hazard)) {
        if (obj.hazard_radius_km > 0) {
            L.circle([obj.lat, obj.lng], { radius: obj.hazard_radius_km * 1000, color: '#8e1b1b', weight: 1.5, dashArray: '4 4', fillColor: '#c0392b', fillOpacity: 0.12 })
                .bindPopup(`<b>${esc(obj.name)}</b><br>Опасный объект (${HAZARD_TITLES[obj.hazard_type] || 'другое'}).<br>Красная зона R = ${fmt(obj.hazard_radius_km)} км: ни людей, ни складов.`)
                .addTo(hazardLayer);
        }
        L.marker([obj.lat, obj.lng], { icon: L.divIcon({ className: 'hazard-marker', html: '<span>☢</span>', iconSize: [22, 22], iconAnchor: [11, 30] }), interactive: false }).addTo(hazardLayer);
    }

    brigades.forEach((b, index) => {
        const marker = L.marker([b.lat, b.lng], { icon: brigadeIcon(b, index), draggable: true, zIndexOffset: 2000 })
            .bindPopup(`<b>${esc(b.name)}</b><br>Боеспособность: ${fmt(b.strength, 0)} %<br>${fmt(b.productivity, 0)} чел·ч/сут при 100 %<br><i>Маркер можно перетащить</i>`)
            .addTo(brigadesLayer);
        marker.on('dragend', async () => {
            const { lat, lng } = marker.getLatLng();
            if (await request(`/api/brigades/${b.id}`, jsonOptions('PATCH', { lat, lng }))) {
                await loadAll();
            }
        });
    });

    // маршрут бригады: тёмный — задачи в срок, красный — за сроком
    for (const b of plan?.brigades || []) {
        let prev = [b.lat, b.lng];
        for (const t of b.tasks) {
            L.polyline([prev, [t.lat, t.lng]], { color: t.in_time ? '#2c3e50' : '#c0392b', weight: 2, dashArray: '6 6', opacity: 0.8 }).addTo(routesLayer);
            prev = [t.lat, t.lng];
        }
    }
}

function renderTable(queued) {
    const sorted = [...objects].sort((a, b) => {
        const pa = queued.get(a.id)?.position ?? Infinity;
        const pb = queued.get(b.id)?.position ?? Infinity;
        return pa - pb || a.id - b.id;
    });
    const body = document.getElementById('objects-table-body');
    body.innerHTML = '';
    for (const obj of sorted) {
        const item = queued.get(obj.id);
        const row = document.createElement('tr');
        if (item && !item.in_time) {
            row.classList.add('row-late');
        }
        if (!item) {
            row.classList.add('row-idle');
        }
        const statusOptions = Object.entries(STATUS_TITLES)
            .map(([value, title]) => `<option value="${value}" ${value === obj.status ? 'selected' : ''}>${title}</option>`)
            .join('');
        let schedule = '—';
        if (item) {
            schedule = item.brigade
                ? `${esc(item.brigade)}: ${fmt(item.start_days)}–${fmt(item.finish_days)} сут${item.in_time ? '' : ' (за сроком)'}`
                : 'нет бригад';
        }
        row.innerHTML = `
            <td class="col-narrow"><b>${item ? item.position : '—'}</b></td>
            <td>${esc(obj.name)}<div class="cell-sub">${TYPE_TITLES[obj.obj_type]}</div></td>
            <td>${ROLE_TITLES[obj.role]}</td>
            <td class="col-num">${fmt(obj.cargo)}</td>
            <td class="col-num">${fmt(obj.labor, 0)}</td>
            <td class="col-wide">${item ? esc(item.reason) : '<span class="cell-sub">не поражён — в очередь не входит</span>'}</td>
            <td>${schedule}</td>
            <td><select class="status-select" data-id="${obj.id}">${statusOptions}</select></td>
            <td class="col-narrow"><button class="delete-row-btn" data-id="${obj.id}" title="Удалить">✕</button></td>
        `;
        body.appendChild(row);
    }
    body.querySelectorAll('.status-select').forEach((select) => {
        select.addEventListener('change', async () => {
            if (await request(`/api/objects/${select.dataset.id}/status`, jsonOptions('PATCH', { status: select.value }))) {
                await loadAll();
            }
        });
    });
    body.querySelectorAll('.delete-row-btn').forEach((btn) => {
        btn.addEventListener('click', async () => {
            if (await request(`/api/objects/${btn.dataset.id}`, { method: 'DELETE' })) {
                await loadAll();
            }
        });
    });
}

document.getElementById('plan-btn').addEventListener('click', async () => {
    await calculatePlan();
    fitAll();
});

// --- бригады ---

function renderBrigadesList() {
    const box = document.getElementById('brigades-list');
    if (brigades.length === 0) {
        box.innerHTML = '<div class="queue-note">Бригад нет. Добавьте хотя бы одну, иначе план не построить.</div>';
        return;
    }
    box.innerHTML = brigades
        .map(
            (b, i) => `
            <div class="brigade-card ${b.strength <= 0 ? 'is-dead' : ''}">
                <div class="brigade-card-head"><b>Б${i + 1}. ${esc(b.name)}</b>
                    <button class="delete-row-btn" data-del="${b.id}" title="Удалить">✕</button></div>
                <label class="field">Боеспособность: <output>${fmt(b.strength, 0)} %</output>
                    <input type="range" min="0" max="100" step="5" value="${b.strength}" data-strength="${b.id}">
                </label>
                <div class="cell-sub">${fmt(b.productivity, 0)} чел·ч/сут при 100 % → сейчас ${fmt(b.productivity * b.strength / 100, 0)}; ${fmt(b.speed_kmh, 0)} км/ч</div>
                <div class="button-row">
                    <button class="secondary-btn" data-hit="${b.id}" data-value="50">Удар: −50 %</button>
                    <button class="secondary-btn" data-hit="${b.id}" data-value="100">Уничтожена</button>
                    <button class="secondary-btn" data-hit="${b.id}" data-value="0">Полный состав</button>
                </div>
            </div>`
        )
        .join('');
    box.querySelectorAll('[data-strength]').forEach((input) => {
        input.addEventListener('input', () => {
            input.previousElementSibling.value = `${input.value} %`;
        });
        input.addEventListener('change', async () => {
            if (await request(`/api/brigades/${input.dataset.strength}`, jsonOptions('PATCH', { strength: parseFloat(input.value) }))) {
                await loadAll();
            }
        });
    });
    box.querySelectorAll('[data-hit]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const strength = 100 - parseFloat(btn.dataset.value);
            if (await request(`/api/brigades/${btn.dataset.hit}`, jsonOptions('PATCH', { strength }))) {
                await loadAll();
            }
        });
    });
    box.querySelectorAll('[data-del]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            if (confirm('Удалить бригаду?') && (await request(`/api/brigades/${btn.dataset.del}`, { method: 'DELETE' }))) {
                await loadAll();
            }
        });
    });
}

const brigadeForm = document.getElementById('brigade-form');
brigadeForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const formData = new FormData(brigadeForm);
    const payload = {
        name: formData.get('name'),
        lat: parseFloat(formData.get('lat')),
        lng: parseFloat(formData.get('lng')),
        productivity: parseFloat(formData.get('productivity')),
        strength: parseFloat(formData.get('strength')),
        speed_kmh: parseFloat(formData.get('speed_kmh')),
    };
    if (await request('/api/brigades', jsonOptions('POST', payload))) {
        brigadeForm.reset();
        clearDraft();
        await loadAll();
    }
});

// --- объекты: форма, клик по карте, импорт ---

const objectForm = document.getElementById('object-form');
const placementModeToggle = document.getElementById('placement-mode-toggle');
const brigadePlacementToggle = document.getElementById('brigade-placement-toggle');
let draftMarker = null;

function clearDraft() {
    if (draftMarker) {
        map.removeLayer(draftMarker);
        draftMarker = null;
    }
}

function updateCursor() {
    mapContainer.classList.toggle('placement-mode', placementModeToggle.checked || brigadePlacementToggle.checked);
    if (!placementModeToggle.checked && !brigadePlacementToggle.checked) {
        clearDraft();
    }
}
placementModeToggle.addEventListener('change', () => { brigadePlacementToggle.checked = false; updateCursor(); });
brigadePlacementToggle.addEventListener('change', () => { placementModeToggle.checked = false; updateCursor(); });

map.on('click', (event) => {
    if (zoneDrawing) {
        zoneDrawing.points.push(event.latlng);
        const marker = L.circleMarker(event.latlng, { radius: 4, color: '#1f4e79' }).addTo(map);
        zoneDrawing.layers.push(marker);
        if (zoneDrawing.points.length > 1) {
            zoneDrawing.layers.push(L.polyline(zoneDrawing.points.slice(-2), { color: '#1f4e79', dashArray: '4 4' }).addTo(map));
        }
        return;
    }
    if (strikeModeActive()) {
        strikeCenter = [event.latlng.lat, event.latlng.lng];
        updateStrikePreview();
        return;
    }
    const form = placementModeToggle.checked ? objectForm : brigadePlacementToggle.checked ? brigadeForm : null;
    if (!form) {
        return;
    }
    form.querySelector('[name="lat"]').value = event.latlng.lat.toFixed(6);
    form.querySelector('[name="lng"]').value = event.latlng.lng.toFixed(6);
    if (draftMarker) {
        draftMarker.setLatLng(event.latlng);
    } else {
        draftMarker = L.marker(event.latlng, { opacity: 0.6 }).addTo(map);
    }
});

objectForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const formData = new FormData(objectForm);
    const num = (key) => parseFloat(formData.get(key));
    const payload = {
        name: formData.get('name'),
        lat: num('lat'),
        lng: num('lng'),
        obj_type: formData.get('obj_type'),
        role: formData.get('role'),
        cargo: num('cargo'),
        labor: num('labor'),
        status: formData.get('status'),
        q_max: num('q_max') || 0,
        t_pd_hours: num('t_pd_hours') || 8,
        p_delivery: num('p_delivery'),
        p_damage: num('p_damage'),
        strikes_count: parseInt(formData.get('strikes_count'), 10) || 0,
        hazard: formData.get('hazard') === 'on',
        hazard_type: formData.get('hazard_type'),
        hazard_radius_km: formData.get('hazard') === 'on' ? num('hazard_radius_km') || 0 : 0,
    };
    if (await request('/api/objects', jsonOptions('POST', payload))) {
        objectForm.reset();
        clearDraft();
        await loadAll();
    }
});

document.getElementById('objects-import-file-btn').addEventListener('click', async () => {
    const input = document.getElementById('objects-import-file');
    const file = input.files[0];
    if (!file) {
        showError('выберите JSON-файл со списком объектов');
        return;
    }
    const formData = new FormData();
    formData.append('file', file);
    const report = await request('/api/objects/import', { method: 'POST', body: formData });
    if (!report) {
        return;
    }
    const errorsHtml = report.errors.map((item) => `<div class="import-error">#${item.index}: ${esc(JSON.stringify(item.error))}</div>`).join('');
    document.getElementById('objects-import-report').innerHTML =
        `<div class="import-summary">Импортировано: ${report.imported_count}, ошибок: ${report.error_count}</div>${errorsHtml}`;
    input.value = '';
    await loadAll({ fit: true });
});

document.getElementById('clear-db-btn').addEventListener('click', async () => {
    if (confirm('Удалить все объекты направления?') && (await request('/api/objects', { method: 'DELETE' }))) {
        await loadAll();
    }
});

// --- экспертиза ---

let expertiseScores = [];

function renderExpertise(result) {
    expertiseScores = result.scores.map((row) => [...row]);
    document.getElementById('criteria-legend').innerHTML = result.criteria_list.map((c) => `<li><b>${c.key}'</b> — ${esc(c.title)}</li>`).join('');
    const header = `<tr><th>Эксперт</th>${result.criteria_list.map((c) => `<th>${c.key}'</th>`).join('')}</tr>`;
    const rows = expertiseScores
        .map((row, i) => `<tr><td>${i + 1}</td>${row.map((value, j) => `<td><input type="number" step="1" min="0" data-i="${i}" data-j="${j}" value="${value}"></td>`).join('')}</tr>`)
        .join('');
    const footer = [
        ['Сумма', result.sums.map((v) => fmt(v, 2))],
        ['c', result.c],
        ['∂', result.weights.map((v) => fmt(v, 2))],
        ['Место', result.priority],
    ]
        .map(([label, values]) => `<tr class="expertise-total"><td>${label}</td>${values.map((v) => `<td>${v}</td>`).join('')}</tr>`)
        .join('');
    document.getElementById('expertise-table').innerHTML = header + rows + footer;
    document.querySelectorAll('#expertise-table input').forEach((input) => {
        input.addEventListener('input', () => {
            expertiseScores[input.dataset.i][input.dataset.j] = parseFloat(input.value) || 0;
        });
    });
    const wText = result.consistent ? 'мнения согласованы' : 'мнения не согласованы (нужно > 0,5)';
    document.getElementById('expertise-result').innerHTML =
        `<div class="coverage-item ${result.consistent ? 'ok' : 'fail'}">W Кендалла = ${fmt(result.kendall_w, 3)}: ${wText}</div>`;
}

async function saveExpertise() {
    const result = await request('/api/expertise', jsonOptions('PUT', { scores: expertiseScores }));
    if (result) {
        renderExpertise(result);
        await calculatePlan();
    }
}

document.getElementById('expert-add-btn').addEventListener('click', () => {
    expertiseScores.push(new Array(expertiseScores[0]?.length || 4).fill(1));
    saveExpertise();
});
document.getElementById('expert-remove-btn').addEventListener('click', () => {
    if (expertiseScores.length <= 2) {
        showError('нужно минимум два эксперта');
        return;
    }
    expertiseScores.pop();
    saveExpertise();
});
document.getElementById('expertise-save-btn').addEventListener('click', saveExpertise);
document.getElementById('expertise-reset-btn').addEventListener('click', async () => {
    const result = await request('/api/expertise', { method: 'DELETE' });
    if (result) {
        renderExpertise(result);
        await calculatePlan();
    }
});

// --- склады СВМК ---

function selectedOrrShape() {
    return document.querySelector('.orr-shape-btn.is-active')?.dataset.orrShape || 'polygon';
}
document.querySelectorAll('.orr-shape-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.orr-shape-btn').forEach((o) => o.classList.toggle('is-active', o === btn));
    });
});

function renderDepot(result) {
    depotLayer.clearLayers();
    const centers = [
        { point: result.m1, color: '#e74c3c', label: 'M1 — по максимальным объёмам восстановления (Q_max)' },
        { point: result.m2, color: '#27ae60', label: 'M2 — по вероятностным объёмам (Q_рв)' },
        { point: result.m3, color: '#2980b9', label: 'M3 — по приоритету восстановления' },
    ];
    const bounds = [];
    for (const { point, color, label } of centers) {
        bounds.push([point.lat, point.lng]);
        L.circleMarker([point.lat, point.lng], { radius: 9, color, weight: 2, fillColor: color, fillOpacity: 0.85 }).bindPopup(label).addTo(depotLayer);
    }
    if (result.orr_shape === 'circle' && result.circle) {
        L.circle([result.circle.lat, result.circle.lng], { radius: result.circle.radius_km * 1000, color: '#c0392b', weight: 2, fillColor: '#f1c40f', fillOpacity: 0.25 })
            .bindPopup(`ОРР (круг), R ≈ ${fmt(result.circle.radius_km, 2)} км`).addTo(depotLayer);
    } else {
        L.polygon(result.polygon.map((p) => [p.lat, p.lng]), { color: '#c0392b', weight: 2, fillColor: '#f1c40f', fillOpacity: 0.3 })
            .bindPopup('Область рациональных решений (ОРР) для склада СВМК').addTo(depotLayer);
    }
    map.fitBounds([...bounds, ...objects.map((o) => [o.lat, o.lng])], { padding: [40, 40] });

    document.getElementById('depot-results').innerHTML =
        `<div class="coverage-summary">M1 ${fmt(result.m1.lat, 4)}, ${fmt(result.m1.lng, 4)} · M2 ${fmt(result.m2.lat, 4)}, ${fmt(result.m2.lng, 4)} · M3 ${fmt(result.m3.lat, 4)}, ${fmt(result.m3.lng, 4)}</div>` +
        '<table class="expertise-table"><tr><th>Объект</th><th>Q_max</th><th>Q_рв</th><th>k_во</th><th>prior</th></tr>' +
        result.objects.map((o) => `<tr><td style="text-align:left">${esc(o.name)}</td><td>${fmt(o.q_max)}</td><td>${fmt(o.q_rv)}</td><td>${fmt(o.k_vo, 2)}</td><td>${fmt(o.prior, 2)}</td></tr>`).join('') +
        '</table><div class="queue-note">k_во взят из очереди восстановления (класс по методике приоритета), если не задан вручную.</div>';
}

document.getElementById('depot-btn').addEventListener('click', async () => {
    const result = await request(`/api/depot/calculate?orr_shape=${selectedOrrShape()}`);
    if (result) {
        depotResult = result;
        renderDepot(result);
    }
});

document.getElementById('depot-clear-btn').addEventListener('click', () => {
    depotLayer.clearLayers();
    document.getElementById('depot-results').innerHTML = '';
    document.getElementById('coverage-results').innerHTML = '';
});

document.getElementById('coverage-check-btn').addEventListener('click', async () => {
    if (!depotResult) {
        showError('сначала рассчитайте область для склада');
        return;
    }
    const point = depotResult[document.getElementById('coverage-point-select').value];
    const speed = parseFloat(document.getElementById('coverage-speed').value);
    const report = await request(`/api/depot/coverage?lat=${point.lat}&lng=${point.lng}&speed_kmh=${speed}`);
    if (!report) {
        return;
    }
    document.getElementById('coverage-results').innerHTML =
        `<div class="coverage-summary">Покрытие: ${fmt(report.coverage_probability * 100, 0)} % объектов в допустимой удалённости</div>` +
        report.objects.map((o) => `<div class="coverage-item ${o.ok ? 'ok' : 'fail'}">${esc(o.name)}: ${fmt(o.l_f_km)} км / допустимо ${fmt(o.l_d_km)} км → ${o.ok ? 'OK' : 'превышено'}</div>`).join('');
});

// --- удар противника ---

const strikeLayer = L.layerGroup().addTo(map);
const strikeToggle = document.getElementById('strike-mode-toggle');
const strikeRadius = document.getElementById('strike-radius');
const strikeLoss = document.getElementById('strike-loss');
const strikeBtn = document.getElementById('strike-btn');
let strikeCenter = null;
let strikePreview = null;

function strikeModeActive() {
    return strikeToggle.checked && document.querySelector('.tab-panel[data-panel="strike"]').classList.contains('is-active');
}

function countInside(center, radiusKm) {
    const inside = (p) => map.distance(center, [p.lat, p.lng]) / 1000 <= radiusKm;
    return { objects: objects.filter(inside).length, brigades: brigades.filter(inside).length };
}

function updateStrikePreview() {
    const radiusKm = parseFloat(strikeRadius.value);
    document.getElementById('strike-radius-out').value = `${fmt(radiusKm)} км`;
    document.getElementById('strike-loss-out').value = `${strikeLoss.value} %`;
    if (!strikeCenter) {
        strikeBtn.disabled = true;
        return;
    }
    if (strikePreview) {
        strikePreview.setLatLng(strikeCenter).setRadius(radiusKm * 1000);
    } else {
        strikePreview = L.circle(strikeCenter, { radius: radiusKm * 1000, color: '#c0392b', weight: 2, dashArray: '6 4', fillColor: '#c0392b', fillOpacity: 0.12 }).addTo(map);
    }
    const n = countInside(strikeCenter, radiusKm);
    document.getElementById('strike-preview').innerHTML =
        `Центр ${fmt(strikeCenter[0], 4)}, ${fmt(strikeCenter[1], 4)}. В зоне: объектов ${n.objects}, бригад ${n.brigades}.`;
    strikeBtn.disabled = false;
}

strikeRadius.addEventListener('input', updateStrikePreview);
strikeLoss.addEventListener('input', updateStrikePreview);
strikeToggle.addEventListener('change', () => mapContainer.classList.toggle('strike-mode', strikeModeActive()));
document.querySelectorAll('.tab-btn').forEach((btn) => btn.addEventListener('click', () => {
    mapContainer.classList.toggle('strike-mode', strikeModeActive());
}));

strikeBtn.addEventListener('click', async () => {
    if (!strikeCenter) {
        return;
    }
    const payload = {
        lat: strikeCenter[0],
        lng: strikeCenter[1],
        radius_km: parseFloat(strikeRadius.value),
        brigade_loss_percent: parseFloat(strikeLoss.value),
        damage_objects: document.getElementById('strike-objects-toggle').checked,
    };
    const hit = await request('/api/strike', jsonOptions('POST', payload));
    if (!hit) {
        return;
    }
    L.circle(strikeCenter, { radius: payload.radius_km * 1000, color: '#c0392b', weight: 2, fillColor: '#c0392b', fillOpacity: 0.18 })
        .bindPopup(`Удар R = ${fmt(payload.radius_km)} км: поражено объектов ${hit.objects.length}, задето бригад ${hit.brigades.length}`)
        .addTo(strikeLayer);
    if (strikePreview) {
        map.removeLayer(strikePreview);
        strikePreview = null;
    }
    strikeCenter = null;
    document.getElementById('strike-preview').textContent = 'Центр не задан.';
    strikeBtn.disabled = true;
    const objectsHtml = hit.objects.length
        ? `<b>Поражены объекты:</b><ul class="strike-list">${hit.objects.map((o) => `<li>${esc(o.name)} (${fmt(o.distance_km)} км от центра)</li>`).join('')}</ul>`
        : 'Объекты в зоне не пострадали.';
    const brigadesHtml = hit.brigades.length
        ? `<b>Потери бригад:</b><ul class="strike-list">${hit.brigades.map((b) => `<li>${esc(b.name)}: ${fmt(b.strength_before, 0)} % → ${fmt(b.strength, 0)} %</li>`).join('')}</ul>`
        : 'Бригады в зоне не задеты.';
    document.getElementById('strike-results').innerHTML = `<div class="coverage-item fail">${objectsHtml}${brigadesHtml}</div>`;
    await loadAll();
});

document.getElementById('strike-clear-btn').addEventListener('click', () => {
    strikeLayer.clearLayers();
    if (strikePreview) {
        map.removeLayer(strikePreview);
        strikePreview = null;
    }
    strikeCenter = null;
    strikeBtn.disabled = true;
    document.getElementById('strike-preview').textContent = 'Центр не задан.';
    document.getElementById('strike-results').innerHTML = '';
});

// --- пригодность территории (СВМ-2 v7) ---

let suitResult = null;
let suitLayerName = 'ssi';
const suitLabels = L.layerGroup().addTo(map);

const LAYER_LEGENDS = {
    ssi: [['#1a9850', 'выше SSI'], ['#fee08b', 'средне'], ['#d73027', 'ниже'], ['#7f0000', 'запрещено (K = 0)']],
    k_ter: [['#1a9850', 'K → 1 (благоприятно)'], ['#fee08b', 'K ≈ 0,5'], ['#d73027', 'K → 0,1'], ['#7f0000', 'K = 0 (запрет)']],
    s_ob: [['#1a9850', 'бонус: дороги, объекты ТП'], ['#fee08b', 'около 0'], ['#d73027', 'штраф: ПОО, зоны риска']],
    s_rel: [['#1a9850', '+10: уклон 0–3°'], ['#fee08b', '0: уклон 3–10°'], ['#7f0000', 'абсолютное ограничение']],
    s_rast: [['#1a9850', '0: открытая территория'], ['#f6a35a', '−5: густой лес (+10 −15)']],
    g: [['#1a9850', 'ближе к M1–M3'], ['#fee08b', 'средне'], ['#d73027', 'дальше']],
};

function rampColor(v) {
    const t = Math.max(0, Math.min(1, v));
    const stops = [[0, [215, 48, 39]], [0.5, [254, 224, 139]], [1, [26, 152, 80]]];
    for (let i = 1; i < stops.length; i += 1) {
        if (t <= stops[i][0]) {
            const [t0, c0] = stops[i - 1];
            const [t1, c1] = stops[i];
            const k = (t - t0) / (t1 - t0);
            return `rgb(${c0.map((c, n) => Math.round(c + (c1[n] - c) * k)).join(',')})`;
        }
    }
    return 'rgb(26,152,80)';
}

function cellColor(c) {
    switch (suitLayerName) {
        case 'ssi': return c.allowed ? rampColor(c.ssi_norm) : '#7f0000';
        case 'k_ter': return c.allowed ? rampColor((c.k_ter - 0.1) / 0.9) : '#7f0000';
        case 's_ob': return rampColor((c.s_ob + 50) / 110);
        case 's_rel': return c.allowed ? (c.s_rel > 0 ? '#1a9850' : '#fee08b') : '#7f0000';
        case 's_rast': return c.s_rast < 0 ? '#f6a35a' : '#1a9850';
        case 'g': return rampColor(c.g_norm);
        default: return '#bbb';
    }
}

function cellValue(c) {
    switch (suitLayerName) {
        case 'ssi': return c.allowed ? fmt(c.ssi_norm, 2) : '×';
        case 'k_ter': return c.allowed ? fmt(c.k_ter, 2) : '0';
        case 's_ob': return (c.s_ob > 0 ? '+' : '') + fmt(c.s_ob, 0);
        case 's_rel': return c.allowed ? (c.s_rel > 0 ? '+' : '') + fmt(c.s_rel, 0) : '×';
        case 's_rast': return fmt(c.s_rast, 0);
        case 'g': return fmt(c.g_norm, 2);
        default: return '';
    }
}

function cellPopup(c) {
    const lines = [`<b>Ячейка ${c.id}</b> · ${fmt(c.lat, 4)}, ${fmt(c.lng, 4)}`];
    if (c.elevation_m !== null) lines.push(`Высота ${fmt(c.elevation_m, 0)} м, уклон ${fmt(c.slope_deg, 1)}°`);
    lines.push(`Вода ${fmt(c.water * 100, 0)} %, болото ${fmt(c.wetland * 100, 0)} %, лес ${fmt(c.forest * 100, 0)} %`);
    const parts = Object.entries(c.ob_parts).map(([k, v]) => `${v > 0 ? '+' : '−'}${fmt(Math.abs(v))} ${esc(k)}`);
    lines.push(`<b>S_об = ${fmt(c.s_ob)}</b>${parts.length ? ': ' + parts.join(', ') : ''}`);
    lines.push(`<b>S_рел = ${fmt(c.s_rel)}</b>, <b>S_раст = ${fmt(c.s_rast)}</b>${c.s_rast ? ` (маскировка +${fmt(c.veg_mask)}, подготовка ${fmt(c.veg_prep)})` : ''}`);
    if (c.exclusions.length) lines.push(`<span style="color:#b8382f"><b>Абсолютное ограничение:</b> ${c.exclusions.map(esc).join('; ')}</span>`);
    if (c.d_m) {
        lines.push(`S = ${fmt(c.s_sum)} → K_тер = ${fmt(c.k_ter, 2)}; до M1/M2/M3: ${c.d_m.map((d) => fmt(d, 1)).join(' / ')} км`);
        lines.push(`G = ${fmt(c.g, 3)}, <b>SSI = ${fmt(c.ssi, 3)}</b> (${fmt(c.ssi_norm * 100, 0)} % от максимума)`);
    } else {
        lines.push(`S = ${fmt(c.s_sum)} → <b>K_тер = ${fmt(c.k_ter, 2)}</b> (вне области Ω — только пригодность местности)`);
    }
    return lines.join('<br>');
}

const DEPOT_COLORS = ['#1a9850', '#7b3fa0', '#d35400', '#1f6fb2', '#8e5a2b'];

function suitAreas() {
    return suitResult ? (suitResult.areas || [suitResult]) : [];
}

function renderSuitLabels() {
    suitLabels.clearLayers();
    const cells = suitAreas().flatMap((a) => a.cells);
    if (cells.length === 0) return;
    const b = cells[0].bounds;
    const px = Math.abs(map.latLngToLayerPoint(b[1]).x - map.latLngToLayerPoint(b[0]).x);
    if (px < 24 || cells.length > 1500) return;
    for (const c of cells) {
        L.marker([c.lat, c.lng], { icon: L.divIcon({ className: 'cell-label', html: cellValue(c), iconSize: [px, 12] }), interactive: false }).addTo(suitLabels);
    }
}
map.on('zoomend', renderSuitLabels);

// --- фон: пригодность местности для всей видимой части карты ---
map.createPane('suitBg').style.zIndex = 350;
const bgRenderer = L.canvas({ pane: 'suitBg', padding: 0.1 });
const bgLayer = L.layerGroup();
let bgResult = null;
let bgTimer = null;
let bgSeq = 0;

function bgColor(c) {
    if (suitLayerName === 'g') return null;
    if (suitLayerName === 'ssi' || suitLayerName === 'k_ter') return c.allowed ? rampColor((c.k_ter - 0.1) / 0.9) : '#7f0000';
    return cellColor(c);
}

function renderBackground() {
    bgLayer.clearLayers();
    if (!bgResult) return;
    const areas = suitAreas();
    for (const c of bgResult.cells) {
        const color = bgColor(c);
        if (!color) continue;
        if (areas.some((a) => map.distance([c.lat, c.lng], [a.circle.lat, a.circle.lng]) <= a.circle.radius_km * 1000)) continue;
        L.rectangle(c.bounds, { renderer: bgRenderer, pane: 'suitBg', stroke: false, fillColor: color, fillOpacity: 0.45 }).bindPopup(() => cellPopup(c)).addTo(bgLayer);
    }
}

async function refreshBackground() {
    if (mapMode !== 'suit') return;
    const note = document.getElementById('map-suit-bgnote');
    if (map.getZoom() < 8) {
        bgResult = null;
        renderBackground();
        note.textContent = 'Приблизьте карту, чтобы закрасить весь видимый район.';
        return;
    }
    const seq = ++bgSeq;
    const b = map.getBounds();
    const result = await request('/api/suitability/background', jsonOptions('POST', {
        south: Math.max(-85, b.getSouth()), west: Math.max(-180, b.getWest()),
        north: Math.min(85, b.getNorth()), east: Math.min(180, b.getEast()),
        speed_kmh: parseFloat(document.getElementById('suit-speed').value) || 40,
    }));
    if (!result || seq !== bgSeq) return;
    bgResult = result;
    renderBackground();
    note.textContent = `Вся карта: пригодность местности, ячейка ${fmt(result.step_km, 1)} км.` +
        (result.osm_covered ? '' : ' Вода, болота, лес и дороги учтены только там, где район уже загружен; дальше — только рельеф.');
}

map.on('moveend', () => {
    if (mapMode !== 'suit') return;
    clearTimeout(bgTimer);
    bgTimer = setTimeout(refreshBackground, 400);
});

function renderSuitability() {
    suitLayer.clearLayers();
    document.getElementById('map-suit-legend').innerHTML = document.getElementById('suit-legend').innerHTML = LAYER_LEGENDS[suitLayerName].map(([color, label]) => `<span style="--c:${color}">${label}</span>`).join('');
    renderBackground();
    const areas = suitAreas();
    areas.forEach((r, i) => {
        const depotColor = DEPOT_COLORS[i % DEPOT_COLORS.length];
        const title = areas.length > 1 ? `Склад ${r.number}` : 'Склад';
        for (const c of r.cells) {
            L.rectangle(c.bounds, { color: '#555', weight: 0.4, fillColor: cellColor(c), fillOpacity: 0.6 }).bindPopup(cellPopup(c)).addTo(suitLayer);
        }
        L.circle([r.circle.lat, r.circle.lng], { radius: r.circle.radius_km * 1000, color: areas.length > 1 ? depotColor : '#000', weight: 2.5, dashArray: '8 6', fill: false, interactive: false }).addTo(suitLayer);
        for (const [key, color] of [['m1', '#e74c3c'], ['m2', '#27ae60'], ['m3', '#2980b9']]) {
            const p = r.m_points[key];
            L.circleMarker([p.lat, p.lng], { radius: 7, color: '#000', weight: 1.5, fillColor: color, fillOpacity: 1 }).bindTooltip(`${key.toUpperCase()} (${title.toLowerCase()})`).addTo(suitLayer);
        }
        for (const route of r.best_routes || []) {
            if (route.path.length > 1) {
                L.polyline(route.path, { color: areas.length > 1 ? depotColor : '#1f4e79', weight: 2.5, opacity: 0.8, dashArray: route.by_road ? null : '5 6' }).bindTooltip(`${title} → ${esc(route.object)}`).addTo(suitLayer);
            }
        }
        if (r.best) {
            L.rectangle(r.best.bounds, { color: '#000', weight: 3, fill: false, interactive: false }).addTo(suitLayer);
            L.marker([r.best.lat, r.best.lng], { icon: L.divIcon({ className: 'rank-marker', html: `<span style="background:${depotColor}">${areas.length > 1 ? r.number : '★'}</span>`, iconSize: [28, 28] }), zIndexOffset: 3000 })
                .bindPopup(`<b>${title}: выбранная площадка СВМК</b><br>Обслуживает: ${r.objects.map((o) => esc(o.name)).join(', ')}<br>Ячейки: ${r.best.cells.join(', ')}<br>SSI = ${fmt(r.best.ssi, 3)}, K_тер = ${fmt(r.best.k_ter, 2)}<br>Макс. время доставки ${fmt(r.best.t_max_hours, 2)} ч`).addTo(suitLayer);
        }
    });
    renderSuitLabels();
}

function renderCandidates() {
    const box = document.getElementById('suit-candidates');
    const areas = suitAreas();
    box.innerHTML = areas.filter((r) => r.candidates.length).map((r) => {
        const rows = r.candidates.map((c) => {
            const cls = r.best && c.rank === r.best.rank ? 'cand-best' : c.delivery_ok ? '' : 'cand-late';
            return `<tr class="cand-row ${cls}" data-lat="${c.lat}" data-lng="${c.lng}"><td>${c.rank}</td><td>${c.cells.join(', ')}</td><td>${fmt(c.ssi_norm, 2)}</td><td>${fmt(c.k_ter, 2)}</td><td>${fmt(c.t_max_hours, 1)}</td><td>${esc(c.status)}</td></tr>`;
        }).join('');
        let delivery = '';
        if (r.best) {
            delivery = '<p class="form-section-title">Доставка от выбранной площадки</p><table class="cand-table"><tr><th>Объект ТП</th><th>Путь, км</th><th>T факт / T пл, ч</th></tr>' +
                r.best.delivery.map((d) => `<tr class="${d.ok ? '' : 'cand-late'}"><td>${esc(d.object)}</td><td>${fmt(d.distance_km)}${d.by_road ? '' : ' *'}</td><td>${fmt(d.t_fact_hours, 2)} / ${fmt(d.t_plan_hours, 1)}</td></tr>`).join('') +
                '</table>' + (r.best.delivery.some((d) => !d.by_road) ? '<div class="queue-note">* нет связного пути по дорогам — взята прямая × 1,3</div>' : '');
        }
        const head = areas.length > 1 ? `Склад ${r.number}: кандидаты по SSI` : 'Кандидаты по SSI';
        return `<p class="form-section-title">${head} (допустимых площадок: ${r.groups_total})</p>` +
            `<table class="cand-table"><tr><th>№</th><th>Ячейки</th><th>SSI</th><th>K</th><th>T макс, ч</th><th>Статус</th></tr>${rows}</table>${delivery}`;
    }).join('');
    box.querySelectorAll('.cand-row').forEach((row) => {
        row.addEventListener('click', () => map.setView([parseFloat(row.dataset.lat), parseFloat(row.dataset.lng)], Math.max(map.getZoom(), 13)));
    });
}

document.querySelectorAll('.suit-layers .orr-shape-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
        setSuitLayer(btn.dataset.layer);
    });
});

async function calculateSuitability({ fit = true, online = true } = {}) {
    const progress = document.getElementById('suit-progress');
    const btn = document.getElementById('suit-btn');
    btn.disabled = true;
    progress.textContent = 'Считаю: M1–M3, окружность, рельеф, местность, дороги… первая загрузка района — 1–3 минуты.';
    const step = parseFloat(document.getElementById('suit-step').value);
    const payload = {
        step_km: Number.isFinite(step) ? step : null,
        min_radius_km: parseFloat(document.getElementById('suit-rmin').value) || 3,
        speed_kmh: parseFloat(document.getElementById('suit-speed').value) || 40,
        load_hours: parseFloat(document.getElementById('suit-load').value) || 0,
        group_side: parseInt(document.getElementById('suit-group').value, 10),
        weights: [1, 1, 1],
        fetch_missing: online && document.getElementById('suit-fetch').checked,
        depots: parseInt(document.getElementById('suit-depots').value, 10) || 0,
    };
    const result = await request('/api/suitability', jsonOptions('POST', payload));
    btn.disabled = false;
    if (!result) {
        progress.textContent = '';
        return;
    }
    suitResult = result;
    renderSuitability();
    renderCandidates();
    const areas = suitAreas();
    const many = areas.length > 1;
    const first = areas[0];
    const pending = areas.some((a) => a.osm_pending);
    const osmNote = pending ? ' Местность района догружается в фоне — карта обновится сама.' : areas.every((a) => a.osm_covered) ? '' : ' Местность OSM для района загружена не полностью — учтены рельеф, зоны оператора и то, что есть в базе.';
    if (pending) watchOsmJob();
    const terrainNote = areas.some((a) => a.grid.terrain_zoom === null) ? ' Рельефа для района нет в базе.' : '';
    progress.textContent = (many
        ? `Складов: ${areas.length}${result.depots_auto ? ' (подобрано автоматически)' : ''}. `
        : `Ω: R = ${fmt(first.circle.radius_km, 1)} км${first.circle.radius_km > first.circle.radius_source_km + 0.01 ? ` (по M1–M3 выходит ${fmt(first.circle.radius_source_km, 1)} км — расширен до минимального)` : ''}. `) +
        `Шаг сетки ${fmt(first.grid.step_km, 2)} км, ячеек ${areas.reduce((n, a) => n + a.grid.cells, 0)}.${osmNote}${terrainNote}`;
    document.getElementById('suit-summary').innerHTML = areas.map((a) => {
        const c = a.counts;
        const reasons = Object.entries(a.exclusion_reasons).map(([k, v]) => `${esc(k)} — ${v}`).join(', ');
        return (many ? `<p class="form-section-title">Склад ${a.number}: ${a.objects.map((o) => esc(o.name)).join(', ')}</p>` : '') +
            `<div class="coverage-summary">Благоприятно: ${c.good}, ограниченно: ${c.medium}, слабо: ${c.poor}, запрещено: ${c.excluded}${reasons ? ` (${reasons})` : ''}</div>` +
            (a.best
                ? `<div class="coverage-item ok">Выбрана площадка: ${a.best.cells.join(', ')} — ${fmt(a.best.lat, 4)}, ${fmt(a.best.lng, 4)}. Доставка в срок для всех объектов, наибольшее время ${fmt(a.best.t_max_hours, 2)} ч.</div>`
                : a.groups_total
                    ? '<div class="coverage-item fail">Ни один кандидат не укладывается в срок доставки — добавьте склад, увеличьте скорость или срок T_пл.</div>'
                    : '<div class="coverage-item fail">Допустимых ячеек внутри Ω нет — вся область под абсолютными ограничениями.</div>');
    }).join('') +
        (result.hazard_warnings || []).map((w) => `<div class="coverage-item fail">⚠ ${esc(w.name)} в красной зоне «${esc(w.hazard)}»</div>`).join('');
    document.getElementById('suit-export').hidden = false;
    if (fit) {
        map.fitBounds([[Math.min(...areas.map((a) => a.grid.south)), Math.min(...areas.map((a) => a.grid.west))],
            [Math.max(...areas.map((a) => a.grid.north)), Math.max(...areas.map((a) => a.grid.east))]], { padding: [60, 60] });
    }
}

document.getElementById('suit-btn').addEventListener('click', async () => {
    setMapMode('suit', { recalc: false });
    await refreshSuitability({ fit: true, online: true });
});

document.getElementById('suit-clear-btn').addEventListener('click', () => {
    suitLayer.clearLayers();
    suitLabels.clearLayers();
    suitResult = null;
    for (const id of ['suit-summary', 'suit-candidates', 'suit-legend']) document.getElementById(id).innerHTML = '';
    document.getElementById('suit-progress').textContent = '';
    document.getElementById('suit-export').hidden = true;
    setMapMode('plan');
});


// --- фоновая загрузка местности: опрос состояния, программа при этом не блокируется ---
let osmWatching = false;

async function watchOsmJob() {
    if (osmWatching) return;
    osmWatching = true;
    const box = document.getElementById('bg-job');
    box.hidden = false;
    for (;;) {
        const st = await request('/api/osm/status');
        if (!st) break;
        if (!st.running) {
            box.textContent = st.errors.length
                ? 'Местность не загружена (нет сети?) — расчёт идёт по имеющимся данным.'
                : 'Местность района загружена.';
            setTimeout(() => { box.hidden = true; }, st.errors.length ? 8000 : 3000);
            if (!st.errors.length || st.done > st.errors.length) {
                if (suitResult) refreshSuitability();
                refreshBackground();
                loadTerrainStatus();
            }
            break;
        }
        box.textContent = `⏳ Загружаю местность из сети: район ${Math.min(st.done + 1, st.total)} из ${st.total}. Можно работать дальше — карта обновится сама.`;
        await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    osmWatching = false;
}

// --- переключатель карт: «Обстановка» / «Пригодность» ---
// В режиме «Пригодность» сетка пересчитывается сама при любом изменении обстановки
// (объекты, удар, опасные объекты, зоны оператора).

let mapMode = 'plan';
let suitStale = true;
let suitBusy = false;
let suitQueued = false;
let suitTimer = null;

function setSuitLayer(name) {
    suitLayerName = name;
    document.querySelectorAll('.suit-layers .orr-shape-btn').forEach((o) => o.classList.toggle('is-active', o.dataset.layer === name));
    document.getElementById('map-suit-layer').value = name;
    renderSuitability();
}

function setMapStatus(text) {
    document.getElementById('map-suit-status').textContent = text;
}

// online = false: автопересчёт идёт только по уже загруженным данным, без ожидания сети
async function refreshSuitability({ fit = false, online = false } = {}) {
    if (suitBusy) {
        suitQueued = true;
        return;
    }
    suitBusy = true;
    setMapStatus('Считаю пригодность…');
    const before = suitResult;
    await calculateSuitability({ fit, online });
    suitBusy = false;
    if (suitResult && suitResult !== before) {
        suitStale = false;
        const areas = suitAreas();
        const time = new Date().toLocaleTimeString('ru-RU');
        const sites = areas.map((a) => (a.best ? `№${a.number} — доставка до ${fmt(a.best.t_max_hours, 1)} ч` : `№${a.number} — площадки нет`)).join('; ');
        setMapStatus(`Обновлено ${time}. Складов: ${areas.length}${suitResult.depots_auto ? ' (авто)' : ''}: ${sites}.` +
            (areas.some((a) => a.osm_pending) ? ' Местность догружается в фоне.' : areas.every((a) => a.osm_covered) ? '' : ' Местность района загружена не полностью — догрузить: «Склады» → «Рассчитать карту пригодности».'));
        refreshBackground();
    } else {
        setMapStatus('Не удалось рассчитать — нужны поражённые объекты.');
    }
    if (suitQueued) {
        suitQueued = false;
        refreshSuitability();
    }
}

function setMapMode(mode, { recalc = true } = {}) {
    mapMode = mode;
    const suit = mode === 'suit';
    const modeBtn = document.getElementById('map-mode-btn');
    modeBtn.classList.toggle('is-active', suit);
    modeBtn.title = suit ? 'Вернуть карту обстановки' : 'Показать карту пригодности';
    document.getElementById('map-suit-panel').hidden = !suit;
    for (const layer of [bgLayer, suitLayer, suitLabels]) {
        if (suit) layer.addTo(map); else map.removeLayer(layer);
    }
    if (suit) map.removeLayer(routesLayer); else routesLayer.addTo(map);
    if (suit && recalc && (suitStale || !suitResult)) refreshSuitability({ fit: false });
    if (suit) refreshBackground();
}

function onSituationChanged() {
    suitStale = true;
    if (mapMode !== 'suit') return;
    clearTimeout(suitTimer);
    suitTimer = setTimeout(() => refreshSuitability(), 500);
}

document.getElementById('map-mode-btn').addEventListener('click', () => setMapMode(mapMode === 'suit' ? 'plan' : 'suit'));
document.getElementById('map-suit-layer').addEventListener('change', (e) => setSuitLayer(e.target.value));
for (const [from, to] of [['map-suit-depots', 'suit-depots'], ['suit-depots', 'map-suit-depots']]) {
    document.getElementById(from).addEventListener('change', (e) => {
        document.getElementById(to).value = e.target.value;
        if (mapMode === 'suit') refreshSuitability();
    });
}
setMapMode('plan');


// --- зоны оператора ---

const ZONE_STYLES = {
    exclusion: { color: '#1f4e79', fillColor: '#2e86c1', title: 'исключение' },
    penalty: { color: '#8e1b1b', fillColor: '#e74c3c', title: 'штраф' },
    forest: { color: '#1e6b2e', fillColor: '#27ae60', title: 'лес' },
    bonus: { color: '#7d6608', fillColor: '#f1c40f', title: 'бонус' },
};
let zones = [];
let zoneDrawing = null; // { points: [], line, markers }

async function loadZones() {
    const data = await request('/api/zones');
    if (!data) return;
    zones = data;
    zonesLayer.clearLayers();
    for (const z of zones) {
        const style = ZONE_STYLES[z.kind] || ZONE_STYLES.exclusion;
        L.geoJSON(z.geojson, { style: { color: style.color, weight: 2, fillColor: style.fillColor, fillOpacity: 0.25 } })
            .bindPopup(`<b>${esc(z.name || style.title)}</b><br>Зона: ${style.title}${z.value ? `, ${fmt(z.value)} баллов` : ''}`)
            .addTo(zonesLayer);
    }
    document.getElementById('zones-list').innerHTML = zones.length
        ? zones.map((z) => `<div class="zone-card"><span>${esc(z.name || ZONE_STYLES[z.kind].title)} <span class="cell-sub">(${ZONE_STYLES[z.kind].title}${z.value ? `, ${fmt(z.value)}` : ''})</span></span><button class="delete-row-btn" data-zone="${z.id}">✕</button></div>`).join('')
        : '<div class="queue-note">Зон нет.</div>';
    document.querySelectorAll('[data-zone]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            if (await request(`/api/zones/${btn.dataset.zone}`, { method: 'DELETE' })) await loadZones();
        });
    });
    onSituationChanged();
}

function stopZoneDrawing() {
    if (zoneDrawing) {
        zoneDrawing.layers.forEach((l) => map.removeLayer(l));
        zoneDrawing = null;
    }
    mapContainer.classList.remove('zone-draw-mode');
    document.getElementById('zone-draw-btn').disabled = false;
    document.getElementById('zone-cancel-btn').disabled = true;
}

document.getElementById('zone-draw-btn').addEventListener('click', () => {
    zoneDrawing = { points: [], layers: [] };
    mapContainer.classList.add('zone-draw-mode');
    document.getElementById('zone-draw-btn').disabled = true;
    document.getElementById('zone-cancel-btn').disabled = false;
    map.doubleClickZoom.disable();
});
document.getElementById('zone-cancel-btn').addEventListener('click', () => { stopZoneDrawing(); map.doubleClickZoom.enable(); });

map.on('dblclick', async () => {
    if (!zoneDrawing) return;
    const points = zoneDrawing.points;
    if (points.length < 3) {
        showError('нужно минимум три точки');
        return;
    }
    const ring = points.map((p) => [p.lng, p.lat]);
    ring.push(ring[0]);
    const payload = {
        name: document.getElementById('zone-name').value.trim(),
        kind: document.getElementById('zone-kind').value,
        value: parseFloat(document.getElementById('zone-value').value) || 0,
        geojson: { type: 'Polygon', coordinates: [ring] },
    };
    stopZoneDrawing();
    map.doubleClickZoom.enable();
    if (await request('/api/zones', jsonOptions('POST', payload))) {
        document.getElementById('zone-name').value = '';
        await loadZones();
    }
});

// --- база рельефа ---

async function loadTerrainStatus() {
    const st = await request('/api/terrain/status');
    if (!st) return;
    const select = document.getElementById('terrain-variant');
    select.innerHTML = st.variants
        .map((v) => `<option value="${v.name}" ${v.active ? 'selected' : ''}>${esc(v.title)} — ${fmt(v.bytes / 1048576, 0)} МБ, готово ${fmt(v.z8_need ? (v.z8_have / v.z8_need) * 100 : 0, 0)} %</option>`)
        .join('');
    const t = st.terrain;
    const zooms = Object.entries(t.zooms || {}).map(([z, n]) => `z${z}: ${n}`).join(', ');
    const job = st.job.running ? ` Идёт загрузка z${st.job.zoom}: ${st.job.done + st.job.failed} / ${st.job.total}.` : '';
    document.getElementById('terrain-info').textContent =
        `В выбранной базе ${t.tiles} тайлов (${fmt(t.bytes / 1048576, 0)} МБ)${zooms ? ' — ' + zooms : ''}. Местность OSM: ${st.osm.regions} районов, ${st.osm.features} объектов (${fmt(st.osm.bytes / 1048576, 0)} МБ).${job}`;
    if (st.job.running) setTimeout(loadTerrainStatus, 3000);
}

document.getElementById('terrain-variant').addEventListener('change', async (e) => {
    await request(`/api/terrain/variant?name=${encodeURIComponent(e.target.value)}`, { method: 'POST' });
    loadTerrainStatus();
});

document.getElementById('terrain-zoom').addEventListener('input', (e) => { document.getElementById('terrain-zoom-out').value = e.target.value; });
document.getElementById('terrain-download-btn').addEventListener('click', async () => {
    const zoom = parseInt(document.getElementById('terrain-zoom').value, 10);
    const params = new URLSearchParams({ zoom });
    if (document.getElementById('terrain-bbox').value === 'view') {
        const b = map.getBounds();
        params.set('south', b.getSouth()); params.set('west', b.getWest());
        params.set('north', b.getNorth()); params.set('east', b.getEast());
    } else {
        params.set('whole_variant', 'true');
    }
    if (await request(`/api/terrain/download?${params}`, { method: 'POST' })) loadTerrainStatus();
});
document.getElementById('terrain-stop-btn').addEventListener('click', async () => {
    await request('/api/terrain/download/stop', { method: 'POST' });
    loadTerrainStatus();
});

// --- помощник: чат и голос ---

const chatLog = document.getElementById('chat-log');
const chatInput = document.getElementById('chat-input');
const chatHistory = [];

function addChatMessage(role, text) {
    const div = document.createElement('div');
    div.className = `chat-msg chat-${role}`;
    div.innerHTML = esc(text).replace(/\n/g, '<br>');
    chatLog.appendChild(div);
    chatLog.scrollTop = chatLog.scrollHeight;
    return div;
}

async function sendChat(text) {
    const message = (text || chatInput.value).trim();
    if (!message) {
        return;
    }
    chatInput.value = '';
    addChatMessage('user', message);
    const pending = addChatMessage('assistant', 'Думаю…');
    const useLlm = document.getElementById('use-llm-toggle').checked;
    const result = await request('/api/assistant', jsonOptions('POST', { message, history: chatHistory.slice(-8), use_llm: useLlm }));
    if (!result) {
        pending.textContent = 'Ошибка запроса.';
        return;
    }
    pending.innerHTML = esc(result.reply).replace(/\n/g, '<br>') + (result.llm_used ? '' : ' <span class="cell-sub">(без ИИ)</span>');
    chatHistory.push({ role: 'user', content: message }, { role: 'assistant', content: result.reply });
    if (result.changed) {
        await loadAll();
    }
}

document.getElementById('chat-send-btn').addEventListener('click', () => sendChat());

function openAssistantTab() {
    document.querySelector('.tab-btn[data-tab="assistant"]').click();
    chatInput.focus();
}
document.getElementById('chat-fab').addEventListener('click', openAssistantTab);
document.querySelectorAll('.chip[data-ask]').forEach((chip) => {
    chip.addEventListener('click', () => sendChat(chip.dataset.ask));
});
chatInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        sendChat();
    }
});

const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const voiceBtn = document.getElementById('voice-btn');
if (!SpeechRecognition) {
    voiceBtn.disabled = true;
    voiceBtn.title = 'Этот браузер не поддерживает распознавание речи (нужен Chrome или Edge)';
} else {
    const recognition = new SpeechRecognition();
    recognition.lang = 'ru-RU';
    recognition.interimResults = true;
    let listening = false;
    recognition.onresult = (event) => {
        const transcript = Array.from(event.results).map((r) => r[0].transcript).join(' ');
        chatInput.value = transcript;
        if (event.results[event.results.length - 1].isFinal) {
            sendChat(transcript);
        }
    };
    recognition.onend = () => {
        listening = false;
        voiceBtn.classList.remove('is-listening');
        voiceBtn.textContent = '🎤 Голос';
    };
    recognition.onerror = (event) => {
        if (event.error !== 'aborted') {
            showError(`распознавание речи: ${event.error}`);
        }
    };
    voiceBtn.addEventListener('click', () => {
        if (listening) {
            recognition.stop();
            return;
        }
        listening = true;
        voiceBtn.classList.add('is-listening');
        voiceBtn.textContent = '⏹ Слушаю…';
        recognition.start();
    });
}

async function loadAssistantStatus() {
    const status = await request('/api/assistant/status');
    const box = document.getElementById('assistant-status');
    if (!status) {
        return;
    }
    if (!status.available) {
        box.innerHTML = 'Ollama не запущена — работает только разбор команд по правилам. Запустите <code>ollama serve</code>.';
    } else if (!status.has_model) {
        box.innerHTML = `Ollama работает, но модели <code>${esc(status.model)}</code> нет. Установите: <code>ollama pull ${esc(status.model)}</code>. Есть: ${status.models.map(esc).join(', ') || 'ничего'}.`;
    } else {
        box.innerHTML = `ИИ готов: <code>${esc(status.model)}</code> (локально, без интернета).`;
    }
}

// --- настройки ---

async function loadSettings() {
    const settings = await request('/api/settings');
    if (!settings) {
        return;
    }
    document.getElementById('online-tiles-toggle').checked = settings.online_tiles;
    document.getElementById('plan-deadline').value = settings.deadline_days;
    document.getElementById('ollama-model').value = settings.ollama_model;
    document.getElementById('tile-cache-info').textContent =
        `В кэше ${settings.tile_cache.tiles} тайлов (${fmt(settings.tile_cache.bytes / 1048576, 1)} МБ).`;
}

document.getElementById('settings-save-btn').addEventListener('click', async () => {
    const payload = {
        online_tiles: document.getElementById('online-tiles-toggle').checked,
        ollama_model: document.getElementById('ollama-model').value.trim() || undefined,
    };
    if (await request('/api/settings', jsonOptions('PATCH', payload))) {
        await loadSettings();
        await loadAssistantStatus();
        tileLayer.redraw();
    }
});

document.getElementById('online-tiles-toggle').addEventListener('change', async (event) => {
    if (await request('/api/settings', jsonOptions('PATCH', { online_tiles: event.target.checked }))) {
        tileLayer.redraw();
    }
});

// --- старт ---

(async () => {
    await loadSettings();
    const expertise = await request('/api/expertise');
    if (expertise) {
        renderExpertise(expertise);
    }
    await loadAll({ fit: true });
    loadAssistantStatus();
    loadZones();
    loadTerrainStatus();
})();

// кнопка переключения карт и её панель — элемент управления Leaflet в правом нижнем углу карты
const modeControl = L.control({ position: 'bottomright' });
modeControl.onAdd = () => {
    const box = L.DomUtil.create('div', 'map-mode-box');
    box.append(document.getElementById('map-suit-panel'), document.getElementById('map-mode-btn'));
    L.DomEvent.disableClickPropagation(box);
    L.DomEvent.disableScrollPropagation(box);
    return box;
};
modeControl.addTo(map);
