"""Shared, self-contained components for the two loopback pages."""

from html import escape

ICONS: dict[str, str] = {
    'shield': 'M12 2 3.5 5.5V11Q4 18 12 22Q20 18 20.5 11V5.5Z M8 11.5l3 3 5-6',
    'pencil': 'M16 4l4 4M3 21l5-1L21 7a2 2 0 0 0 0-3l-1-1a2 2 0 0 0-3 0L4 16Z',
    'trash': 'M3 6h18M9 6V3h6v3M5 6l1 14q0 1 1 1h10q1 0 1-1l1-14M10 10v7m4-7v7',
    'star': 'M12 2l3 6.5 7 1-5 5 1.2 7L12 18l-6.2 3.5 1.2-7-5-5 7-1Z',
    'plus': 'M5 12h14M12 5v14',
    'check': 'M4 12l5 5L20 6',
    'refresh': 'M21 4v6h-6M3 20v-6h6M21 10A9 9 0 0 0 4 8m-1 6a9 9 0 0 0 17 2',
    'copy': 'M9 9h12v12H9zM15 5V3H3v12h2',
    'eye': 'M2 12Q12 -4 22 12Q12 28 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
    'eye-off': 'M3 3l18 18M9 5Q17 3 22 12l-2 3M5 7l-3 5Q9 23 17 18M9 9a4 4 0 0 0 6 6',
    'info': 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 16v-5m0-4v.2',
    'warning': 'M10 4q2-3 4 0l8 14q1 3-2 3H4q-3 0-2-3ZM12 10v4m0 3v.2',
    'lock': 'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3',
    'gear': 'M10 2h4l.6 2.6 2 .9 2.4-1.3 2 3.6-2 2v4.4l2 2-2 3.6-2.4-1.3-2 .9L14 22h-4l-.6-2.6-2-.9L5 19.8l-2-3.6 2-2V9.8l-2-2 2-3.6 2.4 1.3 2-.9ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0',
    'activity': 'M2 12h5l3-9 4 18 3-9h5',
    'server': 'M3 3h18v7H3zM3 14h18v7H3zM7 6.5h.3M7 17.5h.3',
    'users': 'M13 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M2 21v-2q0-4 5-4h4q5 0 5 4v2M17 4a4 4 0 0 1 0 8m1 3q4 1 4 5v1',
    'download': 'M12 3v12m-5-5 5 5 5-5M4 15v6h16v-6',
    'link': 'M10 13a5 5 0 0 1 0-7l2-2a5 5 0 1 1 7 7l-2 2M14 11a5 5 0 0 1 0 7l-2 2a5 5 0 1 1-7-7l2-2',
    'key': 'M11 13a6 6 0 1 1 3 2l-3 3H8v3H3v-4zM17 7h.2',
    'sliders': 'M3 7h4m4 0h10M3 17h10m4 0h4M7 5h4v4H7zM13 15h4v4h-4z',
}


def icon(name: str, size: int = 18) -> str:
    return (f'<svg class="icon" aria-hidden="true" focusable="false" width="{size}" height="{size}" '
            'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" '
            f'stroke-linecap="round" stroke-linejoin="round"><path d="{ICONS[name]}"/></svg>')


LOGO = f'<span class="logo">{icon("shield", 22)}</span>'


def notice(message: str, kind: str) -> str:
    symbol = {'alert': 'warning', 'status': 'check'}.get(kind, kind)
    role = f' role="{kind}"' if kind in ('alert', 'status') else ''
    return f'<p class="notice {kind}"{role}>{icon(symbol)}{escape(message)}</p>'


def secret_field(name: str, *, editing: bool = False, has_secret: bool = False, alias: str = '') -> str:
    title, noun = ('Пароль', 'пароль') if name == 'password' else ('API-токен', 'токен')
    attrs = hint = ''
    button_attrs = 'disabled'
    if editing and has_secret:
        button_attrs = f'data-saved="1" data-alias="{escape(alias)}"'
        attrs = f' placeholder="••••••••" aria-describedby="{name}-hint"'
        hint = (f'<small class="hint" id="{name}-hint">Сохранённый {noun} скрыт. '
                'Оставьте поле пустым, чтобы сохранить прежний, или введите новый.</small>')
    return f'''<div class="field field-secret"><label for="{name}">{title}</label>
<div class="secret-control"><input type="password" name="{name}" id="{name}" autocomplete="new-password"{attrs}>
<button type="button" class="icon-btn reveal" hidden {button_attrs} aria-label="Показать {noun}" title="Показать {noun}"
 aria-pressed="false" data-noun="{noun}">{icon('eye')}{icon('eye-off')}</button></div>{hint}</div>'''


