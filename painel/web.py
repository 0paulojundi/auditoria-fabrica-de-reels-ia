"""Auditoria - Fabrica de Reels IA: analytics, vendas (com order bumps), insights, avisos e contas."""
import hashlib
import hmac
import json
import logging
import os
import secrets
import sys
import time
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from urllib.parse import quote

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request, session,
                   url_for)

from . import agenda, contas, fontes, push, redes, relatorio, store, sync
from .metricas import COLUNAS, HIST, REDES_BUFFER, SOMA, do_post, norm  # noqa: F401
from .config import (APP_NOME, PRODUTOS, PROJETOS, REDE_COR, REDE_NOME, REDES, SITE_VENDAS, TZ, env)

logging.basicConfig(level=logging.INFO)
app = Flask(__name__)
app.secret_key = env("SECRET_KEY") or "troque-esta-chave-no-vercel"
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=bool(env("VERCEL")), PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30)

STATUS = {"scheduled": "Agendado", "sending": "Enviando", "sent": "Publicado", "error": "Erro"}
VENDA_STATUS = {"paid": "Aprovada", "approved": "Aprovada", "authorized": "Autorizada", "completed": "Aprovada",
                "waiting_payment": "Aguardando pagamento", "refused": "Recusada", "refunded": "Reembolsada",
                "chargedback": "Chargeback", "pending_refund": "Reembolso pendente",
                "refund_requested": "Reembolso pedido", "processing": "Processando", "pending": "Pendente"}

def local(s, fmt="%d/%m %H:%M"):
    d = sync.iso(s) if isinstance(s, str) else s
    return d.astimezone(TZ).strftime(fmt) if d else "-"


def num(v, casas=0):
    if v is None or v == "":
        return "–"
    if casas or (isinstance(v, float) and not v.is_integer()):
        return f"{v:,.{casas or 1}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{int(v):,}".replace(",", ".")


def brl(centavos):
    return "R$ " + num((centavos or 0) / 100, 2)


app.jinja_env.globals.update(PROJETOS=PROJETOS, PRODUTOS=PRODUTOS, REDES=REDES, REDE_NOME=REDE_NOME, REDE_COR=REDE_COR,
                             STATUS=STATUS, VENDA_STATUS=VENDA_STATUS, COLUNAS=COLUNAS, APP_NOME=APP_NOME,
                             local=local, num=num, brl=brl, SITE_VENDAS=SITE_VENDAS, yt_intervalo=sync.yt_intervalo,
                             tt_intervalo=sync.tt_intervalo)


# ------------------------------------------------------------------ seguranca
@app.before_request
def antes():
    g.uid = session.get("u")
    g.u = contas.todas().get(g.uid) if g.uid else None
    if g.uid and not g.u:
        session.clear()
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    if request.method == "POST" and not request.path.startswith("/api/") and \
            request.form.get("csrf") != session["csrf"]:
        abort(400, "Formulário expirado. Recarregue a página.")


# verificacao de dominio do TikTok (arquivo publico, sem login)
TIKTOK_VERIFICACOES = {"hDalMnKTUbJOec6TeiiF6Wq1GjfMmRdT"}


@app.route("/tiktok<cod>.txt")
@app.route("/<path:pasta>/tiktok<cod>.txt")
def tiktok_verificacao(cod, pasta=None):
    if cod not in TIKTOK_VERIFICACOES:
        abort(404)
    return ("tiktok-developers-site-verification=" + cod, 200, {"Content-Type": "text/plain; charset=utf-8"})


@app.context_processor
def ctx():
    velho = False
    if g.u:
        em = store.get("sync_em")
        velho = not em or sync.agora() - sync.iso(em) > timedelta(seconds=60)
    return {"usuario": g.u, "uid": g.uid, "csrf": session.get("csrf"), "velho": velho,
            "meus": contas.visiveis(g.u) if g.u else [], "vapid": push.chave_publica()}


@app.after_request
def cab(r):
    r.headers.setdefault("X-Frame-Options", "DENY")
    r.headers.setdefault("X-Content-Type-Options", "nosniff")
    r.headers.setdefault("Referrer-Policy", "same-origin")
    if r.mimetype == "text/html":
        r.headers["Cache-Control"] = "no-store"
    return r


def login_req(f):
    @wraps(f)
    def w(*a, **k):
        if not g.u:
            if request.path.startswith("/api/"):
                return jsonify(erro="login"), 401
            return redirect(url_for("entrar", proximo=request.path))
        return f(*a, **k)
    return w


def admin_req(f):
    @wraps(f)
    @login_req
    def w(*a, **k):
        if g.u["papel"] != "admin":
            abort(403)
        return f(*a, **k)
    return w


def checar(p):
    if p not in PROJETOS or not contas.pode_ver(g.u, p):
        abort(404)


def _bate(token_env, recebido):
    esperado = env(token_env)
    return bool(esperado) and hmac.compare_digest(esperado, recebido or "")


