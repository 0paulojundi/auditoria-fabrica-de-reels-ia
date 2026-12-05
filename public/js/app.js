/* Comportamento geral: animacoes, atualizacao automatica, avisos, push e instalacao do app. */
(function () {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const CFG = window.APP || {};
  const csrf = CFG.csrf;
  const reduz = matchMedia('(prefers-reduced-motion: reduce)').matches;

  // ---------- service worker (PWA) ----------
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});

  // ---------- aparecer ao rolar ----------
  const io = 'IntersectionObserver' in window ? new IntersectionObserver((es) => es.forEach((e) => {
    if (e.isIntersecting) { e.target.classList.add('on'); io.unobserve(e.target); }
  }), { threshold: 0.08 }) : null;
  $$('.reveal').forEach((el, i) => { if (!el.style.getPropertyValue('--d')) el.style.setProperty('--d', Math.min(i, 8) * 0.05 + 's'); io ? io.observe(el) : el.classList.add('on'); });

  // ---------- numeros que contam ----------
  const NF = new Intl.NumberFormat('pt-BR');
  const BRL = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
  function contar(el, de = 0) {
    const alvo = parseFloat(el.dataset.count) || 0;
    const tipo = el.dataset.fmt;
    const casas = parseInt(el.dataset.casas || '0', 10);
    const f = (v) => tipo === 'brl' ? BRL.format(v) : casas ? v.toLocaleString('pt-BR', { minimumFractionDigits: casas, maximumFractionDigits: casas }) : NF.format(Math.round(v));
    if (reduz || !alvo) { el.textContent = f(alvo); return; }
    const t0 = performance.now(), dur = de ? 900 : 1300;
    (function passo(t) {
      const p = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - p, 4);
      el.textContent = f(de + (alvo - de) * e);
      if (p < 1) requestAnimationFrame(passo);
    })(t0);
  }
  const ioN = 'IntersectionObserver' in window ? new IntersectionObserver((es) => es.forEach((e) => {
    if (e.isIntersecting) { contar(e.target); ioN.unobserve(e.target); }
  })) : null;
  $$('[data-count]').forEach((el) => (ioN ? ioN.observe(el) : contar(el)));

  // ---------- toasts ----------
  function toast(titulo, corpo, tipo) {
    const d = document.createElement('div');
    d.className = 'toast' + (tipo === 'erro' || tipo === 'reembolso' ? ' erro' : '');
    d.innerHTML = '<b></b><div class="peq"></div>';
    d.querySelector('b').textContent = titulo;
    d.querySelector('div').textContent = corpo || '';
    $('#toasts').appendChild(d);
    setTimeout(() => { d.style.transition = 'opacity .4s'; d.style.opacity = 0; setTimeout(() => d.remove(), 400); }, 9000);
  }
  window.toast = toast;

  // ---------- atualizacao automatica, sem botao ----------
  // O servidor diz de quanto em quanto tempo pode ler (cota do YouTube). Se algo mudou, troca so o
  // conteudo da tela: numeros contam ate o novo valor e os graficos sao redesenhados.
  const PAGINAS_VIVAS = /^\/($|p\/|vendas)/;
  let ocupado = false, espera = 20, versao = null;
  const assinatura = (doc) => {
    const c = doc.querySelector('#corpo'), s = doc.querySelector('#scripts-pagina');
    if (!c) return '';
    const k = c.cloneNode(true);
    $$('#status-sync', k).forEach((x) => x.remove());
    return k.textContent.replace(/\s+/g, ' ') + '|' + (s ? s.textContent : '');
  };
  function trocarConteudo(html) {
    const novo = new DOMParser().parseFromString(html, 'text/html');
    const nm = novo.querySelector('#corpo'), am = $('#corpo');
    if (!nm || !am) return;
    const stNovo = nm.querySelector('#status-sync'), stAtual = $('#status-sync', am);
    if (stNovo && stAtual) stAtual.innerHTML = stNovo.innerHTML;
    if (assinatura(novo) === assinatura(document)) return;
    const antes = $$('[data-count]', am).map((e) => parseFloat(e.dataset.count) || 0);
    const rolagem = window.scrollY;
    am.innerHTML = nm.innerHTML;
    $$('.reveal', am).forEach((e) => e.classList.add('on'));
    const depois = $$('[data-count]', am);
    depois.forEach((e, i) => {
      const alvo = parseFloat(e.dataset.count) || 0;
      if (depois.length === antes.length && antes[i] !== alvo) { contar(e, antes[i]); e.classList.add('piscou'); setTimeout(() => e.classList.remove('piscou'), 1600); }
      else contar(e, alvo);
    });
    // graficos: roda de novo os scripts da pagina nova (em bloco proprio, para "const" nao colidir)
    const sp = $('#scripts-pagina'), nsp = novo.querySelector('#scripts-pagina');
    if (sp && nsp) {
      sp.innerHTML = '';
      $$('script', nsp).forEach((s) => { const n = document.createElement('script'); n.textContent = '{' + s.textContent + '\n}'; sp.appendChild(n); });
    }
    window.scrollTo(0, rolagem);
  }
  async function atualizar() {
    if (!CFG.logado || ocupado || document.visibilityState !== 'visible') return;
    ocupado = true;
    try {
      const r = await fetch('/api/atualizar' + (versao ? '?v=' + encodeURIComponent(versao) : ''), { method: 'POST', headers: { 'X-CSRF': csrf } });
      const j = await r.json();
      if (j.intervalo) espera = Math.max(10, Math.min(300, j.intervalo));
      versao = j.versao || versao;
      if (j.mudou && PAGINAS_VIVAS.test(location.pathname) && !document.querySelector('input:focus')) {
        const p = await fetch(location.pathname + location.search, { headers: { 'X-Vivo': '1' }, credentials: 'same-origin' });
        if (p.ok && !p.redirected) trocarConteudo(await p.text());
      }
    } catch (e) { /* offline */ }
    ocupado = false;
  }
  let relogio = null;
  function ciclo() { clearTimeout(relogio); relogio = setTimeout(() => atualizar().finally(ciclo), espera * 1000); }
  if (CFG.logado) {
    setTimeout(() => atualizar().finally(ciclo), 1500);
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') atualizar().finally(ciclo); });
  }

  // ---------- avisos novos (com a pagina aberta) ----------
  const K = 'visto_' + (CFG.uid || '');
  let visto = parseInt(localStorage.getItem(K) || '-1', 10);
  async function checar() {
    if (!CFG.logado) return;
    try {
      const j = await (await fetch('/api/eventos?depois=' + Math.max(visto, 0))).json();
      if (visto < 0) { visto = j.ultimo; localStorage.setItem(K, visto); return; }
      if (j.novos.length) {
        j.novos.forEach((e) => toast(e.titulo, e.corpo, e.tipo));
        $$('.badge-n').forEach((b) => { b.textContent = j.novos.length; b.style.display = 'inline-block'; });
        visto = j.ultimo; localStorage.setItem(K, visto);
      }
    } catch (e) {}
  }
  if (location.pathname === '/avisos') localStorage.removeItem(K);
  checar(); setInterval(checar, 60000);

  // ---------- notificacoes push ----------
  const b64 = (s) => { const p = '='.repeat((4 - (s.length % 4)) % 4); const r = atob((s + p).replace(/-/g, '+').replace(/_/g, '/')); return Uint8Array.from([...r].map((c) => c.charCodeAt(0))); };
  const suportaPush = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window && CFG.vapid;
  async function inscrito() {
    if (!suportaPush) return false;
    const reg = await navigator.serviceWorker.ready;
    return !!(await reg.pushManager.getSubscription());
  }
  async function ativarPush(btn) {
    if (!suportaPush) {
      toast('Notificações', /iphone|ipad/i.test(navigator.userAgent) ? 'No iPhone: toque em Compartilhar > Adicionar à Tela de Início e abra pelo ícone.' : 'Este navegador não suporta notificações.', 'erro');
      return;
    }
    btn && (btn.disabled = true);
    try {
      const perm = await Notification.requestPermission();
      if (perm !== 'granted') throw new Error('Permissão negada. Libere as notificações nas configurações do navegador.');
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64(CFG.vapid) });
      const r = await fetch('/api/push', { method: 'POST', headers: { 'X-CSRF': csrf, 'Content-Type': 'application/json' }, body: JSON.stringify(sub) });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.erro || ('O servidor recusou a inscrição (código ' + r.status + ').'));
      if (j.enviados) toast('Notificações ativadas', 'Enviamos um teste: ele deve aparecer agora neste aparelho.');
      else toast('Inscrito, mas o teste falhou', (j.erros || []).join('; ') || 'Sem detalhes.', 'erro');
      pintarPush();
    } catch (e) { toast('Não deu para ativar', e.message, 'erro'); }
    btn && (btn.disabled = false);
  }
  async function desativarPush() {
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    if (sub) {
      await fetch('/api/push', { method: 'DELETE', headers: { 'X-CSRF': csrf, 'Content-Type': 'application/json' }, body: JSON.stringify({ endpoint: sub.endpoint }) });
      await sub.unsubscribe();
    }
    toast('Notificações desativadas', 'Este aparelho não vai mais receber avisos.');
    pintarPush();
  }
  async function pintarPush() {
    const on = await inscrito();
    $$('[data-push]').forEach((b) => { b.textContent = on ? 'Desativar notificações' : 'Ativar notificações'; b.dataset.on = on ? '1' : ''; });
    const ban = $('#banner-push');
    if (ban && CFG.logado && suportaPush && !on && Notification.permission !== 'denied' && !localStorage.getItem('push_fechado')) ban.classList.add('mostrar');
    if (ban && on) ban.classList.remove('mostrar');
  }
  $$('[data-push]').forEach((b) => b.addEventListener('click', () => (b.dataset.on ? desativarPush() : ativarPush(b))));
  $$('[data-teste]').forEach((b) => b.addEventListener('click', async () => {
    toast('Teste em 10 segundos', 'Feche o app ou bloqueie a tela agora. A notificação vai chegar por fora do app.');
    b.disabled = true;
    fetch('/api/push/teste?espera=10', { method: 'POST', headers: { 'X-CSRF': csrf } })
      .then((r) => r.json()).then((j) => { if (!j.ok) toast('Teste não enviado', (j.erros || []).join('; ') || 'Ative as notificações primeiro.', 'erro'); })
      .catch(() => {}).finally(() => { b.disabled = false; });
  }));
  $$('[data-fechar]').forEach((b) => b.addEventListener('click', () => { b.closest('.banner').classList.remove('mostrar'); localStorage.setItem(b.dataset.fechar, '1'); }));
  if (suportaPush) navigator.serviceWorker.ready.then(pintarPush);

  // ---------- instalar o app ----------
  let pedido = null;
  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault(); pedido = e;
    if (!localStorage.getItem('instalar_fechado')) $('#banner-instalar')?.classList.add('mostrar');
    $$('[data-instalar]').forEach((b) => (b.style.display = ''));
  });
  $$('[data-instalar]').forEach((b) => {
    if (!pedido) b.style.display = 'none';
    b.addEventListener('click', async () => {
      if (!pedido) return;
      pedido.prompt();
      await pedido.userChoice;
      pedido = null;
      $('#banner-instalar')?.classList.remove('mostrar');
    });
  });
  window.addEventListener('appinstalled', () => toast('App instalado', 'Abra pelo ícone "Auditoria".'));
})();