REVEAL_SCRIPT = '''
for (const button of document.querySelectorAll('.reveal')) {
  const input = button.closest('.field').querySelector('input');
  const saved = button.dataset.saved === '1';
  const hint = document.getElementById(input.name + '-hint');
  let pending = false;
  let revision = 0;
  const sync = () => {
    button.disabled = pending || (!input.value && !saved);
    if (hint) hint.hidden = !!input.value;
  };
  const display = show => {
    input.type = show ? 'text' : 'password';
    button.setAttribute('aria-pressed', String(show));
    button.title = (show ? 'Скрыть ' : 'Показать ') + button.dataset.noun;
    button.setAttribute('aria-label', button.title);
  };
  input.addEventListener('input', () => {
    revision++;
    delete input.dataset.revealed;
    if (!input.value) display(false);
    sync();
  });
  if (saved) {
    const reset = () => {
      revision++;
      if (input.dataset.revealed !== '1') return;
      input.value = '';
      delete input.dataset.revealed;
      display(false);
      sync();
    };
    for (const target of input.form.querySelectorAll('input[name=url], input[name=username], select[name=stand]')) {
      target.addEventListener('input', reset);
      target.addEventListener('change', reset);
    }
  }
  sync();
  button.hidden = false;
  button.addEventListener('click', async () => {
    if (input.value) return display(input.type === 'password');
    if (!saved || pending) return;
    pending = true;
    sync();
    const requested = revision;
    try {
      const response = await fetch(location.href, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/x-www-form-urlencoded'},
        body: new URLSearchParams({csrf: input.form.elements.csrf.value, action: 'reveal_secret',
                                   alias: button.dataset.alias, field: input.name})
      });
      const result = response.ok && await response.json();
      if (requested !== revision || input.value) return;
      if (!result.ok) throw new Error();
      input.value = result.secret;
      input.dataset.revealed = '1';
      display(true);
    } catch {
      console.warn('Не удалось показать секрет. Обновите страницу и повторите попытку.');
    } finally {
      pending = false;
      sync();
    }
  });
}
'''

