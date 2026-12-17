const API_HOST = location.hostname === 'localhost' ? '127.0.0.1' : location.hostname;
const API_BASE = window.STUDYMATE_API_BASE || (location.port === '5500'
  ? `${location.protocol}//${API_HOST}:5000/api`
  : '/api');
const state = { data: null, health: null, calendarAnchor: new Date(), calendarRange: 'week', activeView: 'overview' };
const toast = document.querySelector('#toast');
const pendingOperations = new Set();
let toastTimer;

const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
const dateOnly = value => value ? new Date(`${String(value).slice(0, 10)}T12:00:00`) : null;
const formatDate = (value, options = { month: 'short', day: 'numeric' }) => {
  const d = value ? new Date(value) : null;
  return d && !Number.isNaN(d.valueOf()) ? new Intl.DateTimeFormat(undefined, options).format(d) : 'Date not set';
};
const dateInput = value => value ? String(value).slice(0, 10) : '';
const timeLabel = value => value ? formatDate(value, { hour: 'numeric', minute: '2-digit' }) : '';
const events = () => state.data?.events || [];
const subjects = () => state.data?.subjects || [];

function showToast(message, type = '') {
  toast.textContent = message;
  toast.className = `toast visible ${type}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('visible'), 4500);
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, options);
  } catch (error) {
    const server = location.port === '5500' ? `http://${API_HOST}:5000` : location.origin;
    throw new Error(`Cannot reach the StudyMate backend at ${API_BASE}. Start it with “python backend/app.py” (expected at ${server}) and reload this page. (${error.message})`);
  }
  let payload = {};
  try { payload = await response.json(); } catch { /* report status for non-JSON proxy errors */ }
  if (!response.ok) {
    const error = new Error(payload.error || `StudyMate API returned HTTP ${response.status}.`);
    error.httpStatus = response.status;
    throw error;
  }
  return payload;
}

const jsonOptions = (method, body) => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

function memoryNotice(memory) {
  if (memory && memory.stored === false) showToast(memory.message || 'The workspace was saved, but Hindsight memory was not updated.', 'warning');
}

function setBusy(form, busy, label='Saving…') {
  const button=form.querySelector('[type="submit"],button:not([type])');
  if(!button)return;
  if(busy){button.dataset.originalLabel=button.textContent;button.disabled=true;button.setAttribute('aria-busy','true');button.textContent=label;}
  else{button.disabled=false;button.removeAttribute('aria-busy');button.textContent=button.dataset.originalLabel||button.textContent;delete button.dataset.originalLabel;}
}

async function loadHealth() {
  try {
    state.health = await api('/health');
    const h = state.health;
    const ready = h.integrations?.groq && h.integrations?.hindsight && h.database;
    document.querySelector('#memory-status').textContent = ready ? 'AI memory configured' : (!h.integrations?.hindsight ? 'Hindsight setup needed' : (!h.integrations?.groq ? 'Groq setup needed' : 'Database unavailable'));
    document.querySelector('#memory-pip').className = `memory-pip ${ready ? 'ready' : 'warn'}`;
    document.querySelector('#assistant-status').textContent = ready ? 'Groq + Hindsight configured' : 'Setup needs attention';
    document.querySelector('#database-status').textContent = h.database ? 'SQLite connected' : 'Database unavailable';
    document.querySelector('#integration-settings').innerHTML = [
      ['Flask API', 'Reachable'], ['SQLite workspace', h.database ? 'Connected' : 'Unavailable'],
      ['Groq', h.integrations?.groq ? 'Key configured' : 'Key missing'],
      ['Hindsight Cloud', h.integrations?.hindsight ? 'Key and bank configured' : 'Configuration missing'],
    ].map(([name, value]) => `<div class="integration-row"><span>${esc(name)}</span><span>${esc(value)}</span></div>`).join('');
  } catch (error) {
    const backendReachable = Boolean(error.httpStatus);
    document.querySelector('#memory-status').textContent = backendReachable ? 'Database unavailable' : 'Backend unavailable';
    document.querySelector('#memory-pip').className = 'memory-pip warn';
    document.querySelector('#assistant-status').textContent = backendReachable ? 'Workspace unavailable' : 'Backend unavailable';
    document.querySelector('#database-status').textContent = backendReachable ? 'Database unavailable' : 'Backend unavailable';
    document.querySelector('#integration-settings').innerHTML = `<div class="empty">${esc(error.message)}</div>`;
    showToast(error.message, 'error');
  }
}

async function refresh({ silent = false } = {}) {
  try {
    state.data = await api('/state');
    renderAll();
  } catch (error) {
    if (!silent) showToast(error.message, 'error');
    throw error;
  }
}

function renderAffected(names) {
  const renderers = {
    overview: renderOverview, subjects: renderSubjects, study: renderStudyRoom,
    assistant: renderAssistantContext, calendar: renderCalendar, assignments: renderAssignments,
    coding: renderCoding, performance: renderPerformance,
  };
  for (const name of names) renderers[name]?.();
}

