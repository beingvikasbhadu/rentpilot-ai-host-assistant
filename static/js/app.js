'use strict';

// RentPilot dashboard. Polls /api/state every 2 s; each poll is also one check of the assistant.

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const initials = (name) => String(name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join('');
const LANG = { en: 'English', es: 'Spanish', fr: 'French', de: 'German', pt: 'Portuguese' };
const lc = (code) => `<span class="lc">${esc(String(code || '').toUpperCase())}</span>`;

let S = null;
const ui = {
  tab: 'inbox', trip: null, editing: {}, editOpen: null, phoneEdit: null, phoneText: {},
  guestTrip: null, guestText: '', vehicle: { name: '', plate: '', location: '', lockbox: '' }, settings: null,
  tgCount: 0, busy: false,
};

const PRESETS = [
  { lang: 'es', label: 'Where are the keys?', code: 'R-1042', text: '¿Dónde recojo el coche y dónde están las llaves?' },
  { lang: 'fr', label: 'Running late', code: 'R-1043', text: 'Bonjour, je vais avoir environ 40 minutes de retard pour rendre la voiture.' },
  { lang: 'pt', label: 'Full tank?', code: 'R-1045', text: 'Preciso devolver com o tanque cheio?' },
  { lang: 'de', label: 'Extend trip', code: 'R-1044', text: 'Kann ich das Auto einen Tag länger behalten?' },
  { lang: 'en', label: 'Discount', code: 'R-1041', text: 'Hey, can I get a discount if I book again next month?' },
  { lang: 'en', label: 'Flat tire', code: 'R-1041', text: 'I hit a curb and the tire is flat. What should I do?' },
];

// ---------- helpers

function ago(ts) {
  const s = Math.max(0, Math.round(S.now - ts));
  if (s < 10) return 'just now';
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

function clock(ts) {
  return new Date(ts * 1000).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/Los_Angeles' });
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.toggle('bad', bad);
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 3500);
}

async function api(method, path, body) {
  const opts = { method, credentials: 'same-origin', headers: {} };
  if (method !== 'GET') {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body ?? {});
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch { /* not JSON */ }
  if (!res.ok) throw new Error(data?.error || `Request failed (${res.status})`);
  return data;
}

/** Replace a region's HTML only when it changed, and never while the user is typing in it. */
function put(el, html) {
  if (el.dataset.html === html) return false;
  if (el.contains(document.activeElement) && /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) return false;
  el.innerHTML = html;
  el.dataset.html = html;
  return true;
}

const tripById = (id) => S.trips.find((t) => t.id === id);

// ---------- render

function render() {
  renderStatus();
  renderTabs();
  renderView();
  renderGuest();
  renderPhone();
}

function renderStatus() {
  const st = S.status;
  let pill;
  if (st.crashed) pill = '<span class="pill bad"><i class="dot"></i>Crashed · watchdog restarting…</span>';
  else if (st.running) pill = `<span class="pill ok"><i class="dot"></i>Running · checked ${esc(ago(st.last_check))}</span>`;
  else pill = '<span class="pill warn"><i class="dot"></i>Paused</span>';
  const engine = st.engine === 'openai'
    ? '<span class="pill info">Replies: OpenAI</span>'
    : '<span class="pill" title="Add an OpenAI API key for model-written replies">Replies: built-in templates · 5 languages</span>';
  const time = `<span class="pill">🕒 ${esc(S.clock)} LA${S.offset_hours ? ` · +${S.offset_hours} h demo` : ''}</span>`;
  put($('#status'), pill + engine + time);
  const pause = $('#btn-pause');
  pause.textContent = st.running || st.crashed ? 'Pause' : 'Resume';
  pause.dataset.control = st.running || st.crashed ? 'pause' : 'resume';
  pause.disabled = st.crashed;
}

function renderTabs() {
  const tabs = [['inbox', 'Inbox', S.pending_count], ['trips', 'Trips & automations'], ['vehicles', 'Vehicles'], ['settings', 'Instructions'], ['report', 'Daily report'], ['activity', 'Activity log']];
  put($('#tabs'), tabs.map(([id, label, n]) => `<button type="button" role="tab" data-tab="${id}" aria-selected="${ui.tab === id}">${label}${n ? `<span class="count">${n}</span>` : ''}</button>`).join(''));
}

/** Re-render a region but keep its inner scroll positions. */
function putKeepingScroll(el, html, selectors) {
  const saved = selectors.map((sel) => $(sel, el)?.scrollTop ?? 0);
  const changed = put(el, html);
  if (changed) selectors.forEach((sel, i) => { const n = $(sel, el); if (n) n.scrollTop = saved[i]; });
  return changed;
}

function renderView() {
  const view = $('#view');
  const html = { inbox: inboxView, trips: tripsView, vehicles: vehiclesView, settings: settingsView, report: reportView, activity: activityView }[ui.tab]();
  const changed = putKeepingScroll(view, html, ['.msgs', '.convos']);
  if (changed && ui.tab === 'inbox') {
    // Jump to the newest message when the thread changes or something new arrives.
    const msgs = $('.msgs', view);
    const key = msgs ? `${msgs.dataset.trip}:${msgs.dataset.count}` : '';
    if (msgs && key !== ui.lastKey) msgs.scrollTop = msgs.scrollHeight;
    ui.lastKey = key;
  }
}

const openDetails = new Set();
const det = (key, summary, text) => `<details class="en" data-key="${key}" ${openDetails.has(key) ? 'open' : ''}><summary>${summary}</summary><p>${esc(text)}</p></details>`;
document.addEventListener('toggle', (e) => {
  const key = e.target.dataset?.key;
  if (key) (e.target.open ? openDetails.add(key) : openDetails.delete(key));
}, true);

// ----- inbox

function inboxView() {
  if (!ui.trip || !tripById(ui.trip)) ui.trip = (S.trips.find((t) => t.pending.length) || S.trips[0]).id;
  const list = S.trips.map((t) => {
    const last = t.messages[t.messages.length - 1];
    return `<button type="button" class="convo ${t.id === ui.trip ? 'on' : ''}" data-trip="${t.id}">
      <span class="avatar">${esc(initials(t.guest))}<span class="flag">${lc(t.language)}</span></span>
      <span class="convo-main">
        <span class="convo-top"><b>${esc(t.guest)}</b><small>${last ? esc(ago(last.at)) : ''}</small></span>
        <span class="convo-sub">${esc(t.vehicle)} · ${esc(t.code)}</span>
        <span class="convo-last">${t.pending.length ? `<span class="tag wait">Needs OK</span> ` : ''}${t.trip_no > 1 ? '<span class="tag back">Returning</span> ' : ''}${last ? esc(last.body) : ''}</span>
      </span></button>`;
  }).join('');
  return `<div class="inbox"><div class="convos">${list}</div>${threadView(tripById(ui.trip))}</div>`;
}

function threadView(t) {
  const msgs = t.messages.map((m) => (m.sender === 'guest' ? guestMsg(m) : hostMsg(m))).join('');
  const pending = t.pending.map(pendingCard).join('');
  return `<div class="thread">
    <div class="thread-head">
      <h2>${esc(t.guest)} ${lc(t.language)} <span class="tag ${t.phase}">${t.phase}</span>${t.trip_no > 1 ? `<span class="tag back">Returning guest · trip #${t.trip_no}</span>` : ''}</h2>
      <p>${esc(t.vehicle)} (${esc(t.plate)}) · ${esc(t.code)} · ${esc(t.start)} → ${esc(t.end)} · speaks ${esc(LANG[t.language] || t.language)}</p>
    </div>
    <div class="msgs" data-trip="${t.id}" data-count="${t.messages.length + t.pending.length}">${msgs || '<p class="empty">No messages yet.</p>'}${pending}</div>
  </div>`;
}

function guestMsg(m) {
  const r = m.meta;
  const meta = r ? `<div class="meta"><span class="chip">${esc(LANG[r.language] || r.language)}</span><span class="chip">${esc(r.topic)}</span>${r.engine === 'openai' ? `<span class="chip ai">confidence ${Math.round(r.confidence * 100)}%</span>` : ''}<span>${esc(clock(m.at))}</span></div>`
    : `<div class="meta"><span>${esc(clock(m.at))} · not read yet</span></div>`;
  const en = r?.message_en ? det(`g${m.id}`, 'Translate', r.message_en) : '';
  return `<div class="msg guest"><div class="bubble">${esc(m.body)}</div>${meta}${en}</div>`;
}

function hostMsg(m) {
  const r = m.meta;
  let chips = '';
  if (r) {
    if (r.kind !== 'reply') chips += `<span class="chip sched">Scheduled · ${esc(r.topic)}</span>`;
    if (r.decided_by === 'auto') chips += '<span class="chip auto">Sent automatically</span>';
    if (r.decided_by === 'host') chips += '<span class="chip you">Approved by you</span>';
    if (r.decided_by === 'host-edited') chips += '<span class="chip you">Edited by you</span>';
    if (r.engine === 'openai') chips += '<span class="chip ai">OpenAI</span>';
  }
  const en = r?.draft_en && r.decided_by !== 'host-edited' ? det(`h${m.id}`, 'In English', r.draft_en) : '';
  return `<div class="msg host"><div class="bubble">${esc(m.body)}</div><div class="meta">${chips}<span>${esc(clock(m.at))}</span></div>${en}</div>`;
}

function pendingCard(r) {
  const editing = ui.editOpen === r.id;
  const body = editing
    ? `<textarea data-edit="${r.id}" aria-label="Edit reply">${esc(ui.editing[r.id] ?? r.draft)}</textarea>`
    : `<div class="text">${esc(r.draft)}</div>${r.draft_en ? det(`p${r.id}`, 'In English', r.draft_en) : ''}`;
  const buttons = editing
    ? `<button type="button" class="btn ghost sm" data-cancel-edit>Cancel</button><button type="button" class="btn sm" data-decide="edit" data-id="${r.id}">Send edited reply</button>`
    : `<button type="button" class="btn danger sm" data-decide="reject" data-id="${r.id}">Reject</button><button type="button" class="btn ghost sm" data-open-edit="${r.id}">Edit</button><button type="button" class="btn sm" data-decide="approve" data-id="${r.id}">Approve & send</button>`;
  return `<div class="pending">
    <div class="pending-head">⏳ Waiting for your OK · ${esc(r.reason || '')}<span>also sent to Telegram</span></div>
    ${body}<div class="row">${buttons}</div></div>`;
}

// ----- trips

function tripsView() {
  const rows = [...S.trips].sort((a, b) => a.start_at - b.start_at).map((t) => `
    <tr>
      <td><b>${esc(t.code)}</b><br><span class="tag ${t.phase}">${t.phase}</span></td>
      <td>${esc(t.guest)} ${lc(t.language)}${t.trip_no > 1 ? `<br><span class="tag back">Returning · trip #${t.trip_no}</span>` : ''}<br><small class="muted">${esc(t.platform_user)}</small></td>
      <td>${esc(t.vehicle)}<br><small class="muted">${esc(t.plate)}</small></td>
      <td>${esc(t.start)}<br><small class="muted">to ${esc(t.end)}</small></td>
      <td><div class="auto-list">${t.schedule.map((x) => (x.done
        ? `<span class="done">✓ ${esc(x.kind)}</span>`
        : `<span class="due">⏰ ${esc(x.kind)} · ${esc(x.due)}</span>`)).join('')}</div></td>
    </tr>`).join('');
  return `<div class="pad">
    <div class="head-row"><h3>Trips and scheduled messages</h3><button type="button" class="btn sm" data-action="booking">Simulate a new booking</button></div>
    <p class="muted">Welcome, pickup instructions (24 h before) and return reminders (3 h before) go out automatically in each guest's language. Use <b>Skip ahead 6 h</b> to see the next ones fire.</p>
    <div class="table-wrap"><table><thead><tr><th>Trip</th><th>Guest</th><th>Vehicle</th><th>Dates</th><th>Automations</th></tr></thead><tbody>${rows}</tbody></table></div>
  </div>`;
}

// ----- vehicles

function vehiclesView() {
  const v = ui.vehicle;
  const cards = S.vehicles.map((x) => `
    <div class="card ${x.active ? '' : 'off'}">
      <b>${esc(x.name)}</b>
      <p>Plate ${esc(x.plate)} · lockbox ${esc(x.lockbox)}</p>
      <p>📍 ${esc(x.location)}</p>
      <label class="switch"><input type="checkbox" data-vehicle="${x.id}" ${x.active ? 'checked' : ''}> ${x.active ? 'Active' : 'Hidden from new bookings'}</label>
    </div>`).join('');
  return `<div class="pad">
    <div class="head-row"><h3>Vehicles</h3><span class="muted">No per-vehicle fees: add as many as you like.</span></div>
    <div class="cards">${cards}</div>
    <h3>Add a vehicle</h3>
    <form class="form" id="vehicle-form" novalidate>
      <label class="field">Name<input name="name" maxlength="60" placeholder="Ford Mustang Convertible" value="${esc(v.name)}"></label>
      <label class="field">Plate<input name="plate" maxlength="12" placeholder="9MUS118" value="${esc(v.plate)}"></label>
      <label class="field">Lockbox code<input name="lockbox" maxlength="12" placeholder="2468" value="${esc(v.lockbox)}"></label>
      <label class="field wide">Pickup and return location<input name="location" maxlength="120" placeholder="LAX Economy Parking, Lot C, row 9" value="${esc(v.location)}"></label>
      <div class="row wide field"><button type="submit" class="btn">Add vehicle</button></div>
    </form>
  </div>`;
}

// ----- settings

function settingsView() {
  const s = ui.settings || S.settings;
  const checks = S.approval_topics.map((t) => `<label><input type="checkbox" data-approval="${t.id}" ${s.approval[t.id] ? 'checked' : ''}> ${esc(t.label)}</label>`).join('');
  return `<div class="pad">
    <form class="form" id="settings-form" novalidate>
      <label class="field">Business name<input name="business" maxlength="60" value="${esc(s.business)}"></label>
      <label class="field">Sign replies as<input name="host" maxlength="30" value="${esc(s.host)}"></label>
      <label class="field">Late return grace (minutes)<input name="grace" type="number" min="0" max="240" value="${esc(s.grace)}"></label>
      <label class="field">Late fee per hour ($)<input name="late_fee" type="number" min="0" max="500" value="${esc(s.late_fee)}"></label>
      <div class="field wide"><label class="switch"><input type="checkbox" name="auto_send" ${s.auto_send ? 'checked' : ''}> Send routine replies automatically</label>
        <small>Off: every reply, including scheduled ones, waits for your approval.</small></div>
      <div class="field wide">Always ask me before replying about
        <div class="checks">${checks}</div>
        <small>Replies the assistant is unsure about always come to you, whatever is ticked here.</small></div>
      <label class="field wide">Instructions for the AI
        <textarea name="instructions" maxlength="2000">${esc(s.instructions)}</textarea>
        <small>Plain English, like briefing an assistant. Used by the OpenAI engine; the built-in templates use the fields above.</small></label>
      <div class="row wide field"><button type="button" class="btn ghost" data-action="discard-settings">Discard changes</button><button type="submit" class="btn">Save</button></div>
    </form>
  </div>`;
}

// ----- report

function reportView() {
  const r = S.report;
  const stat = (n, label) => `<div class="stat"><b>${n}</b><small>${label}</small></div>`;
  const langs = Object.entries(r.languages).map(([k, v]) => `${esc(k)} ${v}`).join(' · ') || 'none yet';
  return `<div class="pad">
    <div class="head-row"><h3>Last 24 hours</h3><button type="button" class="btn sm" data-action="report">Send to Telegram</button></div>
    <div class="stats">
      ${stat(r.received, 'Messages received')}
      ${stat(r.auto, 'Answered automatically')}
      ${stat(r.avg_response === null ? '–' : `${r.avg_response} s`, 'Average reply time')}
      ${stat(r.approved + r.edited, 'Approved or edited by you')}
      ${stat(r.pending, 'Waiting for you')}
      ${stat(r.scheduled, 'Scheduled messages sent')}
    </div>
    <p><b>Guest languages:</b> ${langs}</p>
    <h3>Next 24 hours</h3>
    <p><b>Pickups</b></p><ul class="list">${r.pickups.map((x) => `<li>${esc(x)}</li>`).join('') || '<li class="muted">None</li>'}</ul>
    <p><b>Returns</b></p><ul class="list">${r.returns.map((x) => `<li>${esc(x)}</li>`).join('') || '<li class="muted">None</li>'}</ul>
    <p class="muted">In the real install this report arrives on Telegram every evening at a time you choose.</p>
  </div>`;
}

// ----- activity

function activityView() {
  return `<div class="pad"><ul class="log">${S.activity.map((a) => `<li class="${a.level}"><time>${esc(clock(a.at))}</time><span>${esc(a.text)}</span></li>`).join('')}</ul></div>`;
}

// ----- guest simulator

function renderGuest() {
  const open = S.trips.filter((t) => t.phase !== 'completed').sort((a, b) => a.start_at - b.start_at);
  if (!ui.guestTrip || !open.some((t) => t.id === ui.guestTrip)) ui.guestTrip = open[0]?.id;
  put($('#guest'), `
    <h3>Play the guest</h3>
    <p>Your message lands in the rental platform's inbox. The assistant checks it every few seconds.</p>
    <select id="guest-trip" aria-label="Trip">${open.map((t) => `<option value="${t.id}" ${t.id === ui.guestTrip ? 'selected' : ''}>${esc(t.guest)} (${esc(LANG[t.language] || t.language)}) · ${esc(t.vehicle)} · ${esc(t.code)}</option>`).join('')}</select>
    <div class="presets">${PRESETS.map((p, i) => `<button type="button" class="preset" data-preset="${i}">${lc(p.lang)} ${esc(p.label)}</button>`).join('')}</div>
    <textarea id="guest-text" maxlength="500" placeholder="Write as the guest, in any language…">${esc(ui.guestText)}</textarea>
    <div class="row"><small>Try English, Spanish, French, German or Portuguese</small><button type="button" class="btn" data-action="send-guest">Send as guest</button></div>`);
}

// ----- telegram phone

function renderPhone() {
  const items = S.telegram.map((t) => {
    const cls = t.kind === 'alert' ? 'alert' : t.kind === 'report' ? 'report' : '';
    let extra = '';
    if (t.kind === 'approval' && t.reply_id) {
      if (t.reply_status === 'pending' && ui.phoneEdit === t.reply_id) {
        extra = `<div class="tg-edit"><textarea data-phone-edit="${t.reply_id}" aria-label="Edit reply">${esc(ui.phoneText[t.reply_id] ?? t.draft)}</textarea>
          <div class="row"><button type="button" class="btn ghost sm" data-phone-cancel>Cancel</button><button type="button" class="btn sm" data-decide="edit" data-id="${t.reply_id}" data-from="phone">Send</button></div></div>`;
      } else if (t.reply_status === 'pending') {
        extra = `<div class="tg-btns"><button type="button" data-decide="approve" data-id="${t.reply_id}">✅ Approve</button><button type="button" data-phone-open="${t.reply_id}">✏️ Edit</button><button type="button" data-decide="reject" data-id="${t.reply_id}">❌ Reject</button></div>`;
      } else {
        const done = { host: '✅ Approved and sent', 'host-edited': '✏️ Edited and sent', auto: '✅ Sent' }[t.decided_by] || '❌ Rejected, nothing sent';
        extra = `<div class="tg-done">${done}</div>`;
      }
    }
    return `<div class="tg-msg ${cls}"><div class="tx">${esc(t.text)}</div><time>${esc(clock(t.created_at))}</time></div>${extra}`;
  }).join('');
  const tg = $('#tg');
  const changed = putKeepingScroll(tg, `<div class="tg-head"><span class="avatar">R</span><div><b>RentPilot Bot</b><small>bot · your private chat</small></div></div><div class="tg-body">${items}</div>`, ['.tg-body']);
  if (changed && S.telegram.length !== ui.tgCount) {
    const body = $('.tg-body', tg);
    body.scrollTop = body.scrollHeight;
    if (ui.tgCount && S.telegram.length > ui.tgCount && S.telegram[S.telegram.length - 1].kind === 'approval') toast('📱 New approval request on your phone');
    ui.tgCount = S.telegram.length;
  }
}

// ---------- events

async function act(fn, okMsg) {
  if (ui.busy) return;
  ui.busy = true;
  try {
    S = await fn();
    render();
    if (okMsg) toast(okMsg);
  } catch (err) {
    toast(err.message, true);
  } finally {
    ui.busy = false;
  }
}

document.addEventListener('click', (e) => {
  const el = e.target.closest('button, [data-trip]');
  if (!el || el.disabled) return;
  const d = el.dataset;
  if (d.tab) { ui.tab = d.tab; ui.settings = null; render(); return; }
  if (d.trip && el.classList.contains('convo')) { ui.trip = Number(d.trip); ui.editOpen = null; renderView(); return; }
  if (d.control) {
    const msgs = { pause: 'Automation paused', resume: 'Automation resumed', crash: 'Crashed it. Watch the status and your phone.', skip: 'Moved the clock 6 hours ahead', reset: 'Demo reset' };
    if (d.control === 'reset') Object.assign(ui, { trip: null, editOpen: null, phoneEdit: null, editing: {}, phoneText: {}, guestText: '', settings: null, tgCount: 0 });
    act(() => api('POST', `/api/control/${d.control}`), msgs[d.control]);
    return;
  }
  if (d.decide) {
    const id = Number(d.id);
    const text = d.decide === 'edit' ? (d.from === 'phone' ? ui.phoneText[id] : ui.editing[id]) : undefined;
    const msgs = { approve: 'Approved. The reply was posted to the guest.', edit: 'Your edited reply was posted.', reject: 'Rejected. Nothing was sent.' };
    act(async () => {
      const data = await api('POST', `/api/replies/${id}/${d.decide}`, { text });
      ui.editOpen = null; ui.phoneEdit = null;
      return data;
    }, msgs[d.decide]);
    return;
  }
  if (d.openEdit) { ui.editOpen = Number(d.openEdit); renderView(); $('[data-edit]')?.focus(); return; }
  if ('cancelEdit' in d) { ui.editOpen = null; renderView(); return; }
  if (d.phoneOpen) { ui.phoneEdit = Number(d.phoneOpen); renderPhone(); $('[data-phone-edit]')?.focus(); return; }
  if ('phoneCancel' in d) { ui.phoneEdit = null; renderPhone(); return; }
  if (d.preset) {
    const p = PRESETS[Number(d.preset)];
    const trip = S.trips.find((t) => t.code === p.code && t.phase !== 'completed');
    if (trip) ui.guestTrip = trip.id;
    ui.guestText = p.text;
    $('#guest').dataset.html = '';
    renderGuest();
    return;
  }
  if (d.action === 'send-guest') {
    const tripId = Number($('#guest-trip').value);
    const body = ui.guestText.trim();
    if (!body) { toast('Write a message first', true); return; }
    act(async () => {
      const data = await api('POST', '/api/simulate/message', { reservation_id: tripId, body });
      ui.guestText = ''; ui.trip = tripId; ui.tab = 'inbox';
      $('#guest').dataset.html = '';
      return data;
    }, 'Sent. The assistant will pick it up on its next check.');
    return;
  }
  if (d.action === 'booking') { act(() => api('POST', '/api/simulate/booking'), 'New booking received. The welcome message goes out on the next check.'); return; }
  if (d.action === 'report') { act(() => api('POST', '/api/report/send'), 'Report sent to your phone'); return; }
  if (d.action === 'discard-settings') { ui.settings = null; $('#view').dataset.html = ''; renderView(); }
});

document.addEventListener('input', (e) => {
  const t = e.target;
  if (t.dataset.edit) ui.editing[t.dataset.edit] = t.value;
  else if (t.dataset.phoneEdit) ui.phoneText[t.dataset.phoneEdit] = t.value;
  else if (t.id === 'guest-text') ui.guestText = t.value;
  else if (t.id === 'guest-trip') ui.guestTrip = Number(t.value);
  else if (t.closest('#vehicle-form')) ui.vehicle[t.name] = t.value;
  else if (t.closest('#settings-form')) {
    ui.settings = ui.settings || structuredClone(S.settings);
    if (t.dataset.approval) ui.settings.approval[t.dataset.approval] = t.checked;
    else if (t.type === 'checkbox') ui.settings[t.name] = t.checked;
    else ui.settings[t.name] = t.value;
  }
});

document.addEventListener('change', (e) => {
  const t = e.target;
  if (t.id === 'guest-trip') ui.guestTrip = Number(t.value);
  if (t.dataset.vehicle) act(() => api('PATCH', `/api/vehicles/${t.dataset.vehicle}`, { active: t.checked }));
});

document.addEventListener('submit', (e) => {
  e.preventDefault();
  if (e.target.id === 'vehicle-form') {
    act(async () => {
      const data = await api('POST', '/api/vehicles', ui.vehicle);
      ui.vehicle = { name: '', plate: '', location: '', lockbox: '' };
      document.activeElement?.blur();
      return data;
    }, 'Vehicle added');
  } else if (e.target.id === 'settings-form') {
    const s = ui.settings || S.settings;
    act(async () => {
      const data = await api('PUT', '/api/settings', { ...s, grace: Number(s.grace), late_fee: Number(s.late_fee) });
      ui.settings = null;
      document.activeElement?.blur();
      return data;
    }, 'Saved. New replies use these settings.');
  }
});

// ---------- start

async function refresh() {
  if (document.hidden || ui.busy) return;
  try {
    S = await api('GET', '/api/state');
    render();
  } catch (err) {
    put($('#status'), `<span class="pill bad">Can't reach the server: ${esc(err.message)}</span>`);
  }
}

refresh();
setInterval(refresh, 2000);