STYLE = '''
:root{color-scheme: dark;--bg:#0f1419;--surface:#161c23;--surface-2:#1c242e;--border:#2c3742;
 --text:#eef3f7;--muted:#9fb0bf;--mint:#70e1c0;--danger:#ff8f86;--warn:#f0c36a;
 --tint:rgba(112,225,192,.09);--line:rgba(112,225,192,.35);--red:rgba(255,143,134,.12);
 background:var(--bg);color:var(--text);font:15px/1.5 system-ui,sans-serif;font-variant-numeric:tabular-nums;
 accent-color:var(--mint);caret-color:var(--mint);scrollbar-color:var(--border) var(--bg)}
*{box-sizing:border-box}::selection{background:var(--mint);color:var(--bg)}
body,h1,h2,p,dl,dd{margin:0}main{width:min(32rem,100% - 32px);margin:32px auto;overflow-wrap:anywhere}
main,.stack,.panel{display:grid;grid-template-columns:minmax(0,1fr);gap:16px}
.panel{padding:20px;border-radius:14px;background:var(--surface);border:1px solid var(--border);box-shadow:0 1px 2px rgba(0,0,0,.4)}
h1{font-size:23px;line-height:1.25;font-weight:650;letter-spacing:-.025em}h2{font-size:16px;font-weight:600}
h2,.row,.check,.notice,.pill,.brand,.segments{display:flex;align-items:center;gap:8px}.row{flex-wrap:wrap}
.brand{gap:12px}.logo{background:var(--mint);color:var(--bg);border-radius:8px;display:grid;place-items:center;flex:none;width:32px;height:32px}
.icon{flex:none}h2 .icon,small,label,.notice{color:var(--muted)}small{font-size:12.5px}
code{font: .96em ui-monospace,monospace}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}
label,.field{display:block;min-width:0;font-size:13px;font-weight:500}.check{color:var(--text);cursor:pointer}
input,textarea,select,button{font:inherit;color:inherit}input[type=checkbox]{width:17px;height:17px;margin:0;flex:none}
input:not([type=checkbox],[type=radio]),select,textarea{display:block;width:100%;height:40px;margin-top:4px;padding:0 12px;
 font:15px system-ui;color:var(--text);background:var(--surface-2);border:1px solid var(--border);border-radius:10px}
textarea{height:auto;resize:vertical;padding:8px 12px}input::placeholder,input[readonly][name]{color:var(--muted)}
button,.btn,summary,.segments>*{display:inline-flex;align-items:center;justify-content:center;gap:8px;cursor:pointer;
 text-decoration:none;border:1px solid var(--border);border-radius:10px;min-height:38px;padding:0 16px;
 color:var(--text);background:var(--surface-2);font:600 14px/1.3 system-ui;
 transition:background-color .14s,color .14s,border-color .14s}
:is(button,.btn,summary):hover{background:var(--border)}.primary{background:var(--mint);color:var(--bg);border-color:transparent}
.primary:hover{background:#96f4d8}.icon-btn,.ghost{background:transparent;color:var(--muted);border-color:transparent}
.icon-btn{width:34px;height:34px;min-height:34px;padding:0;border-radius:9px;flex:none}.icon-btn:hover,.ghost:hover{color:var(--mint)}
.danger{color:var(--danger);border-color:rgba(255,143,134,.35)}.danger:hover{color:var(--danger);background:var(--red)}
:focus-visible,.segments label:has(:focus-visible){outline:2px solid var(--mint);outline-offset:2px}
:disabled{opacity:.5;cursor:not-allowed}[hidden]{display:none!important}
.secret-control{position:relative}.field-secret input[name]{padding-right:44px}.reveal{position:absolute;right:3px;bottom:3px}
.hint{display:block;margin-top:6px;font-weight:400}.reveal:disabled{background:transparent;color:var(--muted)}
.reveal[aria-pressed=false] svg:last-child,.reveal[aria-pressed=true] svg:first-child{display:none}
.segments{padding:4px;gap:4px;border-radius:14px;background:var(--surface);border:1px solid var(--border);overflow-x:auto}
.segments>*{color:var(--muted);background:transparent;border-color:transparent;white-space:nowrap;min-height:34px;font-weight:500}
.segments>*:hover{color:var(--text);background:var(--surface-2)}.segments label{flex:1;padding:0 4px;position:relative}
.segments input{position:absolute;opacity:0}.segments [aria-current],.segments label:has(:checked),.mint,.status{
 background:var(--tint);border-color:var(--line);color:var(--mint)}
.pill{display:inline-flex;max-width:100%;font-size:12.5px;font-weight:500;padding:3px 9px;border-radius:99px;border:1px solid var(--border)}
.pill:not(.mint){background:var(--surface-2);color:var(--text)}.pill.mint{border-color:var(--line)}
.dot:before{content:'';flex:none;width:6px;height:6px;background:var(--mint);border-radius:50%}
.notice{align-items:flex-start;padding:12px;border-radius:10px;font-size:13px;background:var(--surface-2)}
.notice.status{background:var(--tint)}.alert{color:var(--danger);background:var(--red)}.warning{color:var(--warn);background:rgba(240,195,106,.08)}
.result{justify-items:center;text-align:center}.result .row{justify-content:center}.result>span{display:flex;padding:12px;border-radius:50%}
.result[role=alert] p{color:var(--danger)}
@media(max-width:44rem){main{margin:16px auto;width:calc(100% - 24px)}.panel{padding:16px}.grid{grid-template-columns:1fr;gap:12px}
 .segments label{font-size:13px}input:not([type=checkbox],[type=radio]),select,textarea{font-size:16px}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
'''