function optimisticCreate(path, data) {
  if(!state.data)return null;
  const id = -Date.now();
  let item;
  let affected = [];
  if (path === '/subjects') {
    item = { id, name: data.name.trim(), topics: [], marks: [], completed_topics: 0, total_topics: 0, progress: 0, upcoming_tests: [] };
    state.data.subjects.push(item); affected = ['subjects','overview','study','assistant'];
  } else if (/^\/subjects\/\d+\/topics$/.test(path)) {
    const subject = state.data.subjects.find(s => String(s.id) === path.split('/')[2]);
    if (!subject) return null;
    item = { id, subject_id: subject.id, title: data.title.trim(), chapter: data.chapter.trim(), status: 'pending' };
    subject.topics.push(item); subject.total_topics++; subject.progress = Math.round(subject.completed_topics * 100 / subject.total_topics);
    affected = ['subjects','overview','study','assistant'];
  } else if (/^\/subjects\/\d+\/marks$/.test(path)) {
    const subject = state.data.subjects.find(s => String(s.id) === path.split('/')[2]);
    if (!subject) return null;
    item = { id, subject_id: subject.id, label: data.label.trim(), score: Number(data.score), max_score: Number(data.max_score), held_on: data.held_on || null };
    subject.marks.push(item); affected = ['subjects','performance','overview'];
  } else if (path === '/goals') {
    const subject = state.data.subjects.find(s => String(s.id) === String(data.subject_id));
    item = { id, subject_id: subject?.id || null, subject_name: subject?.name || null, title: data.title.trim(), cadence: data.cadence, target_date: data.target_date || null, completed: 0 };
    state.data.goals.unshift(item); affected = ['study','overview','assistant'];
  } else if (path === '/study/sessions') {
    const subject = state.data.subjects.find(s => String(s.id) === String(data.subject_id));
    item = { id, subject_id: subject?.id || null, subject_name: subject?.name || null, minutes: Number(data.minutes), note: data.note || '', studied_at: new Date().toISOString() };
    state.data.today_sessions.unshift(item); state.data.today_minutes += item.minutes; state.data.week_minutes += item.minutes;
    affected = ['study','overview'];
  } else if (path === '/events') {
    const subject = state.data.subjects.find(s => String(s.id) === String(data.subject_id));
    item = { id, ...data, subject_id: subject?.id || null, subject_name: subject?.name || null, starts_at: data.starts_at, confirmed: 1, source_message: '' };
    state.data.events.push(item); affected = ['calendar','assignments','overview','subjects'];
  } else if (path === '/coding-profiles') {
    item = { id, platform: data.platform.trim(), url: data.url.trim(), rating: data.rating ? Number(data.rating) : null };
    state.data.coding_profiles.push(item); affected = ['coding','overview'];
  } else return null;
  renderAffected(affected);
  return {
    rollback() {
      if (path === '/subjects') state.data.subjects = state.data.subjects.filter(x => x !== item);
      else if (path === '/goals') state.data.goals = state.data.goals.filter(x => x !== item);
      else if (path === '/study/sessions') { state.data.today_sessions = state.data.today_sessions.filter(x => x !== item); state.data.today_minutes -= item.minutes; state.data.week_minutes -= item.minutes; }
      else if (path === '/events') state.data.events = state.data.events.filter(x => x !== item);
      else if (path === '/coding-profiles') state.data.coding_profiles = state.data.coding_profiles.filter(x => x !== item);
      else if (path.includes('/topics')) { const s = state.data.subjects.find(x => x.id === item.subject_id); if (s) { s.topics = s.topics.filter(x => x !== item); s.total_topics--; s.progress = s.total_topics ? Math.round(s.completed_topics * 100 / s.total_topics) : 0; } }
      else if (path.includes('/marks')) { const s = state.data.subjects.find(x => x.id === item.subject_id); if (s) s.marks = s.marks.filter(x => x !== item); }
      renderAffected(affected);
    },
    commit(result) { if (result.id != null) item.id = result.id; if (result.name) item.name = result.name; },
  };
}