# ------------------------------------------------------------------ dados
def dados_projeto(p, fonte=None, ref=None):
    """Numeros de um perfil. `fonte` = foto congelada (posts, yt, ig, tt) para o relatorio; `ref` = "agora" da foto.
    Stories ficam fora de videos/totais/contagens e vao para a lista propria `stories`."""
    agora_ = ref or sync.agora()
    if fonte:
        salvo = {"posts": (fonte.get("posts") or {}).get(p, {}) or {}}
    else:
        salvo = store.get(f"posts:{p}", {}) or {}
    posts = salvo.get("posts", {})
    videos = {}
    tot = {r: defaultdict(float) for r in REDES}
    eng, media = defaultdict(list), defaultdict(list)
    cont = defaultdict(int)
    proximo = None
    if fonte:
        yt, ig, tt = fonte.get("yt") or {}, fonte.get("ig") or {}, fonte.get("tt") or {}
    else:
        yt = (store.get("yt_vivo", {}) or {}).get("dados") or {}
        ig = sync.ig_dados()
        tt = sync.tt_dados()
    stories, n_posts = [], 0
    for pid, i in posts.items():
        if i.get("tipo") == "story":
            if i.get("status") == "sent":
                cont["stories"] += 1
                cont["stories_" + (i.get("rede") or "")] += 1
                stories.append({"id": pid, "rede": i.get("rede"), "quando": sync.iso(i.get("sentAt") or i.get("dueAt")),
                                "link": i.get("link"), "metricas": i.get("metricas") or {}, "m": norm(i.get("metricas"))})
            continue
        n_posts += 1
        m, ao_vivo = do_post(i, yt, ig, p, tt)  # YouTube: numeros ao vivo no lugar dos da Buffer (1x/dia)
        quando = sync.iso(i.get("sentAt") or i.get("dueAt"))
        if ao_vivo:
            i = {**i, "ao_vivo": True}
        elif i.get("status") == "sent" and quando and agora_ - quando < timedelta(hours=48) \
                and not any(isinstance(x, (int, float)) and x for x in m.values()):
            # a Buffer so mede ~1x por dia: zero logo apos o post quer dizer "ainda nao medido", nao zero views
            i = {**i, "aguardando": True}
        chave = i["titulo"]
        v = videos.setdefault(chave, {"titulo": chave, "redes": {}, "quando": quando, "views": 0})
        if quando and (v["quando"] is None or quando < v["quando"]):
            v["quando"] = quando
        v["redes"][i["rede"]] = {**i, "m": m, "pid": pid}
        v.setdefault("ids", []).append(pid)
        cont[i["status"]] += 1
        if i["status"] == "sent":
            cont["sent_" + i["rede"]] += 1
            cont["reels"] += 1   # videos (Reels, TikTok, Shorts e posts), sempre separados dos stories
            v["views"] += m.get("views") or 0
            for k in SOMA:
                if isinstance(m.get(k), (int, float)) and i["rede"] in tot:
                    tot[i["rede"]][k] += m[k]
            if isinstance(m.get("eng"), (int, float)):
                eng[i["rede"]].append(m["eng"])
            if isinstance(m.get("media"), (int, float)) and m.get("views"):
                media[i["rede"]].append(m["media"])
        elif i["status"] == "scheduled" and quando and quando > agora_:
            if proximo is None or quando < proximo[0]:
                proximo = (quando, i["titulo"])
    for r in REDES:
        tot[r]["eng"] = round(sum(eng[r]) / len(eng[r]), 2) if eng[r] else None
        tot[r]["media"] = round(sum(media[r]) / len(media[r]), 1) if media[r] else None
    geral = {k: sum(tot[r].get(k, 0) for r in REDES) for k in SOMA}
    todos_eng = [x for r in REDES for x in eng[r]]
    geral["eng"] = round(sum(todos_eng) / len(todos_eng), 2) if todos_eng else None
    lista = sorted(videos.values(), key=lambda v: v["quando"] or agora_)
    for n, v in enumerate(lista, 1):
        v["n"] = n
        v["publicado"] = any(x["status"] == "sent" for x in v["redes"].values())
    stories.sort(key=lambda s: s["quando"] or agora_)
    return {"videos": lista, "tot": tot, "geral": geral, "cont": cont, "total": n_posts, "stories": stories,
            "proximo": proximo, "atualizado": salvo.get("atualizado"), "erro": salvo.get("erro")}


def _somar_itens(produtos, v):
    """Soma a venda por produto. O principal e cada order bump contam no faturamento.

    Sem os itens (venda antiga), vale o produto e o total. Valor desconhecido de um item usa o preco
    do catalogo; o total da venda (bruto) nunca muda, entao o faturamento geral inclui os bumps."""
    itens = v.get("itens") or [{"nome": v.get("produto"), "chave": fontes.produto_chave(v.get("produto")),
                                "valor": v.get("bruto")}]
    for it in itens:
        k = it.get("chave") if it.get("chave") in produtos else "outro"
        valor = it.get("valor")
        if valor is None:
            valor = (PRODUTOS.get(k) or {}).get("preco") or 0
        produtos[k]["qtd"] += 1
        produtos[k]["bruto"] += valor


