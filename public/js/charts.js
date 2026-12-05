/* Graficos leves em HTML/SVG (sem biblioteca externa), com animacao e tooltip. */
(function () {
  const NF = new Intl.NumberFormat('pt-BR');
  const fmtN = (v) => NF.format(Math.round(v || 0));
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function quandoVisivel(el, fn) {
    if (!('IntersectionObserver' in window)) return fn();
    const io = new IntersectionObserver((es) => es.forEach((e) => { if (e.isIntersecting) { fn(); io.disconnect(); } }), { threshold: 0.2 });
    io.observe(el);
  }

  function tooltip(box) {
    const t = document.createElement('div');
    t.className = 'tip';
    box.appendChild(t);
    return {
      show(html, x, y) {
        t.innerHTML = html;
        t.classList.add('on');
        const bw = box.clientWidth, tw = t.offsetWidth;
        t.style.left = Math.max(0, Math.min(bw - tw, x - tw / 2)) + 'px';
        t.style.top = Math.max(-10, y - t.offsetHeight - 12) + 'px';
      },
      hide() { t.classList.remove('on'); },
    };
  }

  function vazio(el, msg) {
    el.innerHTML = `<div class="vazio">${esc(msg || 'Sem dados ainda.')}</div>`;
  }

  function legenda(series) {
    return '<div class="ch-leg">' + series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.label)}</span>`).join('') + '</div>';
  }

  /* Barras horizontais, uma cor por entidade (o rotulo nomeia cada barra). */
  function barsH(el, items, o = {}) {
    const fmt = o.fmt || fmtN;
    if (!items.length || items.every((i) => !i.value)) return vazio(el, o.vazio);
    const max = Math.max(...items.map((i) => i.value || 0)) || 1;
    el.classList.add('ch');
    el.innerHTML = '<div class="bh">' + items.map((i, k) => `
      <div class="row" data-k="${k}">
        <div class="top"><div class="l" title="${esc(i.label)}">${esc(i.label)}</div>
        <div class="v">${fmt(i.value)}${i.extra ? `<small>${esc(i.extra)}</small>` : ''}</div></div>
        <div class="t"><div class="s" style="background:${i.color};--d:${k * 0.07}s" data-w="${(100 * (i.value || 0)) / max}"></div></div>
      </div>`).join('') + '</div>';
    quandoVisivel(el, () => el.querySelectorAll('.s').forEach((s) => { s.style.width = Math.max(s.dataset.w, 0.6) + '%'; }));
  }

  /* Barras horizontais empilhadas (ex.: views de cada video por rede). */
  function stackH(el, rows, series, o = {}) {
    const fmt = o.fmt || fmtN;
    const tot = (r) => series.reduce((a, s) => a + (r.parts[s.key] || 0), 0);
    if (!rows.length || rows.every((r) => !tot(r))) return vazio(el, o.vazio);
    const max = Math.max(...rows.map(tot)) || 1;
    el.classList.add('ch');
    el.innerHTML = legenda(series) + '<div class="bh">' + rows.map((r, k) => `
      <div class="row" data-k="${k}">
        <div class="top"><div class="l" title="${esc(r.label)}">${esc(r.label)}</div><div class="v">${fmt(tot(r))}</div></div>
        <div class="t">${series.map((s) => (r.parts[s.key] ? `<div class="s" style="background:${s.color};--d:${k * 0.05}s" data-w="${(100 * r.parts[s.key]) / max}"></div>` : '')).join('')}</div>
      </div>`).join('') + '</div>';
    const tip = tooltip(el);
    el.querySelectorAll('.row').forEach((row) => {
      const r = rows[row.dataset.k];
      const html = `<b>${esc(r.label)}</b>` + series.map((s) => `<div><i style="background:${s.color}"></i>${esc(s.label)}<span>${fmt(r.parts[s.key] || 0)}</span></div>`).join('');
      [row].forEach((c) => {
        c.addEventListener('mousemove', (e) => { const b = el.getBoundingClientRect(); tip.show(html, e.clientX - b.left, e.clientY - b.top); });
        c.addEventListener('mouseleave', () => tip.hide());
      });
    });
    quandoVisivel(el, () => el.querySelectorAll('.s').forEach((s) => { s.style.width = s.dataset.w + '%'; }));
  }

  /* Colunas empilhadas por dia (vendas nos ultimos 30 dias). */
  function columns(el, serie, series, o = {}) {
    const fmt = o.fmt || fmtN;
    const total = (d) => series.reduce((a, s) => a + (d[s.key] || 0), 0);
    if (!serie.length || serie.every((d) => !total(d))) return vazio(el, o.vazio);
    el.classList.add('ch');
    const W = 720, H = o.height || 210, pl = 30, pb = 22, pt = 8;
    const max = Math.max(1, ...serie.map(total));
    const passo = Math.max(1, Math.ceil(max / 3));
    const topo = passo * 3;
    const cw = (W - pl) / serie.length;
    const bw = Math.max(3, Math.min(22, cw * 0.62));
    const y = (v) => pt + (H - pt - pb) * (1 - v / topo);
    let g = '<g class="grid">';
    for (let i = 0; i <= 3; i++) {
      const v = passo * i;
      g += `<line x1="${pl}" x2="${W}" y1="${y(v)}" y2="${y(v)}"></line><text x="${pl - 8}" y="${y(v) + 4}" text-anchor="end">${fmt(v)}</text>`;
    }
    g += '</g>';
    let bars = '', hits = '';
    serie.forEach((d, i) => {
      const x = pl + i * cw + (cw - bw) / 2;
      let acc = 0;
      series.forEach((s) => {
        const v = d[s.key] || 0;
        if (!v) return;
        const y1 = y(acc + v), y0 = y(acc);
        bars += `<rect class="bar" x="${x}" y="${y1}" width="${bw}" height="${Math.max(0, y0 - y1 - 2)}" rx="${Math.min(4, bw / 3)}" fill="${s.color}" style="--d:${i * 0.018}s"></rect>`;
        acc += v;
      });
      hits += `<rect class="hl" x="${pl + i * cw}" y="${pt}" width="${cw}" height="${H - pt - pb}" data-i="${i}"></rect>`;
      if (i % Math.ceil(serie.length / 6) === 0 || i === serie.length - 1) {
        const [, m, dd] = d.dia.split('-');
        g += `<text x="${pl + i * cw + cw / 2}" y="${H - 4}" text-anchor="middle">${dd}/${m}</text>`;
      }
    });
    el.innerHTML = (series.length > 1 ? legenda(series) : '') +
      `<div class="cols"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="height:${H}px">${g}${hits}${bars}</svg></div>`;
    const tip = tooltip(el);
    const svg = el.querySelector('svg');
    el.querySelectorAll('.hl').forEach((r) => {
      const d = serie[r.dataset.i];
      const [a, m, dd] = d.dia.split('-');
      const html = `<b>${dd}/${m}/${a}</b>` + series.map((s) => `<div><i style="background:${s.color}"></i>${esc(s.label)}<span>${fmt(d[s.key] || 0)}</span></div>`).join('');
      r.addEventListener('mousemove', (e) => {
        el.querySelectorAll('.hl').forEach((h) => (h.style.opacity = 0));
        r.style.opacity = 1;
        const b = el.getBoundingClientRect();
        tip.show(html, e.clientX - b.left, svg.getBoundingClientRect().top - b.top + 30);
      });
      r.addEventListener('mouseleave', () => { r.style.opacity = 0; tip.hide(); });
    });
    quandoVisivel(el, () => requestAnimationFrame(() => el.classList.add('on')));
  }

  /* Linhas por dia, uma por serie (ex.: uma linha por rede), desenhando-se, com tooltip por dia. */
  function linhas(el, serie, series, o = {}) {
    const fmt = o.fmt || fmtN;
    if (!serie.length || serie.every((d) => series.every((s) => !d[s.key]))) return vazio(el, o.vazio);
    el.classList.add('ch');
    const W = 720, H = o.height || 220, pl = 40, pr = 8, pb = 22, pt = 10;
    const max = Math.max(1, ...serie.flatMap((d) => series.map((s) => d[s.key] || 0)));
    const passo = Math.max(1, Math.ceil(max / 3));
    const topo = passo * 3;
    const n = serie.length;
    const x = (i) => pl + (n === 1 ? (W - pl - pr) / 2 : (i * (W - pl - pr)) / (n - 1));
    const y = (v) => pt + (H - pt - pb) * (1 - v / topo);
    let g = '<g class="grid">';
    for (let i = 0; i <= 3; i++) {
      const v = passo * i;
      g += `<line x1="${pl}" x2="${W - pr}" y1="${y(v)}" y2="${y(v)}"></line><text x="${pl - 6}" y="${y(v) + 4}" text-anchor="end">${fmtN(v)}</text>`;
    }
    g += '</g>';
    serie.forEach((d, i) => {
      if (i % Math.ceil(n / 6) === 0 || i === n - 1) {
        const [, m, dd] = d.dia.split('-');
        g += `<text x="${x(i)}" y="${H - 4}" text-anchor="middle">${dd}/${m}</text>`;
      }
    });
    let ls = '', pts = '';
    series.forEach((s) => {
      const p = serie.map((d, i) => `${x(i).toFixed(1)} ${y(d[s.key] || 0).toFixed(1)}`);
      ls += `<path class="ln" d="M${p.join(' L')}" stroke="${s.color}"></path>`;
      if (n <= 45) pts += serie.map((d, i) => `<circle class="pt" cx="${x(i)}" cy="${y(d[s.key] || 0)}" r="3" fill="${s.color}"></circle>`).join('');
    });
    const cw = (W - pl - pr) / Math.max(1, n - 1);
    let hits = '';
    serie.forEach((d, i) => { hits += `<rect class="hl" x="${x(i) - cw / 2}" y="${pt}" width="${cw}" height="${H - pt - pb}" data-i="${i}"></rect>`; });
    el.innerHTML = legenda(series) + `<div class="cols linhas"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" style="height:${H}px">${g}${hits}${ls}${pts}</svg></div>`;
    // o traco e medido na tela (a linha nao estica com o grafico), entao a animacao usa o comprimento
    // em pixels e, terminada, solta o tracejado para a linha nunca ficar cortada
    const lns = el.querySelectorAll('path.ln');
    const tip = tooltip(el);
    const svg = el.querySelector('svg');
    el.querySelectorAll('.hl').forEach((r) => {
      const d = serie[r.dataset.i];
      const [a, m, dd] = d.dia.split('-');
      const html = `<b>${dd}/${m}/${a}</b>` + series.map((s) => `<div><i style="background:${s.color}"></i>${esc(s.label)}<span>${fmt(d[s.key] || 0)}</span></div>`).join('');
      r.addEventListener('mousemove', (e) => {
        el.querySelectorAll('.hl').forEach((h) => (h.style.opacity = 0));
        r.style.opacity = 1;
        const b = el.getBoundingClientRect();
        tip.show(html, e.clientX - b.left, svg.getBoundingClientRect().top - b.top + 30);
      });
      r.addEventListener('mouseleave', () => { r.style.opacity = 0; tip.hide(); });
    });
    const escala = svg.getBoundingClientRect().width / W || 1;
    lns.forEach((p) => p.style.setProperty('--len', Math.ceil(p.getTotalLength() * Math.max(1, escala)) + 20));
    quandoVisivel(el, () => requestAnimationFrame(() => {
      el.classList.add('on');
      setTimeout(() => lns.forEach((p) => (p.style.strokeDasharray = 'none')), 1500);
    }));
  }

  /* Mini linha (sparkline) desenhando-se. */
  function spark(el, valores, cor) {
    if (!valores.length || valores.every((v) => !v)) { el.innerHTML = ''; return; }
    const W = 120, H = 32, max = Math.max(...valores) || 1;
    const pts = valores.map((v, i) => [(i * W) / (valores.length - 1 || 1), H - 3 - (v / max) * (H - 6)]);
    const d = 'M' + pts.map((p) => p.map((n) => n.toFixed(1)).join(' ')).join(' L');
    el.classList.add('spark');
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" preserveAspectRatio="none"><path class="l" d="${d}" stroke="${cor}"></path></svg>`;
    const p = el.querySelector('path');
    p.style.setProperty('--len', p.getTotalLength());
    quandoVisivel(el, () => requestAnimationFrame(() => el.classList.add('on')));
  }

  /* Evolucao diaria com escolha de metrica e periodo.
     evo = {dias: [...], g: {perfil: {rede: {views|curtidas|comentarios: [ganho por dia]}}}}
     porRede: series sao as redes de um perfil; senao, series sao os perfis (somando as redes). */
  function evolucao(el, evo, series, o = {}) {
    const METS = [['views', 'Views'], ['curtidas', 'Curtidas'], ['comentarios', 'Coment.']];
    const PERS = [[7, '7 dias'], [30, '30 dias'], [90, '90 dias'], [0, 'Tudo']];
    const K = 'evo:' + location.pathname;
    let st = { m: 'views', p: 30 };
    try { st = Object.assign(st, JSON.parse(sessionStorage.getItem(K) || '{}')); } catch (e) {}
    if (!evo.dias || !evo.dias.length) return vazio(el, o.vazio);
    const chips = (lista, atual, tipo) => '<div class="chips" style="margin:0">' + lista.map(([v, r]) =>
      `<button class="chip ${v === atual ? 'ativo' : ''}" data-${tipo}="${v}">${esc(r)}</button>`).join('') + '</div>';
    function pinta() {
      const n = evo.dias.length, ini = st.p ? Math.max(0, n - st.p) : 0;
      const serie = evo.dias.slice(ini).map((dia, j) => {
        const i = ini + j, d = { dia };
        series.forEach((s) => {
          if (o.perfil) d[s.key] = ((evo.g[o.perfil] || {})[s.key] || {})[st.m]?.[i] || 0;
          else if (o.redes) d[s.key] = Object.values(evo.g).reduce((a, pf) => a + (((pf[s.key] || {})[st.m] || [])[i] || 0), 0);
          else d[s.key] = Object.values(evo.g[s.key] || {}).reduce((a, r) => a + ((r[st.m] || [])[i] || 0), 0);
        });
        return d;
      });
      const tot = serie.reduce((a, d) => a + series.reduce((b, s) => b + (d[s.key] || 0), 0), 0);
      el.innerHTML = `<div class="evo-ctl">${chips(METS, st.m, 'm')}${chips(PERS, st.p, 'p')}</div>
        <div class="mut peq" style="margin:10px 0 4px">${fmtN(tot)} ${esc(METS.find((x) => x[0] === st.m)[1].toLowerCase())} no período</div><div class="evo-g"></div>`;
      (o.linhas ? linhas : columns)(el.querySelector('.evo-g'), serie, series, { height: o.height || 220, vazio: o.vazio });
      el.querySelectorAll('[data-m]').forEach((b) => b.addEventListener('click', () => { st.m = b.dataset.m; salva(); }));
      el.querySelectorAll('[data-p]').forEach((b) => b.addEventListener('click', () => { st.p = +b.dataset.p; salva(); }));
    }
    function salva() { sessionStorage.setItem(K, JSON.stringify(st)); pinta(); }
    pinta();
  }

  window.Charts = { barsH, stackH, columns, linhas, spark, evolucao, fmtN };
})();