function navigate(view) {
  if (!document.querySelector(`#view-${view}`)) return;
  state.activeView = view;
  document.querySelectorAll('.view').forEach(section => section.classList.toggle('active', section.id === `view-${view}`));
  document.querySelectorAll('.nav-link[data-view]').forEach(button => button.classList.toggle('active', button.dataset.view === view));
  const label = document.querySelector(`.nav-link[data-view="${view}"]`)?.textContent.trim() || 'Overview';
  document.querySelector('#crumb').innerHTML = `Your space <span>/</span> <b>${esc(label)}</b>`;
  if (view === 'timetable' || view === 'assignments') renderCalendar();
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function empty(icon, title, copy) {
  return `<div class="empty"><div class="empty-illustration">${icon}</div><strong>${esc(title)}</strong>${esc(copy)}</div>`;
}

function renderOverview() {
  const data = state.data;
  const name = data.profile.name?.trim();
  const first = name ? name.split(/\s+/)[0] : '';
  document.querySelector('#greeting').textContent = first ? `A great day to make progress, ${first}.` : 'A clearer path to your goals.';
  const exams = events().filter(e => e.event_type === 'exam' && new Date(e.starts_at) >= new Date()).length;
  const assignments = events().filter(e => e.event_type === 'assignment').length;
  const topicsDone = subjects().reduce((sum, s) => sum + s.completed_topics, 0);
  document.querySelector('#overview-stats').innerHTML = [
    ['▤', subjects().length, 'Active subjects'], ['◷', `${data.today_minutes}m`, 'Study time today'],
    ['▦', exams, 'Upcoming exams'], ['☷', assignments, 'Open deadlines'],
  ].map(([icon, value, label], i) => `<div class="stat-card" style="animation-delay:${i * 60}ms"><span class="stat-icon">${icon}</span><div><div class="stat-value">${esc(value)}</div><div class="stat-label">${label}</div></div></div>`).join('');

  const activeGoals = data.goals.filter(goal => !goal.completed);
  document.querySelector('#today-plan').innerHTML = activeGoals.length
    ? activeGoals.slice(0, 4).map(goal => `<div class="plan-item"><input type="checkbox" data-action="goal-complete" data-id="${goal.id}" aria-label="Complete ${esc(goal.title)}"><div class="plan-item-main"><b>${esc(goal.title)}</b><small>${esc(goal.subject_name || 'Any subject')} · ${esc(goal.cadence)}${goal.target_date ? ` · ${esc(formatDate(dateOnly(goal.target_date), { month: 'short', day: 'numeric' }))}` : ''}</small></div><span class="due-pill">${esc(goal.cadence)}</span></div>`).join('')
    : empty('✧', 'Set a study intention', 'Add a goal in your Study Room and it will show up here.');

  const upcoming = events().filter(e => new Date(e.starts_at) >= new Date()).sort((a,b) => a.starts_at.localeCompare(b.starts_at)).slice(0, 4);
  document.querySelector('#upcoming-list').innerHTML = upcoming.length ? upcoming.map(event => `<div class="stack-item"><span class="stack-icon">${event.event_type === 'exam' ? '▦' : '◷'}</span><div class="stack-copy"><b>${esc(event.title)}</b><small>${esc(formatDate(event.starts_at, { weekday: 'short', month: 'short', day: 'numeric' }))}${event.event_type === 'exam' ? ' · Exam' : event.event_type === 'assignment' ? ' · Deadline' : ''}</small></div></div>`).join('') : empty('▦', 'Nothing scheduled yet', 'Add an exam or deadline to your timetable.');

  document.querySelector('#subject-progress').innerHTML = subjects().length ? subjects().map(s => `<div class="progress-row"><b>${esc(s.name)}</b><div class="progress-track"><div class="progress-fill" style="width:${s.progress}%"></div></div><span class="progress-count">${s.total_topics ? `${s.completed_topics}/${s.total_topics} topics` : 'Add topics'}</span></div>`).join('') : empty('▤', 'Your subjects live here', 'Add a subject to start tracking your syllabus.');

  const conversations = data.conversations;
  document.querySelector('#recent-conversations').innerHTML = conversations.length ? conversations.map(c => `<div class="stack-item"><span class="stack-icon">✳</span><div class="stack-copy"><b>${esc(c.question)}</b><small>${esc(c.subject || 'General study')} · ${esc(formatDate(c.created_at, { month: 'short', day: 'numeric' }))}</small></div></div>`).join('') : empty('✳', 'Start a conversation', 'Your recent AI study chats will appear here.');
  const tasks = events().filter(e => e.event_type === 'assignment').sort((a,b) => a.starts_at.localeCompare(b.starts_at)).slice(0, 4);
  document.querySelector('#pending-tasks').innerHTML = tasks.length ? tasks.map(e => `<div class="stack-item"><span class="stack-icon">☷</span><div class="stack-copy"><b>${esc(e.title)}</b><small>Due ${esc(formatDate(e.starts_at, { month: 'short', day: 'numeric' }))}</small></div></div>`).join('') : empty('☷', 'No deadlines added', 'Add a confirmed assignment to keep it on your radar.');
  const coding = data.coding_profiles;
  document.querySelector('#coding-summary').innerHTML = coding.length ? coding.slice(0, 3).map(c => `<div class="stack-item"><span class="stack-icon">⌘</span><div class="stack-copy"><b>${esc(c.platform)}</b><small>${c.rating == null ? 'Manual profile link · no rating added' : `Manual rating: ${esc(c.rating)}`}</small></div></div>`).join('') : empty('⌘', 'Add coding profiles', 'Save your profile links and any ratings you enter manually.');
  const marks = subjects().flatMap(s => s.marks.map(m => ({ ...m, subject: s.name })));
  document.querySelector('#performance-summary').innerHTML = marks.length || data.profile.cgpa != null ? `${data.profile.cgpa != null ? `<div class="performance-number">${esc(data.profile.cgpa)}<small style="font-size:.8em"> CGPA</small></div>` : ''}<div class="body-copy">${marks.length ? `${marks.length} assessment${marks.length===1?'':'s'} recorded across your subjects` : 'No assessment marks recorded yet.'}</div>` : empty('↗', 'No marks recorded', 'Add assessment results to see your academic summary.');
}

function renderSubjects() {
  const target = document.querySelector('#subjects-list');
  if (!subjects().length) { target.innerHTML = `<article class="card">${empty('▤', 'Start with a subject', 'Add a course above, then add chapters and topics to track your progress.')}</article>`; return; }
  target.innerHTML = subjects().map(subject => {
    const groups = Object.groupBy ? Object.groupBy(subject.topics, t => t.chapter || 'Topics') : subject.topics.reduce((acc,t) => ((acc[t.chapter || 'Topics'] ||= []).push(t), acc), {});
    const chapters = Object.entries(groups).map(([chapter, topics]) => `<div class="chapter-group"><div class="chapter-title">${esc(chapter)}</div>${topics.map(topic => `<div class="topic-row ${topic.status === 'completed' ? 'completed' : ''}"><label><input type="checkbox" data-action="topic-toggle" data-id="${topic.id}" ${topic.status === 'completed' ? 'checked' : ''}><span>${esc(topic.title)}</span></label><button type="button" class="topic-remove" data-action="topic-delete" data-id="${topic.id}" aria-label="Delete topic">×</button></div>`).join('')}</div>`).join('');
    const marks = subject.marks.map(mark => `<span class="mark-chip">${esc(mark.label)}: ${esc(mark.score)}/${esc(mark.max_score)}</span>`).join('');
    const tests = (subject.upcoming_tests || []).map(event => `<div class="session-line">${esc(event.title)} · ${esc(formatDate(event.starts_at))}</div>`).join('');
    return `<article class="card subject-card" data-subject="${subject.id}"><div class="subject-card-top"><span class="subject-bullet"></span><div><h2>${esc(subject.name)}</h2><div class="subject-progress-meta"><span>${subject.completed_topics} of ${subject.total_topics} topics complete</span><span>${subject.total_topics ? `${subject.progress}%` : ''}</span></div><div class="progress-track"><div class="progress-fill" style="width:${subject.progress}%"></div></div></div><div class="subject-card-actions"><button type="button" class="tiny-action" data-action="subject-edit" data-id="${subject.id}">Edit</button><button type="button" class="tiny-action danger" data-action="subject-delete" data-id="${subject.id}">Delete</button></div></div>${chapters || `<div class="empty-inline">Add chapters and topics to track completed work.</div>`}<form class="mini-add-form" data-form="topic" data-subject="${subject.id}"><input name="chapter" placeholder="Chapter (optional)" aria-label="Chapter name"><input name="title" placeholder="New topic" aria-label="Topic name" required><button aria-label="Add topic">＋</button></form><details class="assessment-box"><summary>Record subject marks</summary><form class="assessment-fields" data-form="mark" data-subject="${subject.id}"><input name="label" placeholder="Test / exam" required aria-label="Assessment name"><input name="score" type="number" min="0" step="any" placeholder="Score" required aria-label="Score"><input name="max_score" type="number" min="0.01" step="any" placeholder="Out of" required aria-label="Maximum score"><input name="held_on" type="date" aria-label="Assessment date"><button>Add</button></form><div>${marks}</div>${tests ? `<div class="chapter-title">Upcoming subject tests</div>${tests}` : ""}</details></article>`;
  }).join('');
}

function renderStudyRoom() {
  const data = state.data;
  document.querySelector('#study-stats').innerHTML = [
    ['◷', `${data.today_minutes}m`, 'Focused today'], ['▦', `${data.week_minutes}m`, 'Focused this week'],
    ['✓', subjects().reduce((n,s)=>n+s.completed_topics,0), 'Topics completed'], ['✧', data.goals.filter(g=>!g.completed).length, 'Active goals'],
  ].map(([icon,value,label])=>`<div class="stat-card"><span class="stat-icon">${icon}</span><div><div class="stat-value">${esc(value)}</div><div class="stat-label">${label}</div></div></div>`).join('');
  document.querySelector('#study-topics').innerHTML = subjects().length ? subjects().map(s => `<div class="chapter-group"><div class="chapter-title">${esc(s.name)} · ${s.completed_topics}/${s.total_topics} done</div>${s.topics.map(t=>`<label class="topic-row ${t.status==='completed'?'completed':''}"><input type="checkbox" data-action="topic-toggle" data-id="${t.id}" ${t.status==='completed'?'checked':''}><span>${esc(t.chapter ? `${t.chapter} — ` : '')}${esc(t.title)}</span></label>`).join('')||'<div class="empty-inline">No topics added yet.</div>'}</div>`).join('') : empty('▤','Add your first subject','Your chapters and topics will become a focused study checklist.');
  const options = `<option value="">Any subject</option>`+subjects().map(s=>`<option value="${s.id}">${esc(s.name)}</option>`).join('');
  document.querySelector('#goal-subject').innerHTML=options;
  document.querySelector('#session-subject').innerHTML=`<option value="">General study</option>`+subjects().map(s=>`<option value="${s.id}">${esc(s.name)}</option>`).join('');
  document.querySelector('#event-subject').innerHTML=`<option value="">General</option>`+subjects().map(s=>`<option value="${s.id}">${esc(s.name)}</option>`).join('');
  document.querySelector('#goals-list').innerHTML = state.data.goals.length ? state.data.goals.map(g=>`<div class="goal-item ${g.completed?'completed':''}"><input type="checkbox" aria-label="Complete ${esc(g.title)}" data-action="goal-complete" data-id="${g.id}" ${g.completed?'checked':''}><span>${esc(g.title)}<br><small>${esc(g.subject_name||'Any subject')} · ${esc(g.cadence)}</small></span><button type="button" class="topic-remove" data-action="goal-delete" data-id="${g.id}" aria-label="Delete goal">×</button></div>`).join('') : '<div class="empty-inline">No study goals yet. Add one above.</div>';
  document.querySelectorAll('.session-history').forEach(node=>node.remove());
  document.querySelector('#study-stats').insertAdjacentHTML('afterend', `<div class="session-history card"><h3>Today’s focus sessions</h3>${data.today_sessions.length ? data.today_sessions.map(s=>`<div class="session-line">${esc(s.minutes)} min · ${esc(s.subject_name||'General study')}${s.note?` · ${esc(s.note)}`:''} · ${esc(timeLabel(s.studied_at))}</div>`).join('') : '<div class="empty-inline">No sessions logged today yet.</div>'}</div>`);
}

function renderAssistantContext() {
  const p=state.data.profile;
  const items=[];
  if(p.name) items.push(`Student: ${p.name}`);
  if(p.branch||p.year) items.push(`Program: ${[p.branch,p.year].filter(Boolean).join(' · ')}`);
  if(subjects().length) items.push(`Subjects: ${subjects().map(s=>`${s.name} (${s.completed_topics}/${s.total_topics} topics)`).join(', ')}`);
  const active=state.data.goals.filter(g=>!g.completed);
  if(active.length) items.push(`Current goals: ${active.slice(0,3).map(g=>g.title).join('; ')}`);
  document.querySelector('#assistant-context-content').innerHTML=items.length?items.map(x=>`<div class="context-chip">${esc(x)}</div>`).join(''):`<div class="empty-inline">Add a profile, subjects, and study goals to build context. StudyMate only claims saved memories after Hindsight confirms them.</div>`;
  document.querySelector('#chat-subject').innerHTML=`<option value="">General question</option>`+subjects().map(s=>`<option value="${s.id}">${esc(s.name)}</option>`).join('');
}

function renderCalendar() {
  if (!document.querySelector('#calendar-content')) return;
  const container=document.querySelector('#calendar-content');
  let list=events().slice().sort((a,b)=>a.starts_at.localeCompare(b.starts_at));
  const anchor=new Date(state.calendarAnchor);
  if(state.calendarRange==='day'){
    const start=new Date(anchor);start.setHours(0,0,0,0);const end=new Date(start);end.setDate(start.getDate()+1);
    list=list.filter(e=>new Date(e.starts_at)>=start&&new Date(e.starts_at)<end);
    document.querySelector('#calendar-heading').textContent=anchor.toDateString()===new Date().toDateString()?'Today':formatDate(anchor,{weekday:'long',month:'long',day:'numeric'});
    container.innerHTML=eventListMarkup(list);
  }else if(state.calendarRange==='week'){
    const start=new Date(anchor);start.setDate(anchor.getDate()-((anchor.getDay()+6)%7));start.setHours(0,0,0,0);
    const end=new Date(start);end.setDate(start.getDate()+7);
    list=list.filter(e=>new Date(e.starts_at)>=start&&new Date(e.starts_at)<end);
    document.querySelector('#calendar-heading').textContent=`Week of ${formatDate(start,{month:'long',day:'numeric'})}`;
    container.innerHTML=eventListMarkup(list);
  }else if(state.calendarRange==='month'){
    const first=new Date(anchor.getFullYear(),anchor.getMonth(),1);const mondayOffset=(first.getDay()+6)%7;
    const gridStart=new Date(first);gridStart.setDate(1-mondayOffset);
    const end=new Date(anchor.getFullYear(),anchor.getMonth()+1,1);
    list=list.filter(e=>new Date(e.starts_at)>=first&&new Date(e.starts_at)<end);
    document.querySelector('#calendar-heading').textContent=new Intl.DateTimeFormat(undefined,{month:'long',year:'numeric'}).format(first);
    const days=['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];let cells='';
    for(let i=0;i<42;i++){const day=new Date(gridStart);day.setDate(gridStart.getDate()+i);const matches=list.filter(e=>new Date(e.starts_at).toDateString()===day.toDateString());cells+=`<div class="month-cell ${day.getMonth()!==anchor.getMonth()?'muted':''} ${day.toDateString()===new Date().toDateString()?'today':''}"><span class="month-day">${day.getDate()}</span>${matches.slice(0,2).map(e=>`<span class="month-event" title="${esc(e.title)}">${esc(e.title)}</span>`).join('')}${matches.length>2?`<span class="month-event">+${matches.length-2} more</span>`:''}</div>`;}
    container.innerHTML=`<div class="calendar-weekdays">${days.map(d=>`<span>${d}</span>`).join('')}</div><div class="month-grid">${cells}</div><div class="event-list" style="margin-top:15px">${eventListMarkup(list)}</div>`;
  }else{
    const now=new Date();list=list.filter(e=>new Date(e.starts_at)>=new Date(now.getFullYear(),now.getMonth(),now.getDate()));
    document.querySelector('#calendar-heading').textContent='All upcoming events';container.innerHTML=eventListMarkup(list);
  }
}

function eventListMarkup(list){
  if(!list.length)return empty('▦','No events in this view','Add an exam, assignment, study session, or important date.');
  return `<div class="event-list">${list.map(e=>`<div class="event-row"><div class="event-date"><b>${esc(formatDate(e.starts_at,{month:'short',day:'numeric'}))}</b>${esc(formatDate(e.starts_at,{weekday:'short'}))} ${esc(timeLabel(e.starts_at))}</div><div class="event-main"><b>${esc(e.title)}</b><small><span class="type-pill">${esc(e.event_type)}</span> ${e.subject_name?`· ${esc(e.subject_name)} `:''}${esc(e.notes||'')}${e.source_message?` · Imported update confirmed` : ''}</small>${e.source_message?`<div class="confirmed-source">Source: ${esc(e.source_message)}</div>`:''}</div><div class="event-actions"><button data-action="event-edit" data-id="${e.id}">Edit</button><button data-action="event-delete" data-id="${e.id}">Delete</button></div></div>`).join('')}</div>`;
}

function renderAssignments(){
  const list=events().filter(e=>e.event_type==='assignment').sort((a,b)=>a.starts_at.localeCompare(b.starts_at));
  document.querySelector('#assignments-list').innerHTML=list.length?list.map(e=>`<div class="stack-item"><input class="assignment-check" type="checkbox" data-action="event-delete-check" data-id="${e.id}" aria-label="Remove completed task"><span class="stack-icon">☷</span><div class="stack-copy"><b>${esc(e.title)}</b><small>Due ${esc(formatDate(e.starts_at,{weekday:'short',month:'short',day:'numeric'}))} ${esc(timeLabel(e.starts_at))}${e.notes?` · ${esc(e.notes)}`:''}</small></div><button class="tiny-action" data-action="event-edit" data-id="${e.id}">Edit</button></div>`).join('') : empty('☷','No assignments added','Add assignment deadlines in your timetable or confirm one from a group update.');
}

function renderCoding(){
  const list=state.data.coding_profiles;
  document.querySelector('#coding-list').innerHTML=list.length?list.map(p=>`<div class="profile-link"><span class="stack-icon">⌘</span><div><b>${esc(p.platform)}</b><a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${esc(p.url)}</a><small>${p.rating==null?'No manual rating entered':`Manually entered rating: ${esc(p.rating)}`}</small></div><button class="tiny-action danger" data-action="coding-delete" data-id="${p.id}">Remove</button></div>`).join('') : empty('⌘','No coding profiles yet','Add a platform and profile URL. Ratings are entered manually.');
}

function renderPerformance(){
  const subjectsWithMarks=subjects().filter(s=>s.marks.length);
  const cards=subjectsWithMarks.map(s=>{const score=s.marks.reduce((a,m)=>a+m.score,0);const max=s.marks.reduce((a,m)=>a+m.max_score,0);return `<article class="performance-subject"><b>${esc(s.name)}</b><div class="performance-number">${max?`${(100*score/max).toFixed(1)}%`:''}</div><small>Based on ${s.marks.length} recorded assessment${s.marks.length===1?'':'s'} · ${score}/${max} points</small></article>`});
  if(state.data.profile.cgpa!=null)cards.unshift(`<article class="performance-subject"><b>Overall CGPA</b><div class="performance-number">${esc(state.data.profile.cgpa)}</div><small>Entered in your student profile</small></article>`);
  document.querySelector('#performance-cards').innerHTML=cards.length?cards.join(''):`<article class="card">${empty('↗','Your performance, when you’re ready','Record real assessment results under My Subjects. No marks are assumed.')}</article>`;
  const rows=subjects().flatMap(s=>s.marks.map(m=>({...m,subject:s.name})));
  document.querySelector('#marks-table').innerHTML=rows.length?`<table class="marks-table"><thead><tr><th>Subject</th><th>Assessment</th><th>Score</th><th>Date</th><th></th></tr></thead><tbody>${rows.map(m=>`<tr><td>${esc(m.subject)}</td><td>${esc(m.label)}</td><td>${esc(m.score)} / ${esc(m.max_score)}</td><td>${esc(m.held_on||'—')}</td><td><button class="tiny-action danger" data-action="mark-delete" data-id="${m.id}">Remove</button></td></tr>`).join('')}</tbody></table>`:empty('▤','No assessment results yet','Your marks will appear here after you record them.');
}

function renderAnnouncements(){
  const list=state.data.announcements;
  document.querySelector('#announcements-list').innerHTML=list.length?list.map(a=>`<article class="announcement-card"><div class="announcement-card-head"><div><h3>${esc(a.category==='exam'?'Possible exam':a.category==='assignment'?'Possible assignment / deadline':'Class announcement')}</h3><div class="source-meta">${esc(a.sender||'Sender not identified')}${a.source_at?` · ${esc(formatDate(a.source_at,{weekday:'short',month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}))}`:''} · extracted suggestion</div></div><span class="unconfirmed-badge">Review</span></div><blockquote class="announcement-original">${esc(a.message)}</blockquote><form class="confirm-form" data-form="announcement-confirm" data-id="${a.id}"><label>Event title<input name="title" value="${esc(a.message.split('\n')[0].slice(0,120))}" maxlength="180" required></label><label>Suggested date<input name="starts_at" type="date" value="${esc(dateInput(a.candidate_date))}" required></label><label>Type<select name="event_type"><option value="${esc(a.category)}">${esc(a.category)}</option><option value="exam">Exam</option><option value="assignment">Assignment</option><option value="announcement">Announcement</option><option value="other">Other</option></select></label><div class="confirm-actions"><button class="button button-primary">Confirm &amp; add</button><button class="button button-quiet" type="button" data-action="announcement-ignore" data-id="${a.id}">Ignore</button></div></form></article>`).join(''):empty('◉','No updates to review','Upload an exported group-chat .txt file. Detected items stay unconfirmed until you add them.');
}

function renderProfile(){
  const p=state.data.profile;const form=document.querySelector('#profile-form');
  for(const name of ['name','college','branch','year','roll_number','cgpa'])form.elements[name].value=p[name]??'';
  form.elements.skills.value=(p.skills||[]).join(', ');form.elements.achievements.value=(p.achievements||[]).join('\n');
  document.querySelector('#profile-shortcut').textContent=p.name?.trim()?.[0]?.toUpperCase()||'S';
  document.querySelector('#resume-status').textContent=p.resume_filename?`Saved resume: ${p.resume_filename}. Extracted text is used as assistant context when Hindsight recalls it.`:'';
}

function renderAll(){
  if(!state.data)return;
  renderOverview();renderSubjects();renderStudyRoom();renderAssistantContext();renderCalendar();renderAssignments();renderCoding();renderPerformance();renderAnnouncements();renderProfile();
}

async function submitForm(form,path,method='POST',callback){
  const operationKey=`form:${path}:${form.dataset.subject||''}`;
  if(pendingOperations.has(operationKey))return null;
  pendingOperations.add(operationKey);
  const data=Object.fromEntries(new FormData(form).entries());
  const optimistic=method==='POST'?optimisticCreate(path,data):null;
  const activeForm=document.contains(form)?form:findForm(path,form.dataset.subject);
  const button=activeForm?.querySelector('[type="submit"],button:not([type])');
  const label=button?.textContent;
  if(activeForm)activeForm.dataset.busy='true';
  if(button){button.disabled=true;button.dataset.originalLabel=label;button.textContent='Saving…';}
  try{
    const result=await api(path,jsonOptions(method,data));
    optimistic?.commit(result);memoryNotice(result.memory);activeForm?.reset();
    if(!optimistic)await refresh({silent:true});
    if(callback)callback(result);return result;
  }catch(error){optimistic?.rollback();showToast(error.message,'error');return null;}
  finally{pendingOperations.delete(operationKey);if(activeForm)delete activeForm.dataset.busy;if(button){button.disabled=false;button.textContent=button.dataset.originalLabel||label;delete button.dataset.originalLabel;}}
}

function findForm(path,subjectId){
  if(path==='/subjects')return document.querySelector('#subject-form');
  if(path==='/goals')return document.querySelector('#goal-form');
  if(path==='/study/sessions')return document.querySelector('#session-form');
  if(path==='/events')return document.querySelector('#event-form');
  if(path==='/coding-profiles')return document.querySelector('#coding-form');
  if(path.endsWith('/topics'))return document.querySelector(`#subjects-list form[data-form="topic"][data-subject="${subjectId}"]`);
  if(path.endsWith('/marks'))return document.querySelector(`#subjects-list form[data-form="mark"][data-subject="${subjectId}"]`);
  return null;
}

document.querySelectorAll('.nav-link[data-view]').forEach(button=>button.addEventListener('click',()=>navigate(button.dataset.view)));
document.querySelectorAll('[data-go]').forEach(button=>button.addEventListener('click',()=>navigate(button.dataset.go)));
document.querySelector('#profile-shortcut').addEventListener('click',()=>navigate('profile'));
document.querySelector('#today-date').textContent=new Intl.DateTimeFormat(undefined,{weekday:'short',month:'short',day:'numeric',year:'numeric'}).format(new Date());

document.querySelector('#subject-form').addEventListener('submit',e=>{e.preventDefault();submitForm(e.currentTarget,'/subjects');});
document.querySelector('#subjects-list').addEventListener('submit',async e=>{
  const form=e.target.closest('form[data-form]');if(!form)return;e.preventDefault();
  if(form.dataset.form==='topic')await submitForm(form,`/subjects/${form.dataset.subject}/topics`);
  if(form.dataset.form==='mark')await submitForm(form,`/subjects/${form.dataset.subject}/marks`);
});
async function handleTopicAndGoalAction(target){
  const action=target.dataset.action,id=target.dataset.id;
  const operationKey=`${action}:${id}`;
  if(pendingOperations.has(operationKey)){if(action==='topic-toggle')renderAffected(['subjects','study','overview']);if(action==='goal-complete')renderAffected(['study','overview']);return;}
  if(action==='topic-toggle'){
    const row=state.data.subjects.flatMap(s=>s.topics).find(t=>String(t.id)===id);if(!row)return;
    const before=row.status;row.status=target.checked?'completed':'pending';
    for(const subject of state.data.subjects){subject.completed_topics=subject.topics.filter(t=>t.status==='completed').length;subject.progress=subject.total_topics?Math.round(subject.completed_topics*100/subject.total_topics):0;}
    pendingOperations.add(operationKey);renderAffected(['subjects','study','overview','assistant']);
    try{const result=await api(`/topics/${id}`,jsonOptions('PATCH',{status:row.status}));memoryNotice(result.memory);}
    catch(error){row.status=before;for(const subject of state.data.subjects){subject.completed_topics=subject.topics.filter(t=>t.status==='completed').length;subject.progress=subject.total_topics?Math.round(subject.completed_topics*100/subject.total_topics):0;}renderAffected(['subjects','study','overview','assistant']);showToast(error.message,'error');}
    finally{pendingOperations.delete(operationKey);}
  }
  if(action==='goal-complete'){
    const goal=state.data.goals.find(g=>String(g.id)===id);if(!goal)return;const before=goal.completed;goal.completed=target.checked?1:0;
    pendingOperations.add(operationKey);renderAffected(['study','overview','assistant']);
    try{const result=await api(`/goals/${id}`,jsonOptions('PATCH',{completed:target.checked}));memoryNotice(result.memory);}
    catch(error){goal.completed=before;renderAffected(['study','overview','assistant']);showToast(error.message,'error');}
    finally{pendingOperations.delete(operationKey);}
  }
  if(action==='topic-delete'&&confirm('Remove this topic?')){
    const subject=state.data.subjects.find(s=>s.topics.some(t=>String(t.id)===id));const topic=subject?.topics.find(t=>String(t.id)===id);if(!subject||!topic)return;
    const index=subject.topics.indexOf(topic);subject.topics.splice(index,1);subject.total_topics=subject.topics.length;subject.completed_topics=subject.topics.filter(t=>t.status==='completed').length;subject.progress=subject.total_topics?Math.round(subject.completed_topics*100/subject.total_topics):0;pendingOperations.add(operationKey);renderAffected(['subjects','study','overview','assistant']);
    try{const result=await api(`/topics/${id}`,{method:'DELETE'});memoryNotice(result.memory);}
    catch(error){subject.topics.splice(index,0,topic);subject.total_topics=subject.topics.length;subject.completed_topics=subject.topics.filter(t=>t.status==='completed').length;subject.progress=subject.total_topics?Math.round(subject.completed_topics*100/subject.total_topics):0;renderAffected(['subjects','study','overview','assistant']);showToast(error.message,'error');}
    finally{pendingOperations.delete(operationKey);}
  }
  if(action==='goal-delete'&&confirm('Delete this study goal?')){
    const index=state.data.goals.findIndex(g=>String(g.id)===id);if(index<0)return;const [goal]=state.data.goals.splice(index,1);pendingOperations.add(operationKey);renderAffected(['study','overview','assistant']);
    try{const result=await api(`/goals/${id}`,{method:'DELETE'});memoryNotice(result.memory);}
    catch(error){state.data.goals.splice(index,0,goal);renderAffected(['study','overview','assistant']);showToast(error.message,'error');}
    finally{pendingOperations.delete(operationKey);}
  }
}
document.querySelector('#subjects-list').addEventListener('change',e=>handleTopicAndGoalAction(e.target));
document.querySelector('#study-topics').addEventListener('change',e=>handleTopicAndGoalAction(e.target));
document.querySelector('#goals-list').addEventListener('change',e=>handleTopicAndGoalAction(e.target));
document.querySelector('#today-plan').addEventListener('change',e=>handleTopicAndGoalAction(e.target));
document.querySelector('#subjects-list').addEventListener('click',async e=>{
  const button=e.target.closest('[data-action]');if(!button)return;const id=button.dataset.id;
  if(button.dataset.action==='subject-delete'&&confirm('Delete this subject and its local topics and marks?')){
    const key=`subject-delete:${id}`;if(pendingOperations.has(key))return;const index=state.data.subjects.findIndex(s=>String(s.id)===id);if(index<0)return;const [subject]=state.data.subjects.splice(index,1);pendingOperations.add(key);renderAffected(['subjects','study','assistant','overview','performance']);
    try{const result=await api(`/subjects/${id}`,{method:'DELETE'});memoryNotice(result.memory);}
    catch(error){state.data.subjects.splice(index,0,subject);renderAffected(['subjects','study','assistant','overview','performance']);showToast(error.message,'error');}
    finally{pendingOperations.delete(key);}
  }
  if(button.dataset.action==='subject-edit'){
    const current=subjects().find(s=>String(s.id)===id);const name=prompt('Edit subject name',current?.name||'');if(name?.trim()){
      const key=`subject-edit:${id}`;if(pendingOperations.has(key))return;const before=current.name;current.name=name.trim();pendingOperations.add(key);renderAffected(['subjects','study','assistant','overview','performance']);
      try{const result=await api(`/subjects/${id}`,jsonOptions('PUT',{name}));memoryNotice(result.memory);}
      catch(error){current.name=before;renderAffected(['subjects','study','assistant','overview','performance']);showToast(error.message,'error');}
      finally{pendingOperations.delete(key);}
    }
  }
  if(button.dataset.action==='topic-delete')await handleTopicAndGoalAction(button);
});
document.querySelector('#goals-list').addEventListener('click',e=>{const b=e.target.closest('[data-action="goal-delete"]');if(b)handleTopicAndGoalAction(b);});

document.querySelector('#goal-form').addEventListener('submit',e=>{e.preventDefault();submitForm(e.currentTarget,'/goals');});
document.querySelector('#session-form').addEventListener('submit',e=>{e.preventDefault();submitForm(e.currentTarget,'/study/sessions');});

document.querySelector('#event-form').addEventListener('submit',e=>{e.preventDefault();submitForm(e.currentTarget,'/events');});
document.querySelector('#calendar-range').addEventListener('change',e=>{state.calendarRange=e.target.value;renderCalendar();});
document.querySelector('#calendar-prev').addEventListener('click',()=>{const d=state.calendarAnchor;d.setDate(d.getDate()+(state.calendarRange==='month'?-30:state.calendarRange==='day'?-1:-7));renderCalendar();});
document.querySelector('#calendar-next').addEventListener('click',()=>{const d=state.calendarAnchor;d.setDate(d.getDate()+(state.calendarRange==='month'?30:state.calendarRange==='day'?1:7));renderCalendar();});

document.querySelector('#coding-form').addEventListener('submit',e=>{e.preventDefault();submitForm(e.currentTarget,'/coding-profiles');});
document.querySelector('#coding-list').addEventListener('click',async e=>{const b=e.target.closest('[data-action="coding-delete"]');if(!b)return;const id=b.dataset.id,key=`coding-delete:${id}`;if(pendingOperations.has(key))return;const index=state.data.coding_profiles.findIndex(p=>String(p.id)===id);if(index<0)return;const [item]=state.data.coding_profiles.splice(index,1);pendingOperations.add(key);renderAffected(['coding','overview']);try{const result=await api(`/coding-profiles/${id}`,{method:'DELETE'});memoryNotice(result.memory);}catch(error){state.data.coding_profiles.splice(index,0,item);renderAffected(['coding','overview']);showToast(error.message,'error');}finally{pendingOperations.delete(key);}});

document.querySelector('#profile-form').addEventListener('submit',async e=>{
  e.preventDefault();const form=e.currentTarget;const data=Object.fromEntries(new FormData(form).entries());
  if(pendingOperations.has('profile-save'))return;
  data.skills=data.skills.split(',').map(s=>s.trim()).filter(Boolean);data.achievements=data.achievements.split('\n').map(s=>s.trim()).filter(Boolean);
  const old=state.data.profile;const before={...old};state.data.profile={...old,...data,cgpa:data.cgpa===''?null:Number(data.cgpa)};renderProfile();renderOverview();renderAssistantContext();
  const button=form.querySelector('[type="submit"]');const label=button?.textContent;pendingOperations.add('profile-save');if(button){button.disabled=true;button.textContent='Saving…';}
  try{const result=await api('/profile',jsonOptions('PUT',data));memoryNotice(result.memory);if(result.memory?.stored)showToast('Profile saved and learning context stored in Hindsight.');}
  catch(error){state.data.profile=before;renderProfile();renderOverview();renderAssistantContext();showToast(error.message,'error');}
  finally{pendingOperations.delete('profile-save');if(button){button.disabled=false;button.textContent=label;}}
});
document.querySelector('#resume-form').addEventListener('submit',async e=>{
  e.preventDefault();const form=e.currentTarget;const file=form.elements.resume.files[0];if(!file)return;
  const key='resume-upload';if(pendingOperations.has(key))return;pendingOperations.add(key);setBusy(form,true,'Uploading…');
  const data=new FormData();data.append('resume',file);
  try{const result=await api('/profile/resume',{method:'POST',body:data});state.data.profile.resume_filename=result.filename;document.querySelector('#resume-status').textContent=`Extracted ${result.extracted_characters.toLocaleString()} characters from ${result.filename}.`;memoryNotice(result.memory);form.reset();}
  catch(error){showToast(error.message,'error');}
  finally{pendingOperations.delete(key);setBusy(form,false);}
});

document.querySelector('#whatsapp-form').addEventListener('submit',async e=>{
  e.preventDefault();const form=e.currentTarget;const file=form.elements.chat.files[0];if(!file)return;
  const key='whatsapp-import';if(pendingOperations.has(key))return;pendingOperations.add(key);setBusy(form,true,'Reading export…');
  const data=new FormData();data.append('chat',file);
  try{const result=await api('/whatsapp/import',{method:'POST',body:data});memoryNotice(result.memory);state.data.announcements.unshift(...(result.announcements||[]));renderAnnouncements();showToast(`Found ${result.candidates} possible announcement${result.candidates===1?'':'s'}. Review each before adding.`);form.reset();}
  catch(error){showToast(error.message,'error');}
  finally{pendingOperations.delete(key);setBusy(form,false);}
});
document.querySelector('#announcements-list').addEventListener('submit',async e=>{
  const form=e.target.closest('form[data-form="announcement-confirm"]');if(!form)return;e.preventDefault();
  const data=Object.fromEntries(new FormData(form).entries());if(data.starts_at)data.starts_at=`${data.starts_at}T09:00`;
  const id=form.dataset.id,key=`announcement:${id}`;if(pendingOperations.has(key))return;const item=state.data.announcements.find(a=>String(a.id)===id);if(!item)return;
  const index=state.data.announcements.indexOf(item);state.data.announcements.splice(index,1);const event={id:-Date.now(),title:data.title,event_type:data.event_type,starts_at:data.starts_at,notes:'Confirmed from imported group update.',source_message:item.message,confirmed:1,subject_name:null};state.data.events.push(event);pendingOperations.add(key);renderAnnouncements();renderAffected(['calendar','assignments','overview','subjects']);setBusy(form,true,'Adding…');
  try{const result=await api(`/announcements/${id}/confirm`,jsonOptions('POST',data));event.id=result.event_id;memoryNotice(result.memory);showToast('Confirmed and added to your timetable.');}
  catch(error){state.data.events=state.data.events.filter(x=>x!==event);state.data.announcements.splice(index,0,item);renderAnnouncements();renderAffected(['calendar','assignments','overview','subjects']);showToast(error.message,'error');}
  finally{pendingOperations.delete(key);setBusy(form,false);}
});
document.querySelector('#announcements-list').addEventListener('click',async e=>{
  const button=e.target.closest('[data-action="announcement-ignore"]');if(!button)return;
  const id=button.dataset.id,key=`announcement:${id}`;if(pendingOperations.has(key))return;const index=state.data.announcements.findIndex(a=>String(a.id)===id);if(index<0)return;const [item]=state.data.announcements.splice(index,1);pendingOperations.add(key);renderAnnouncements();
  try{const result=await api(`/announcements/${id}/ignore`,{method:'POST'});memoryNotice(result.memory);}
  catch(error){state.data.announcements.splice(index,0,item);renderAnnouncements();showToast(error.message,'error');}
  finally{pendingOperations.delete(key);}
});

document.querySelector('#calendar-content').addEventListener('click',e=>eventAction(e));
document.querySelector('#assignments-list').addEventListener('click',e=>eventAction(e));
document.querySelector('#marks-table').addEventListener('click',async e=>{const button=e.target.closest('[data-action="mark-delete"]');if(!button)return;const id=button.dataset.id,key=`mark-delete:${id}`;if(pendingOperations.has(key))return;const subject=state.data.subjects.find(s=>s.marks.some(m=>String(m.id)===id));const index=subject?.marks.findIndex(m=>String(m.id)===id)??-1;if(!subject||index<0)return;const [mark]=subject.marks.splice(index,1);pendingOperations.add(key);renderAffected(['subjects','performance','overview']);try{const result=await api(`/marks/${id}`,{method:'DELETE'});memoryNotice(result.memory);}catch(error){subject.marks.splice(index,0,mark);renderAffected(['subjects','performance','overview']);showToast(error.message,'error');}finally{pendingOperations.delete(key);}});
async function eventAction(e){
  const button=e.target.closest('[data-action]');if(!button)return;const id=button.dataset.id;const action=button.dataset.action;const event=events().find(x=>String(x.id)===id);if(!event)return;
  if(action==='event-delete'||action==='event-delete-check'){
    if(action==='event-delete'&&!confirm('Delete this timetable event?'))return;
    const key=`event-delete:${id}`;if(pendingOperations.has(key))return;const index=state.data.events.indexOf(event);state.data.events.splice(index,1);pendingOperations.add(key);renderAffected(['calendar','assignments','overview','subjects']);
    try{const result=await api(`/events/${id}`,{method:'DELETE'});memoryNotice(result.memory);}
    catch(error){state.data.events.splice(index,0,event);renderAffected(['calendar','assignments','overview','subjects']);showToast(error.message,'error');}
    finally{pendingOperations.delete(key);}
  }
  if(action==='event-edit'){
    const title=prompt('Edit event title',event.title);if(!title?.trim())return;
    const starts=prompt('Edit date and time (YYYY-MM-DDTHH:MM)',event.starts_at.slice(0,16));if(!starts)return;
    const key=`event-edit:${id}`;if(pendingOperations.has(key))return;const old={title:event.title,starts_at:event.starts_at};event.title=title.trim();event.starts_at=starts;pendingOperations.add(key);renderAffected(['calendar','assignments','overview','subjects']);
    try{const result=await api(`/events/${id}`,jsonOptions('PUT',{title,event_type:event.event_type,subject_id:event.subject_id,starts_at:starts,notes:event.notes||''}));memoryNotice(result.memory);}
    catch(error){Object.assign(event,old);renderAffected(['calendar','assignments','overview','subjects']);showToast(error.message,'error');}
    finally{pendingOperations.delete(key);}
  }
}

document.querySelector('#chat-form').addEventListener('submit',async e=>{
  e.preventDefault();const input=document.querySelector('#message-input');const question=input.value.trim();if(!question)return;
  const subjectSelect=document.querySelector('#chat-subject');const subjectId=subjectSelect.value;const subjectName=subjectSelect.selectedOptions[0]?.textContent||'';
  input.value='';const log=document.querySelector('#chat-log');
  log.insertAdjacentHTML('beforeend',`<div class="chat-entry user"><div class="chat-entry-body"><div class="chat-entry-text">${esc(question)}</div></div></div><div class="chat-entry assistant pending"><div class="assistant-avatar">S</div><div class="chat-entry-body"><div class="chat-entry-head">StudyMate</div><div class="chat-entry-text">Checking your saved learning context and preparing an answer…</div></div></div>`);
  log.scrollTop=log.scrollHeight;const pending=log.querySelector('.chat-entry.pending:last-child');const send=e.currentTarget.querySelector('.send-button');send.disabled=true;
  try{
    const result=await api('/chat',jsonOptions('POST',{message:question,subject_id:subjectId||null,answer_length:document.querySelector('#answer-length').value}));
    pending.classList.remove('pending');pending.querySelector('.chat-entry-text').textContent=result.answer;
    const status=document.createElement('div');status.className='composer-hint';status.textContent=result.memory?.recalled?'Personalized with recalled Hindsight memories.':'No relevant saved memory was returned; answer uses the requested format.';pending.querySelector('.chat-entry-body').append(status);
    const controls=document.createElement('div');controls.className='feedback-row';
    for(const [value,label] of [['understood','✓ Understood'],['simpler','↻ Need a simpler explanation']]){const button=document.createElement('button');button.type='button';button.textContent=label;button.addEventListener('click',()=>sendFeedback(question,value,result.conversation_id,controls));controls.append(button);}
    pending.querySelector('.chat-entry-body').append(controls);
    if(state.data){state.data.conversations.unshift({id:result.conversation_id,subject:subjectName==='General question'?'':subjectName,question,answer:result.answer,created_at:new Date().toISOString()});state.data.conversations=state.data.conversations.slice(0,5);renderOverview();}
    showToast(result.memory?.stored?'Answer saved with Hindsight memory.':'Answer returned.');
  }catch(error){pending.classList.remove('pending');pending.querySelector('.chat-entry-text').textContent=error.message;pending.querySelector('.chat-entry-text').style.color='#af4f4f';}
  finally{send.disabled=false;input.focus();log.scrollTop=log.scrollHeight;}
});

async function sendFeedback(message,feedback,conversationId,row){
  const buttons=row.querySelectorAll('button');buttons.forEach(b=>b.disabled=true);
  try{await api('/feedback',jsonOptions('POST',{message,feedback,conversation_id:conversationId}));row.textContent=feedback==='understood'?'Thanks — this feedback was saved to Hindsight.':'Got it — StudyMate saved your request for simpler explanations.';row.classList.add('composer-hint');}
  catch(error){buttons.forEach(b=>b.disabled=false);showToast(error.message,'error');}
}

document.querySelector('#chat-log').addEventListener('click',e=>{});

document.querySelectorAll('input[type=checkbox][data-action="goal-complete"]').forEach(el=>el.addEventListener('change',handleTopicAndGoalAction));
const cursorFine=window.matchMedia('(pointer:fine)').matches&&!window.matchMedia('(prefers-reduced-motion: reduce)').matches;
if(cursorFine){let scheduled=false;document.addEventListener('pointermove',e=>{if(scheduled)return;scheduled=true;requestAnimationFrame(()=>{document.documentElement.style.setProperty('--cursor-x',`${e.clientX}px`);document.documentElement.style.setProperty('--cursor-y',`${e.clientY}px`);document.body.classList.add('cursor-active');scheduled=false;});},{passive:true});document.addEventListener('pointerleave',()=>document.body.classList.remove('cursor-active'));}

async function init(){
  playIntroOnce();
  const [, stateResult]=await Promise.allSettled([loadHealth(),refresh({silent:true})]);
  if(stateResult.status==='rejected')showToast(stateResult.reason.message,'error');
}

function playIntroOnce(){
  const screen=document.querySelector('#intro-screen');if(!screen)return;
  const reduced=window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let seen=false;try{seen=sessionStorage.getItem('studymate-intro-seen')==='1';sessionStorage.setItem('studymate-intro-seen','1');}catch{}
  if(seen||reduced){screen.classList.add('is-hidden');return;}
  window.setTimeout(()=>{screen.classList.add('is-leaving');window.setTimeout(()=>screen.classList.add('is-hidden'),420);},1500);
}
init();