def dados_vendas(projs, dias=30, sem=False):
    vendas = store.get("vendas", {}) or {}
    inicio = (sync.agora() - timedelta(days=dias - 1)).astimezone(TZ).date()
    por_dia = {(inicio + timedelta(days=i)).isoformat(): defaultdict(int) for i in range(dias)}
    res = {p: {"qtd": 0, "bruto": 0, "liquido": 0, "estornos": 0,
               "qtd_dia": 0, "bruto_dia": 0, "qtd_sem": 0, "bruto_sem": 0} for p in list(projs) + [None]}
    hoje_l = sync.agora().astimezone(TZ).date()
    lista = []
    produtos = {k: {"qtd": 0, "bruto": 0} for k in list(PRODUTOS) + ["outro"]}
    for oid, v in vendas.items():
        p = v.get("proj")
        if p not in res:
            continue
        d = sync.iso(v.get("data"))
        ok = v.get("status") in sync.VENDIDO
        if ok:
            res[p]["qtd"] += 1
            res[p]["bruto"] += v.get("bruto") or 0
            res[p]["liquido"] += v.get("liquido") or 0
            if p in projs or sem:
                _somar_itens(produtos, v)
            if d:
                dia = d.astimezone(TZ).date().isoformat()
                if dia in por_dia:
                    por_dia[dia][p or "sem"] += 1
                idade = (hoje_l - d.astimezone(TZ).date()).days
                if idade == 0:
                    res[p]["qtd_dia"] += 1
                    res[p]["bruto_dia"] += v.get("bruto") or 0
                if 0 <= idade < 7:
                    res[p]["qtd_sem"] += 1
                    res[p]["bruto_sem"] += v.get("bruto") or 0
        elif v.get("status") in sync.ESTORNO:
            res[p]["estornos"] += 1
        lista.append({**v, "id": oid, "quando": d})
    lista.sort(key=lambda v: v["quando"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    serie = [{"dia": k, **{p: c.get(p, 0) for p in list(projs) + ["sem"]}} for k, c in por_dia.items()]
    return {"res": res, "lista": lista, "serie": serie, "produtos": produtos}


def dados_evolucao(projs):
    """Ganho por dia (views, curtidas, comentarios) de cada perfil e rede, a partir do historico
    acumulado (Buffer + YouTube ao vivo). O 1o dia registrado so serve de base."""
    hist = store.get("historico", {}) or {}
    todos = sorted({d for p in projs for d in (hist.get(p) or {})})
    if len(todos) < 2:
        return {"dias": [], "g": {}}
    ini, fim = date.fromisoformat(todos[0]), date.fromisoformat(todos[-1])
    dias = [(ini + timedelta(days=i)).isoformat() for i in range((fim - ini).days + 1)][1:]
    g_ = {}
    for p in projs:
        hp = hist.get(p) or {}
        ant = None
        serie = {r: {k: [] for k in ("views", "curtidas", "comentarios")} for r in REDES}
        base = hp.get(todos[0])
        ant = base
        for d in dias:
            atual = hp.get(d)
            for r in REDES:
                for k in serie[r]:
                    if atual and ant:
                        v = (atual.get(r) or {}).get(k, 0) - (ant.get(r) or {}).get(k, 0)
                    else:
                        v = 0
                    serie[r][k].append(max(0, v))
            if atual:
                ant = atual
        g_[p] = serie
    return {"dias": dias, "g": g_}


def resumo_redes(evo, dps):
    """Views e curtidas por rede: hoje (agora - fim de ontem), ontem, semana (7 dias) e mes (30 dias),
    somando os perfis. "Agora" vem dos numeros atuais (YouTube ao vivo, Instagram/TikTok da Buffer);
    sem o retrato de um dia anterior, a base e o 1o retrato guardado (o app ainda esta comecando)."""
    hist = store.get("historico", {}) or {}
    bases = store.get("historico_base", {}) or {}
    hoje = sync.agora().astimezone(TZ).date()
    MET = ("views", "curtidas")
    def _t(r, k):
        return sum(d["tot"][r].get(k, 0) or 0 for d in dps.values())
    out = {r: {"posts": sum(d["cont"].get("sent_" + r, 0) for d in dps.values()),
               "total_views": _t(r, "views"), "total_curtidas": _t(r, "curtidas"),
               # engajamento = (curtidas + comentarios + compartilhamentos) / views, somando os posts
               "eng": round(100 * (_t(r, "curtidas") + _t(r, "comentarios") + _t(r, "compart")) / _t(r, "views"), 2)
                      if _t(r, "views") else None,
               **{k: {"hoje": 0, "ontem": 0, "semana": 0, "mes": 0} for k in MET}} for r in REDES}
    desde = None
    for p, d in dps.items():
        hp = hist.get(p) or {}
        antes = sorted(k for k in hp if k < hoje.isoformat())
        bp = bases.get(p) or {}
        primeiro = bp.get("_inicio") or (bp.get(min(k for k in bp if not k.startswith("_"))) if any(not k.startswith("_") for k in bp) else None)
        pd = bp.get("_inicio_pd")

        def base_ate(lim):
            """Sem retrato guardado ate o fim do dia `lim`: o 1o retrato so com os posts que ja existiam
            nessa data (um video postado depois valia 0)."""
            if pd is None:
                return primeiro
            s_ = {}
            for d_pub, redes_ in pd.items():
                if d_pub <= lim:
                    for rr, kv in redes_.items():
                        for kk, vv in kv.items():
                            s_.setdefault(rr, {})[kk] = s_.get(rr, {}).get(kk, 0) + vv
            return s_

        ks = sorted(hp)

        def fim(ref, n):
            """Retrato do fim do dia (ref - n dias); sem ele, a base de antes do app guardar historico."""
            lim = (ref - timedelta(days=n)).isoformat()
            k = [x for x in ks if x <= lim]
            return hp[k[-1]] if k else base_ate(lim)

        def val(f, r, k):
            return ((f or {}).get(r) or {}).get(k, 0) or 0

        if not antes:
            desde = "hoje"
        elif antes[0] > (hoje - timedelta(days=30)).isoformat():
            desde = desde or antes[0]
        kb = hoje   # Instagram/TikTok: "dia anterior" = ontem no calendario; a medicao da Buffer (~3h23) entra nele
        for r in REDES:
            for k in MET:
                agora_ = d["tot"][r].get(k, 0) or 0
                x = out[r][k]
                if not ks:
                    continue
                if r in REDES_BUFFER:
                    # "dia" = ultimo dia fechado (dia da Buffer - 1), "ontem" = o dia antes; total a parte
                    f1 = fim(kb, 1)
                    x["hoje"] += max(0, val(f1, r, k) - val(fim(kb, 2), r, k))
                    x["ontem"] += max(0, val(fim(kb, 2), r, k) - val(fim(kb, 3), r, k))
                    x["semana"] += max(0, val(f1, r, k) - val(fim(kb, 8), r, k))
                    x["mes"] += max(0, val(f1, r, k) - val(fim(kb, 31), r, k))
                else:
                    # YouTube ao vivo: hoje = agora - fim de ontem; ontem = fim de ontem - fim de anteontem
                    f1 = fim(hoje, 1)
                    x["hoje"] += max(0, agora_ - val(f1, r, k))
                    x["ontem"] += max(0, val(f1, r, k) - val(fim(hoje, 2), r, k))
                    x["semana"] += max(0, agora_ - val(fim(hoje, 7), r, k))
                    x["mes"] += max(0, agora_ - val(fim(hoje, 30), r, k))
    tot = {k: {per: sum(out[r][k][per] for r in REDES) for per in ("hoje", "ontem", "semana", "mes")} for k in MET}
    tv = sum(out[r]["total_views"] for r in REDES)
    eng = round(100 * sum(_t(r, k) for r in REDES for k in ("curtidas", "comentarios", "compart")) / tv, 2) if tv else None
    return {"redes": out, "tot": tot, "total_views": tv, "total_curtidas": sum(out[r]["total_curtidas"] for r in REDES),
            "eng": eng, "tem_hist": desde != "hoje", "desde": desde,
            "dia_buffer": (hoje - timedelta(days=1)).isoformat(),
            "dia_buffer2": (hoje - timedelta(days=2)).isoformat(),
            "ontem": (hoje - timedelta(days=1)).isoformat()}


def eventos_de(projs, limite=30):
    adm = g.u["papel"] == "admin"
    ev = [e for e in reversed(store.get("eventos", []) or []) if e.get("proj") in projs or (adm and not e.get("proj"))]
    return ev[:limite]


def insight(p):
    return store.get(f"insights:{p}")


# ------------------------------------------------------------------ paginas
@app.route("/entrar", methods=["GET", "POST"])
def entrar():
    if g.u:
        return redirect(url_for("inicio"))
    if request.method == "POST":
        ip = request.headers.get("x-forwarded-for", request.remote_addr or "").split(",")[0].strip()
        chave = f"falhas:{hashlib.sha256(ip.encode()).hexdigest()[:16]}"
        falhas = [t for t in (store.get(chave, []) or []) if time.time() - t < 600]
        if len(falhas) >= 6:
            flash("Muitas tentativas. Espere 10 minutos.")
            return render_template("entrar.html"), 429
        u = contas.autenticar(request.form.get("usuario"), request.form.get("senha"))
        if u:
            store.put(chave, [])
            session.clear()
            session["u"] = request.form["usuario"].strip().lower()
            session.permanent = True
            prox = request.args.get("proximo", "")
            return redirect(prox if prox.startswith("/") and not prox.startswith("//") else url_for("inicio"))
        store.put(chave, falhas + [time.time()])
        flash("Usuário ou senha incorretos.")
    return render_template("entrar.html")


@app.route("/sair", methods=["POST"])
def sair():
    session.clear()
    return redirect(url_for("entrar"))


@app.route("/")
@login_req
def inicio():
    meus = contas.visiveis(g.u)
    if len(meus) == 1:
        return redirect(url_for("projeto", p=meus[0]))
    dp = {p: dados_projeto(p) for p in meus}
    vd = dados_vendas(meus, sem=g.u["papel"] == "admin")
    total = {"views": sum(d["geral"]["views"] for d in dp.values()),
             "posts": sum(d["cont"].get("sent", 0) for d in dp.values()),
             "vendas": sum(r["qtd"] for r in vd["res"].values()),
             "bruto": sum(r["bruto"] for r in vd["res"].values()),
             "com_perfil": sum(r["qtd"] for k, r in vd["res"].items() if k),
             "sem_perfil": vd["res"][None]["qtd"] if g.u["papel"] == "admin" else 0,
             "bruto_dia": sum(r["bruto_dia"] for r in vd["res"].values()),
             "bruto_sem": sum(r["bruto_sem"] for r in vd["res"].values()),
             "qtd_dia": sum(r["qtd_dia"] for r in vd["res"].values()),
             "qtd_sem": sum(r["qtd_sem"] for r in vd["res"].values())}
    graf = {
        "views": [{"label": PROJETOS[p]["nome"], "value": dp[p]["geral"]["views"], "color": PROJETOS[p]["cor"]} for p in meus],
        "vendas": [{"label": f"{PROJETOS[p]['nome']} · {PROJETOS[p]['tag']}", "value": vd["res"][p]["qtd"],
                    "color": PROJETOS[p]["cor"], "extra": brl(vd["res"][p]["bruto"])} for p in meus],
        "serie": vd["serie"],
        "series": [{"key": p, "label": PROJETOS[p]["nome"], "color": PROJETOS[p]["cor"]} for p in meus]
                  + ([{"key": "sem", "label": "Sem perfil", "color": "#7d84a8"}] if g.u["papel"] == "admin" else []),
        "evo": dados_evolucao(meus),
        "redes": [{"key": r, "label": REDE_NOME[r], "color": REDE_COR[r]} for r in REDES],
    }
    rs = resumo_redes(graf["evo"], dp)
    return render_template("inicio.html", dp=dp, vd=vd, total=total, graf=graf, rs=rs, eventos=eventos_de(meus, 12),
                           atualizado=store.get("sync_em"))


@app.route("/p/<p>")
@login_req
def projeto(p):
    checar(p)
    d = dados_projeto(p)
    vd = dados_vendas([p])
    graf = {
        "videos": [{"label": f"#{v['n']} {v['titulo']}",
                    "parts": {r: (v["redes"][r]["m"].get("views") or 0) if r in v["redes"] and v["redes"][r]["status"] == "sent" else 0 for r in REDES}}
                   for v in sorted((x for x in d["videos"] if x["publicado"]), key=lambda x: -x["views"])],
        "redes": [{"key": r, "label": REDE_NOME[r], "color": REDE_COR[r]} for r in REDES],
        "porRede": {k: [{"label": REDE_NOME[r], "value": d["tot"][r].get(k) or 0, "color": REDE_COR[r]} for r in REDES]
                    for k in ("views", "curtidas", "compart", "comentarios")},
        "serie": vd["serie"],
        "series": [{"key": p, "label": f"Vendas {PROJETOS[p]['tag']}", "color": PROJETOS[p]["cor"]}],
        "evo": dados_evolucao([p]),
    }
    rs = resumo_redes(graf["evo"], {p: d})
    return render_template("projeto.html", p=p, d=d, vd=vd, graf=graf, rs=rs, ins=insight(p),
                           eventos=eventos_de([p], 10), atualizado=store.get("sync_em"))


@app.route("/vendas")
@login_req
def vendas():
    meus = contas.visiveis(g.u)
    vd = dados_vendas(meus, dias=30, sem=g.u["papel"] == "admin")
    lista = [v for v in vd["lista"] if v.get("proj") in meus or (g.u["papel"] == "admin" and not v.get("proj"))]
    return render_template("vendas.html", vd=vd, lista=lista[:300], meus=meus)


@app.route("/avisos")
@login_req
def avisos():
    return render_template("avisos.html", eventos=eventos_de(contas.visiveis(g.u), 200))


@app.route("/relatorio")
@login_req
def relatorio_pagina():
    rels = store.get("relatorios2", {}) or {}
    chaves = sorted(rels, reverse=True)
    ini, fim = relatorio.janela()
    atual = relatorio.chave(ini)
    pedido = request.args.get("s")
    k = pedido if pedido in rels else (atual if atual in rels else None)   # sem botao apertado, so a mensagem
    rel = relatorio.filtrar(rels[k], contas.visiveis(g.u)) if k else None
    semanas = [{"k": c, "rot": relatorio.rotulo(rels[c])} for c in chaves]
    return render_template("relatorio.html", rel=rel, k=k, semanas=semanas, v=relatorio.visao(rel) if rel else None,
                           st=relatorio.stories_tot, fmt=relatorio.fmt, brl=relatorio.brl, dm=relatorio.dm,
                           sem_atual=f"{relatorio.dm(ini)} a {relatorio.dm(fim)}", atual=atual, tem_atual=atual in rels,
                           corte=sync.CORTE_H)


@app.route("/relatorio/gerar", methods=["POST"])
@admin_req
def relatorio_gerar():
    try:
        k = relatorio.gerar(sys.modules[__name__])
        flash("Relatório gerado: dados até segunda 23h00, montado e conferido 3 vezes.")
        return redirect(url_for("relatorio_pagina", s=k))
    except relatorio.Falha as e:
        flash(str(e))
    except Exception:
        logging.exception("relatorio")
        flash("Não foi possível gerar o relatório agora. Tente de novo em instantes.")
    return redirect(url_for("relatorio_pagina"))


@app.route("/relatorio/exportar")
@admin_req
def relatorio_exportar():
    rels = store.get("relatorios2", {}) or {}
    k = request.args.get("s")
    if k not in rels:
        abort(404)
    ini, fim = datetime.fromisoformat(rels[k]["ini"]), datetime.fromisoformat(rels[k]["fim"])
    nome = relatorio.nome_arquivo(ini, fim)
    texto = relatorio.md(rels[k])   # admin: todos os perfis
    if request.args.get("f") == "zip":
        corpo, tipo, arq = relatorio.zip_bytes(nome, texto), "application/zip", nome + ".zip"
    else:
        corpo, tipo, arq = texto.encode("utf-8"), "text/markdown; charset=utf-8", nome + ".md"
    r = app.response_class(corpo, mimetype=tipo.split(";")[0])
    if tipo.startswith("text"):
        r.headers["Content-Type"] = tipo
    r.headers["Content-Disposition"] = f"attachment; filename=\"{unicodedata.normalize('NFKD', arq).encode('ascii', 'ignore').decode() or 'relatorio'}\"; filename*=UTF-8''{quote(arq)}"
    return r


@app.route("/conta", methods=["GET", "POST"])
@login_req
def conta():
    if request.method == "POST":
        f = request.form
        if not contas.autenticar(g.uid, f.get("atual")):
            flash("Senha atual incorreta.")
        elif f.get("nova") != f.get("nova2"):
            flash("As senhas novas não conferem.")
        else:
            flash(contas.atualizar(g.uid, senha=f.get("nova")) or "Senha alterada.")
        return redirect(url_for("conta"))
    return render_template("conta.html")


@app.route("/contas", methods=["GET", "POST"])
@admin_req
def gerenciar():
    if request.method == "POST":
        f = request.form
        acao, alvo = f.get("acao"), (f.get("usuario") or "").strip().lower()
        projs = f.getlist("projetos")
        if acao == "criar":
            flash(contas.criar(alvo, f.get("nome"), f.get("senha"), f.get("papel", "gestor"), projs) or f"Conta {alvo} criada.")
        elif acao == "salvar":
            flash(contas.atualizar(alvo, senha=f.get("senha") or None, nome=f.get("nome") or alvo,
                                   papel=f.get("papel", "gestor"), projetos=projs) or f"Conta {alvo} salva.")
        elif acao == "excluir":
            flash("Você não pode excluir a própria conta." if alvo == g.uid else (contas.excluir(alvo) or f"Conta {alvo} excluída."))
        return redirect(url_for("gerenciar"))
    return render_template("contas.html", lista=sorted(contas.todas().items(), key=lambda x: (x[1]["papel"] != "admin", x[0])))


@app.route("/integracoes", methods=["GET", "POST"])
@admin_req
def integracoes():
    if request.method == "POST":
        acao = request.form.get("acao")
        try:
            if acao == "webhook":
                url = request.url_root.replace("http://", "https://") + "api/kiwify/webhook"
                _, como = fontes.kiwify_conectar_webhook(url, env("KIWIFY_WEBHOOK_TOKEN"))
                flash(f"Webhook da Kiwify {como}: as vendas agora chegam na hora.")
            elif acao == "sync":
                n = sync.atualizar_tudo(forcar=True)
                flash(f"Atualizado. {n} aviso(s) novo(s).")
            elif acao == "tt_salvar":
                tt = store.get("tt_vivo", {}) or {}
                usuarios = tt.get("usuarios") or {}
                for q in PROJETOS:
                    v = (request.form.get(f"tt_{q}") or "").strip().lstrip("@").lower()
                    if v and not all(ch.isalnum() or ch in "._" for ch in v):
                        raise ValueError(f"@ do TikTok inválido em {PROJETOS[q]['nome']}.")
                    usuarios[q] = v
                tt["usuarios"] = usuarios
                store.put("tt_vivo", tt)
                leu, _, _ = sync.atualizar_tiktok(forcar=True)
                tt = store.get("tt_vivo", {}) or {}
                if tt.get("erro"):
                    flash(f"Contas do TikTok salvas, mas a leitura falhou: {tt['erro']}")
                else:
                    flash(f"Contas do TikTok salvas. {tt.get('videos', 0)} vídeo(s) dos últimos 30 dias lidos."
                          if leu else "Contas do TikTok salvas.")
            elif acao in ("ig_salvar", "ig_remover"):
                p = request.form.get("p")
                if p not in PROJETOS:
                    abort(400)
                ig = store.get("ig_vivo", {}) or {}
                ig.setdefault("contas", {})
                if acao == "ig_remover":
                    ig["contas"].pop(p, None)
                    store.put("ig_vivo", ig)
                    flash(f"Instagram desconectado de {PROJETOS[p]['nome']}.")
                else:
                    token = (request.form.get("token") or "").strip()
                    if not token:
                        raise ValueError("cole o token antes de salvar.")
                    vistas = fontes.ig_conta(token)
                    ja = {c.get("user") for q, c in ig["contas"].items() if q != p}
                    # token que enxerga varias contas: prefere a de @ parecido com o nome do perfil,
                    # depois a primeira que ainda nao esta ligada a outro perfil
                    def _so_letras(s):
                        import unicodedata
                        s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
                        return "".join(ch for ch in s if ch.isalnum())
                    alvo = _so_letras(PROJETOS[p]["nome"])
                    escolhida = next((x for x in vistas if alvo and (alvo in _so_letras(x["username"])
                                                                     or _so_letras(x["username"]) in alvo)), None) \
                        or next((x for x in vistas if x["username"] not in ja), vistas[0])
                    usuario = escolhida["username"]
                    outro = next((PROJETOS[q]["nome"] for q, c in ig["contas"].items()
                                  if q != p and c.get("user") == usuario), None)
                    # guarda o token que le a conta (no caso do Facebook, o token da Pagina ligada a ela)
                    ig["contas"][p] = {"token": escolhida.get("token") or token, "user": usuario, "ig_id": escolhida["id"],
                                       "tipo": fontes.ig_tipo(token), "intervalo": sync.IG_INICIAL,
                                       "conectado_em": sync.agora().isoformat(), "token_em": sync.agora().isoformat()}
                    store.put("ig_vivo", ig)
                    sync.atualizar_instagram(forcar=True)
                    flash(f"Instagram @{usuario} conectado a {PROJETOS[p]['nome']}."
                          + (f" Atenção: essa conta também está ligada a {outro}." if outro else ""))
        except Exception as e:
            flash(f"Erro: {e}")
        return redirect(url_for("integracoes"))
    status = {"redis": store.USANDO_REDIS, "kiwify": fontes.kiwify_ok(), "webhook_token": bool(env("KIWIFY_WEBHOOK_TOKEN")),
              "vapid": bool(env("VAPID_PRIVATE_KEY")), "cron": bool(env("CRON_SECRET")), "sync_token": bool(env("SYNC_TOKEN")),
              "buffer": {p: bool(env(PROJETOS[p]["buffer_env"])) for p in PROJETOS},
              "youtube": bool(env("YOUTUBE_API_KEY")), "yt": store.get("yt_vivo", {}) or {},
              "tiktok": fontes.tiktok_ok(),
              "tt": {k: v for k, v in (store.get("tt_vivo", {}) or {}).items() if k != "dados"},
              "tt_auto": {proj: u for u, proj in sync._tt_mapa({}).items()},
              "ig": {p: {k: v for k, v in c.items() if k != "token"}
                     for p, c in ((store.get("ig_vivo", {}) or {}).get("contas") or {}).items()}}
    def _sem_token(c):
        return {k: v for k, v in (c or {}).items() if k not in ("token", "access", "refresh", "sessao")}
    status["conn"] = {r: {p: _sem_token(c) for p, c in redes.conexoes(r).items()} for r in REDES}
    status["api_erros"] = {p: (store.get(f"api_posts:{p}", {}) or {}).get("erros") or {} for p in PROJETOS}
    status["api_lido"] = {p: (store.get(f"api_posts:{p}", {}) or {}).get("lido") or {} for p in PROJETOS}
    status["oauth"] = {"youtube": redes.google_ok(), "tiktok": redes.tiktok_ok(), "instagram": redes.meta_ok()}
    status["blob"] = redes.blob_ok()
    erros = {p: (store.get(f"posts:{p}", {}) or {}).get("erro") for p in PROJETOS}
    return render_template("integracoes.html", st=status, erros=erros, kst=store.get("kiwify_status", {}) or {},
                           diag=store.get("kiwify_diag", {}) or {}, sync_em=store.get("sync_em"),
                           now_iso=sync.agora().isoformat(), base=request.url_root.replace("http://", "https://"))


# ------------------------------------------------------------------ agendamento de videos (admin)
def _br_para_utc(texto):
    """'2026-12-20T18:30' (horario de Brasilia, do campo datetime-local) -> datetime UTC."""
    try:
        d = datetime.strptime((texto or "").strip(), "%Y-%m-%dT%H:%M")
    except ValueError:
        raise ValueError("data e hora inválidas.")
    return d.replace(tzinfo=TZ).astimezone(timezone.utc)


@app.route("/agendar", methods=["GET", "POST"])
@admin_req
def agendar():
    if request.method == "POST":
        try:
            quando = _br_para_utc(request.form.get("quando"))
            if quando < sync.agora() - timedelta(minutes=5):
                raise ValueError("o horário já passou. Para publicar agora, escolha o horário atual.")
            alvos = []
            for x in request.form.getlist("alvo"):
                p, _, f = x.partition("|")
                alvos.append((p, f))
            try:
                tamanho = int(request.form.get("video_tamanho") or 0)
            except ValueError:
                tamanho = 0
            video = {"url": (request.form.get("video_url") or "").strip(), "nome": (request.form.get("video_nome") or "")[:120],
                     "tamanho": tamanho or None}
            job = agenda.criar(g.uid, video, quando, request.form.get("titulo"), request.form.get("legenda"), alvos)
            flash(f"Agendado para {local(job['quando'])} em {len(alvos)} destino(s).")
        except Exception as e:
            flash(f"Erro: {e}")
        return redirect(url_for("agendar"))
    jobs = sorted(agenda.todos().values(), key=lambda j: j["quando"], reverse=True)
    proximos = [j for j in jobs if any(a["status"] not in agenda.FINAIS for a in j["alvos"])]
    feitos = [j for j in jobs if j not in proximos][:30]
    proximos.sort(key=lambda j: j["quando"])
    conn = {r: set(redes.conexoes(r)) for r in REDES}
    agora_br = sync.agora().astimezone(TZ) + timedelta(minutes=10)
    return render_template("agendar.html", proximos=proximos, feitos=feitos, conn=conn, FORMATOS=agenda.FORMATOS,
                           blob=redes.blob_ok(), padrao=agora_br.strftime("%Y-%m-%dT%H:%M"),
                           finais=agenda.FINAIS)


@app.route("/agendar/<jid>", methods=["POST"])
@admin_req
def agendar_acao(jid):
    acao, i = request.form.get("acao"), request.form.get("i", type=int)
    try:
        if acao == "cancelar":
            n = agenda.cancelar(jid, i)
            flash(f"{n} destino(s) cancelado(s).")
        elif acao == "agora":
            flash("Vai publicar no próximo ciclo (em até 1 min com o painel aberto)." if agenda.publicar_agora(jid)
                  else "Esse agendamento já está na hora.")
            agenda.processar(orcamento=25)
        elif acao == "repetir":
            flash("Vai tentar de novo." if agenda.tentar_de_novo(jid, i) else "Nada para repetir.")
            agenda.processar(orcamento=25)
    except Exception as e:
        flash(f"Erro: {e}")
    return redirect(url_for("agendar"))


@app.route("/api/blob/token", methods=["POST"])
@admin_req
def api_blob_token():
    """Token de 1 h para o navegador enviar o video direto ao Vercel Blob."""
    if request.headers.get("X-CSRF") != session.get("csrf"):
        abort(400)
    nome = (request.get_json(silent=True) or {}).get("nome") or "video.mp4"
    base = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in nome.rsplit("/", 1)[-1])[-80:] or "video.mp4"
    caminho = f"agenda/{sync.agora().strftime('%Y%m%d')}/{base}"
    try:
        return jsonify(token=redes.blob_token_cliente(caminho), pathname=caminho)
    except Exception as e:
        return jsonify(erro=str(e)), 400


@app.route("/api/cron/agenda")
def api_cron_agenda():
    """So a fila de agendamentos (leve). Para horario exato, chame a cada 5 min (cron-job.org)."""
    auth = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not (_bate("CRON_SECRET", auth) or _bate("CRON_SECRET", request.args.get("key"))):
        abort(401)
    return jsonify(mudou=agenda.processar())


# ------------------------------------------------------------------ conectar contas (OAuth)
def _retorno(rede):
    return request.url_root.replace("http://", "https://") + f"oauth/{rede}/retorno"


@app.route("/oauth/<rede>/iniciar")
@admin_req
def oauth_iniciar(rede):
    p = request.args.get("p")
    if rede not in ("youtube", "tiktok", "instagram") or (rede != "instagram" and p not in PROJETOS):
        abort(404)
    estado = secrets.token_urlsafe(24)
    session["oauth"] = {"s": estado, "rede": rede, "p": p}
    try:
        if rede == "youtube":
            if not redes.google_ok():
                raise ValueError("faltam GOOGLE_CLIENT_ID e GOOGLE_CLIENT_SECRET no Vercel.")
            return redirect(redes.google_url(_retorno(rede), estado))
        if rede == "tiktok":
            if not redes.tiktok_ok():
                raise ValueError("faltam TIKTOK_CLIENT_KEY e TIKTOK_CLIENT_SECRET no Vercel.")
            return redirect(redes.tt_url(_retorno(rede), estado))
        if not redes.meta_ok():
            raise ValueError("faltam META_APP_ID e META_APP_SECRET no Vercel.")
        return redirect(redes.meta_url(_retorno(rede), estado))
    except Exception as e:
        flash(f"Erro: {e}")
        return redirect(url_for("integracoes"))


@app.route("/oauth/<rede>/retorno")
@admin_req
def oauth_retorno(rede):
    ok = session.pop("oauth", None) or {}
    if not ok or ok.get("rede") != rede or not hmac.compare_digest(ok.get("s", ""), request.args.get("state", "")):
        flash("Erro: o retorno do login não confere (tente conectar de novo).")
        return redirect(url_for("integracoes"))
    if request.args.get("error"):
        flash(f"Erro: login cancelado ou recusado ({request.args.get('error_description') or request.args.get('error')}).")
        return redirect(url_for("integracoes"))
    code, p = request.args.get("code", ""), ok.get("p")
    try:
        if rede == "youtube":
            canal = redes.google_conectar(p, code, _retorno(rede))
            flash(f"YouTube “{canal}” conectado a {PROJETOS[p]['nome']}.")
        elif rede == "tiktok":
            nome = redes.tt_conectar(p, code, _retorno(rede))
            flash(f"TikTok {nome} conectado a {PROJETOS[p]['nome']}.")
        else:
            ligados, sobras = redes.meta_conectar(code, _retorno(rede))
            txt = ", ".join(f"@{u} → {PROJETOS[q]['nome']}" for q, u in ligados) or "nenhuma conta reconhecida"
            flash(f"Instagram conectado: {txt}." + (f" Sem perfil no app: {', '.join('@' + x for x in sobras)}." if sobras else ""))
        for q in ([p] if p else list(PROJETOS)):
            try:
                sync.atualizar_api(q, forcar=True)
            except Exception:
                logging.exception("primeira leitura")
    except Exception as e:
        flash(f"Erro ao conectar: {e}")
    return redirect(url_for("integracoes"))


@app.route("/integracoes/rede", methods=["POST"])
@admin_req
def integracoes_rede():
    rede, p = request.form.get("rede"), request.form.get("p")
    if rede not in REDES or p not in PROJETOS:
        abort(400)
    if request.form.get("acao") == "desconectar":
        redes.desconectar(rede, p)
        flash(f"{REDE_NOME[rede]} desconectado de {PROJETOS[p]['nome']}.")
    elif request.form.get("acao") == "token":
        try:
            token = (request.form.get("token") or "").strip()
            if not token:
                raise ValueError("cole o token.")
            contas_ig = fontes.ig_conta(token)
            esc = next((c for c in contas_ig if redes.perfil_do_arroba(c.get("username")) == p), None) or contas_ig[0]
            ig = store.get("ig_vivo", {}) or {}
            ig.setdefault("contas", {})[p] = {"token": esc.get("token") or token, "user": esc.get("username"),
                                              "ig_id": esc.get("id"), "tipo": fontes.ig_tipo(token),
                                              "conectado_em": sync.agora().isoformat(),
                                              "token_em": sync.agora().isoformat()}
            store.put("ig_vivo", ig)
            sync.atualizar_api(p, forcar=True)
            flash(f"Instagram @{esc.get('username')} conectado a {PROJETOS[p]['nome']}.")
        except Exception as e:
            flash(f"Erro: {e}")
    return redirect(url_for("integracoes"))


@app.errorhandler(403)
@app.errorhandler(404)
def erro(e):
    return render_template("erro.html", e=e), e.code


# ------------------------------------------------------------------ API
@app.route("/api/atualizar", methods=["POST"])
@login_req
def api_atualizar():
    if request.headers.get("X-CSRF") != session.get("csrf"):
        abort(400)
    forcar = request.args.get("forcar") == "1"
    p = request.args.get("p")
    if p:
        checar(p)
    if forcar and not p and g.u["papel"] != "admin":
        abort(403)
    n, versao, intervalo = sync.ciclo(so=p if forcar else None, forcar=forcar)
    return jsonify(mudou=forcar or versao != request.args.get("v"), versao=versao, intervalo=intervalo, avisos=n)


@app.route("/api/eventos")
@login_req
def api_eventos():
    depois = request.args.get("depois", type=int, default=0)
    ev = eventos_de(contas.visiveis(g.u), 50)
    return jsonify(ultimo=ev[0]["id"] if ev else 0, novos=[e for e in reversed(ev) if e["id"] > depois][-10:])


@app.route("/api/push", methods=["POST", "DELETE"])
@login_req
def api_push():
    if request.headers.get("X-CSRF") != session.get("csrf"):
        abort(400)
    sub = request.get_json(silent=True) or {}
    if request.method == "DELETE":
        push.desinscrever(g.uid, sub.get("endpoint"))
        return jsonify(ok=True)
    if not sub.get("endpoint", "").startswith("https://"):
        abort(400)
    if not store.USANDO_REDIS and os.environ.get("VERCEL"):
        return jsonify(ok=False, erro="O banco Redis (Upstash) não está conectado ao projeto no Vercel. Conecte em Storage e faça Redeploy."), 503
    try:
        push.inscrever(g.uid, sub)
    except Exception as e:
        return jsonify(ok=False, erro=f"Falha ao salvar a inscrição: {type(e).__name__}: {str(e)[:150]}"), 500
    n, erros = push.enviar_teste(g.uid)
    return jsonify(ok=True, enviados=n, erros=erros, redis=store.USANDO_REDIS)


@app.route("/api/push/teste", methods=["POST"])
@login_req
def api_push_teste():
    """Espera alguns segundos (para voce fechar o app) e manda uma notificacao de teste."""
    if request.headers.get("X-CSRF") != session.get("csrf"):
        abort(400)
    time.sleep(min(request.args.get("espera", 10, type=int), 20))
    n, erros = push.enviar_teste(g.uid)
    return jsonify(ok=bool(n), enviados=n, erros=erros)


@app.route("/api/cron")
def api_cron():
    auth = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not (_bate("CRON_SECRET", auth) or _bate("CRON_SECRET", request.args.get("key"))):
        abort(401)
    return jsonify(avisos=sync.atualizar_tudo(forcar=True))


@app.route("/api/tiktok/webhook", methods=["GET", "POST", "HEAD", "OPTIONS"])
def api_tiktok_webhook():
    """Callback de Webhooks do TikTok for Developers: sempre responde 200 (teste de HTTPS)."""
    if request.method != "POST":
        return jsonify(ok=True)
    corpo = request.get_data()
    # assinatura (opcional): header TikTok-Signature = t=<ts>,s=HMAC-SHA256(client_secret, "<ts>.<corpo>")
    valida = None
    segredo = env("TIKTOK_CLIENT_SECRET")
    cab_ass = request.headers.get("TikTok-Signature", "")
    if segredo and cab_ass:
        try:
            partes = dict(p.split("=", 1) for p in cab_ass.split(","))
            esp = hmac.new(segredo.encode(), (partes.get("t", "") + "." + corpo.decode("utf-8", "replace")).encode(),
                           hashlib.sha256).hexdigest()
            valida = hmac.compare_digest(esp, partes.get("s", ""))
        except Exception:
            valida = False
    try:
        evento = json.loads(corpo or b"{}")
    except Exception:
        evento = {"bruto": corpo[:500].decode("utf-8", "replace")}
    if valida is not False:
        try:
            lista = store.get("tt_webhooks", []) or []
            lista.append({"em": datetime.now(timezone.utc).isoformat(), "evento": evento, "assinatura_ok": valida})
            store.put("tt_webhooks", lista[-30:])
        except Exception:
            logging.exception("tiktok webhook")
    return jsonify(ok=True)


@app.route("/api/kiwify/webhook", methods=["POST"])
def api_webhook():
    corpo = request.get_data()
    token = env("KIWIFY_WEBHOOK_TOKEN")
    assinatura = request.args.get("signature", "")
    esperado = hmac.new(token.encode(), corpo, hashlib.sha1).hexdigest()
    if not token or not hmac.compare_digest(esperado, assinatura):
        abort(401)
    try:
        sync.receber_webhook(json.loads(corpo or b"{}"))
    except Exception:
        logging.exception("webhook")
    return jsonify(ok=True)


@app.route("/api/insights", methods=["POST"])
def api_insights():
    if not _bate("SYNC_TOKEN", request.headers.get("Authorization", "").removeprefix("Bearer ").strip()):
        abort(401)
    j = request.get_json(silent=True) or {}
    p = j.get("projeto")
    if p not in PROJETOS or not j.get("markdown"):
        abort(400)
    store.put(f"insights:{p}", {"semana": j.get("semana"), "md": j["markdown"][:60000], "em": sync.agora().isoformat()})
    return jsonify(ok=True)


@app.route("/api/analise", methods=["POST"])
def api_analise():
    """Recebe do PC (postflow publicar-insights) gancho/desenvolvimento/fechamento e duracao de cada video."""
    if not _bate("SYNC_TOKEN", request.headers.get("Authorization", "").removeprefix("Bearer ").strip()):
        abort(401)
    j = request.get_json(silent=True) or {}
    p = j.get("projeto")
    if p not in PROJETOS or not isinstance(j.get("videos"), list):
        abort(400)
    cur = store.get(f"analise:{p}", {}) or {}
    vids = cur.get("videos", {})
    for v in j["videos"][:200]:
        rec = {"dia": str(v.get("dia") or "")[:20], "duracao_s": v.get("duracao_s") if isinstance(v.get("duracao_s"), (int, float)) else None,
               "gancho": str(v.get("gancho") or "")[:1500], "desenvolvimento": str(v.get("desenvolvimento") or "")[:4000],
               "fechamento": str(v.get("fechamento") or "")[:1500], "palavras": [str(x)[:40] for x in (v.get("palavras") or [])[:15]]}
        for pid in (v.get("post_ids") or [])[:10]:
            vids[str(pid)] = rec
    store.put(f"analise:{p}", {"videos": vids, "em": sync.agora().isoformat()})
    return jsonify(ok=True, videos=len(vids))


@app.route("/manifest.webmanifest")
def manifest():
    m = {"name": APP_NOME, "short_name": "Auditoria", "start_url": "/", "scope": "/", "display": "standalone",
         "background_color": "#12162a", "theme_color": "#12162a", "lang": "pt-BR",
         "description": "Analytics, vendas e insights dos 5 perfis da Fábrica de Reels IA.",
         "icons": [{"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
                   {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
                   {"src": "/icons/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]}
    r = app.response_class(json.dumps(m, ensure_ascii=False), mimetype="application/manifest+json")
    return r


@app.template_filter("md")
def md_filter(texto):
    from .md import md_html
    return md_html(texto or "")
