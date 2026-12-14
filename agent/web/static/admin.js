const el = id => document.getElementById(id);
let settings;
let builtins = [];
function refreshChoices() {
  const names = [...new Set([...builtins, ...rows('connections').map(c => c.name).filter(Boolean)])];
  for (const list of el('skills').querySelectorAll('.tool-list')) {
    const selected = new Set(list.dataset.initial ? JSON.parse(list.dataset.initial) :
      [...list.querySelectorAll('input:checked')].map(c => c.value));
    delete list.dataset.initial;
    list.replaceChildren();
    for (const name of names) {
      const label = document.createElement('label');
      const check = document.createElement('input');
      check.type = 'checkbox'; check.value = name; check.checked = selected.has(name);
      label.append(check, ' ' + name); list.append(label);
    }
  }
  const enabled = rows('models').filter(m => m.enabled && m.name).map(m => m.name);
  const datalist = el('modelNames');
  datalist.replaceChildren(...enabled.map(n => new Option(n, n)));
}
function field(parent, title, key, type, value, options, placeholder) {
  const label = document.createElement('label');
  label.textContent = title;
  const control = document.createElement(type === 'textarea' || type === 'select' ? type : 'input');
  if (control.tagName === 'INPUT') control.type = type;
  if (options) for (const [k, v] of Object.entries(options)) control.add(new Option(v,k));
  if (type === 'checkbox') control.checked = value;
  else { control.value = value || ''; if (type !== 'password') control.required = true; }
  if (placeholder) control.placeholder = placeholder;
  control.dataset.key = key;
  label.append(control);
  parent.append(label);
}
function row(group, data = {enabled:true, route:'all'}) {
  const card = document.createElement('article');
  field(card,'Название','name','text',data.name);
  if (group === 'skills') {
    field(card,'Применять к','route','select',data.route,{all:'Всем задачам',presentation:'Презентациям',landing:'Лендингам'});
    field(card,'Инструкция','prompt','textarea',data.prompt);
    const mode = document.createElement('label');
    const restrict = document.createElement('input');
    restrict.type = 'checkbox'; restrict.className = 'restrict';
    restrict.checked = Array.isArray(data.tools);
    mode.append(restrict,' Ограничить инструменты этого навыка');
    const list = document.createElement('div');
    list.className = 'tool-list'; list.hidden = !restrict.checked;
    list.dataset.initial = JSON.stringify(data.tools || []);
    restrict.onchange = () => { list.hidden = !restrict.checked; };
    card.append(mode,list);
  } else if (group === 'models') {
    field(card,'Адрес сервиса (OpenAI-совместимый)','base_url','url',data.base_url);
    field(card,'Идентификатор модели','model','text',data.model);
    field(card,'Ключ API','api_key','password','',null,
      data.api_key ? 'задан: ' + data.api_key + ' — введите новый, чтобы заменить'
                   : 'не задан (локальной модели не нужен)');
    const nameInput = card.querySelector('[data-key=name]');
    nameInput.addEventListener('change', () => {  // новая карточка сразу становится кандидатом в модель чата
      const name = nameInput.value.trim();
      if (name && !el('chatModel').value.trim()) el('chatModel').value = name;
    });
  } else {
    field(card,'Описание для агента','description','text',data.description);
    field(card,'Адрес сервиса','url','url',data.url);
  }
  field(card,'Включено ','enabled','checkbox',data.enabled);
  const remove = document.createElement('button');
  remove.type = 'button'; remove.className = 'secondary'; remove.textContent = 'Удалить';
  remove.onclick = () => { card.remove(); refreshChoices(); };
  card.append(remove); el(group).append(card);
  if (group === 'skills' || group === 'models') refreshChoices();
}
function rows(id) {
  return [...el(id).children].map(card => {
    const record = Object.fromEntries([...card.querySelectorAll('[data-key]')].map(c =>
      [c.dataset.key,c.type === 'checkbox' ? c.checked : c.value.trim()]));
    if (id === 'skills') record.tools = card.querySelector('.restrict').checked
      ? [...card.querySelectorAll('.tool-list input:checked')].map(c => c.value) : null;
    return record;
  });
}
async function load() {
  const response = await fetch('/api/admin');
  if (!response.ok) throw Error('Не удалось загрузить настройки.');
  const data = await response.json();
  settings = data.settings;
  for (const key of ['prompt','judge']) el(key).value = settings[key];
  builtins = data.tools;
  for (const key of ['connections','skills','models']) settings[key].forEach(r => row(key,r));
  data.tools.forEach(name => field(el('tools'),name+' ',name,'checkbox',!settings.disabled.includes(name)));
  el('chatModel').value = settings.chat_model || '';
  el('judgeModel').value = settings.judge_model || '';
  refreshChoices();
  document.querySelector('fieldset').disabled = false;
}
el('addSkill').onclick = () => row('skills');
el('addModel').onclick = () => row('models');
el('models').addEventListener('change', refreshChoices);
el('connections').addEventListener('change',refreshChoices);
el('addConnection').onclick = () => row('connections');
el('settings').onsubmit = async event => {
  event.preventDefault();
  const pool = rows('models');
  const payload = {...settings,prompt:el('prompt').value,judge:el('judge').value,skills:rows('skills'),
    models:pool,chat_model:el('chatModel').value,judge_model:el('judgeModel').value,
    connections:rows('connections'),disabled:[...el('tools').querySelectorAll('input:not(:checked)')].map(c=>c.dataset.key)};
  try {
    const res = await fetch('/api/admin',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const result = await res.json();
    if (!res.ok) {
      const detail = typeof result.detail === 'string' ? result.detail :
        Array.isArray(result.detail) ? result.detail.map(e => (e.msg || '').replace(/^Value error,\s*/, '')).join('; ') :
        'Проверьте названия, адреса и обязательные поля.';
      throw Error(detail);
    }
    settings = result;
    for (const [index, control] of [...el('models').querySelectorAll('[data-key=api_key]')].entries()) {
      control.value = '';
      control.placeholder = result.models[index].api_key || 'Без ключа';
    }
    el('status').textContent = pool.length && !pool.some(model => model.enabled)
      ? 'Сохранено. Все модели отключены, генерация приостановлена.'
      : 'Сохранено. Настройки действуют со следующего запроса.';
  } catch (e) { el('status').textContent = e.message; }
};
load().catch(e => el('status').textContent=e.message);
