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
}
function field(parent, title, key, type, value, options) {
  const label = document.createElement('label');
  label.textContent = title;
  const control = document.createElement(type === 'textarea' || type === 'select' ? type : 'input');
  if (control.tagName === 'INPUT') control.type = type;
  if (options) for (const [k, v] of Object.entries(options)) control.add(new Option(v,k));
  if (type === 'checkbox') control.checked = value;
  else { control.value = value || ''; control.required = true; }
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
  } else {
    field(card,'Описание для агента','description','text',data.description);
    field(card,'Адрес сервиса','url','url',data.url);
  }
  field(card,'Включено ','enabled','checkbox',data.enabled);
  const remove = document.createElement('button');
  remove.type = 'button'; remove.className = 'secondary'; remove.textContent = 'Удалить';
  remove.onclick = () => { card.remove(); refreshChoices(); };
  card.append(remove); el(group).append(card);
  if (group === 'skills') refreshChoices();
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
  for (const key of ['connections','skills']) settings[key].forEach(r => row(key,r));
  data.tools.forEach(name => field(el('tools'),name+' ',name,'checkbox',!settings.disabled.includes(name)));
  document.querySelector('fieldset').disabled = false;
}
el('addSkill').onclick = () => row('skills');
el('connections').addEventListener('change',refreshChoices);
el('addConnection').onclick = () => row('connections');
el('settings').onsubmit = async event => {
  event.preventDefault();
  const payload = {...settings,prompt:el('prompt').value,judge:el('judge').value,skills:rows('skills'),
    connections:rows('connections'),disabled:[...el('tools').querySelectorAll('input:not(:checked)')].map(c=>c.dataset.key)};
  try {
    const res = await fetch('/api/admin',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const result = await res.json();
    if (!res.ok) throw Error(typeof result.detail === 'string' ? result.detail : 'Проверьте названия, адреса и обязательные поля.');
    settings = result; el('status').textContent = 'Сохранено. Настройки действуют со следующего запроса.';
  } catch (e) { el('status').textContent = e.message; }
};
load().catch(e => el('status').textContent=e.message);
