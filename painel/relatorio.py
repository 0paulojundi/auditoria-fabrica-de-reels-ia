"""Relatorio semanal: toda segunda, as 8h (Brasilia), junta os numeros de cada video (Buffer para Instagram e
TikTok, API para o YouTube), calcula o ganho da semana e escreve um resumo com a analise.
O admin exporta o relatorio em Markdown (Relatorios/Relatorio dia DD-MM - DD-MM.md)."""
import io
import zipfile
from datetime import datetime, time as hora, timedelta

from . import store, sync
from .config import PROJETOS, REDE_NOME, REDES, TZ

HORA = 8           # segunda-feira, 8h no fuso do app
GUARDAR = 26       # semanas guardadas
METRICAS = ("views", "alcance", "curtidas", "comentarios", "compart", "salvos", "eng", "media", "tempo")


def fmt(v, casas=0):
    if v is None or v == "":
        return "–"
    if casas or (isinstance(v, float) and not v.is_integer()):
        return f"{v:,.{casas or 1}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{int(v):,}".replace(",", ".")


def brl(centavos):
    return "R$ " + fmt((centavos or 0) / 100, 2)


def dm(d):
    return f"{d.day:02d}/{d.month:02d}"


# ------------------------------------------------------------------ semana
def semana_atual(agora=None):
    """Ultima semana fechada (segunda a domingo) cujo relatorio ja esta disponivel (segunda 8h)."""
    loc = (agora or sync.agora()).astimezone(TZ)
    seg = loc.date() - timedelta(days=loc.weekday())
    if loc < datetime.combine(seg, hora(HORA), tzinfo=TZ):
        seg -= timedelta(days=7)
    ini = seg - timedelta(days=7)
    return ini, ini + timedelta(days=6)


def chave(ini):
    return ini.isoformat()


def nome_arquivo(ini, fim):
    """Ex.: Relatorio dia 01-12 - 07-12 (a barra nao vale em nome de arquivo)."""
    return f"Relatório dia {ini.day:02d}-{ini.month:02d} - {fim.day:02d}-{fim.month:02d}"


def garantir(montar, forcar=False):
    """Gera (uma vez) o relatorio da ultima semana fechada. `montar(ini, fim)` devolve os dados."""
    ini, fim = semana_atual()
    k = chave(ini)
    rels = store.get("relatorios", {}) or {}
    if k in rels and not forcar:
        return k
    if not store.trava("relatorio", 120):
        return k if k in rels else None
    try:
        rels = store.get("relatorios", {}) or {}
        if k in rels and not forcar:
            return k
        rels[k] = montar(ini, fim)
        for velho in sorted(rels)[:-GUARDAR]:
            del rels[velho]
        store.put("relatorios", rels)
    finally:
        store.soltar("relatorio")
    return k


# ------------------------------------------------------------------ dados (montados em web.py)
def pega(rs_redes, r, k, per):
    try:
        return rs_redes[r][k][per]
    except (KeyError, TypeError):
        return 0


def projeto_dados(p, d, rs, vendas_sem, ini, fim, insight):
    """Resume um perfil: totais por rede, ganho dos ultimos 7 dias, vendas da semana e cada video."""
    redes = {}
    for r in REDES:
        t = d["tot"][r]
        redes[r] = {"posts": d["cont"].get("sent_" + r, 0),
                    **{k: t.get(k) for k in ("views", "alcance", "curtidas", "comentarios", "compart", "salvos", "eng", "tempo")},
                    "views_sem": pega(rs["redes"], r, "views", "semana"), "curtidas_sem": pega(rs["redes"], r, "curtidas", "semana"),
                    "views_ontem": pega(rs["redes"], r, "views", "ontem")}
    videos = []
    for v in d["videos"]:
        if not v.get("publicado"):
            continue
        q = v.get("quando")
        dia = q.astimezone(TZ).date() if q else None
        reds = {}
        for r, i in v["redes"].items():
            if i.get("status") != "sent":
                continue
            m = i.get("m") or {}
            reds[r] = {k: m.get(k) for k in METRICAS}
            reds[r]["aguardando"] = bool(i.get("aguardando"))
            reds[r]["link"] = i.get("link") or ""
        videos.append({"n": v["n"], "titulo": v["titulo"], "dia": dia.isoformat() if dia else None,
                       "nova": bool(dia and ini <= dia <= fim), "redes": reds})
    return {"p": p, "nome": PROJETOS[p]["nome"], "cupom": PROJETOS[p]["cupom"], "redes": redes, "videos": videos,
            "vendas": vendas_sem, "insight": ((insight or {}).get("md") or "")[:6000]}


def vendas_da_semana(lista, p, ini, fim):
    qtd = bruto = 0
    for v in lista:
        if v.get("proj") != p or v.get("status") not in sync.VENDIDO or not v.get("quando"):
            continue
        if ini <= v["quando"].astimezone(TZ).date() <= fim:
            qtd += 1
            bruto += v.get("bruto") or 0
    return {"qtd": qtd, "bruto": bruto}


# ------------------------------------------------------------------ analise
def _soma(proj, campo):
    return sum((proj["redes"][r].get(campo) or 0) for r in REDES)


def _eng(redes_dict):
    """Engajamento = (curtidas + comentarios + compartilhamentos) / views."""
    v = sum((x.get("views") or 0) for x in redes_dict)
    if not v:
        return None
    return 100 * sum((x.get("curtidas") or 0) + (x.get("comentarios") or 0) + (x.get("compart") or 0) for x in redes_dict) / v


def analise(projs, ini, fim):
    """Texto do resumo final, so com regras simples sobre os numeros (nada inventado)."""
    L = []
    if not projs:
        return ["Nenhum perfil para analisar."]
    views_sem = sum(_soma(p, "views_sem") for p in projs)
    curt_sem = sum(_soma(p, "curtidas_sem") for p in projs)
    novos = sum(1 for p in projs for v in p["videos"] if v["nova"])
    qtd = sum(p["vendas"]["qtd"] for p in projs)
    bruto = sum(p["vendas"]["bruto"] for p in projs)
    L.append(f"Na semana de {dm(ini)} a {dm(fim)}, os {len(projs)} perfil(is) somaram **{fmt(views_sem)} views** e "
             f"**{fmt(curt_sem)} curtidas** (ganho dos últimos 7 dias), com **{novos} vídeo(s) novo(s)** "
             f"e **{qtd} venda(s) pelos cupons ({brl(bruto)})**.")
    # redes
    por_rede = []
    for r in REDES:
        vs = sum(p["redes"][r].get("views_sem") or 0 for p in projs)
        eng = _eng([p["redes"][r] for p in projs])
        por_rede.append((r, vs, eng))
    if any(x[1] for x in por_rede):
        r, vs, _ = max(por_rede, key=lambda x: x[1])
        L.append(f"**Rede que mais entregou:** {REDE_NOME[r]}, com {fmt(vs)} views na semana ({round(100 * vs / views_sem) if views_sem else 0}% do total).")
    com_eng = [x for x in por_rede if x[2] is not None]
    if len(com_eng) > 1:
        melhor, pior = max(com_eng, key=lambda x: x[2]), min(com_eng, key=lambda x: x[2])
        L.append(f"**Engajamento:** melhor em {REDE_NOME[melhor[0]]} ({fmt(melhor[2], 1)}%) e menor em "
                 f"{REDE_NOME[pior[0]]} ({fmt(pior[2], 1)}%). Vale revisar gancho e chamada final na rede de menor engajamento.")
    # perfis
    if len(projs) > 1 and views_sem:
        lider = max(projs, key=lambda p: _soma(p, "views_sem"))
        L.append(f"**Perfil que mais cresceu:** {lider['nome']} ({fmt(_soma(lider, 'views_sem'))} views na semana).")
    sem_video = [p["nome"] for p in projs if not any(v["nova"] for v in p["videos"])]
    if sem_video:
        L.append("**Sem vídeo novo na semana:** " + ", ".join(sem_video) + ". Sem postar, o alcance depende só dos vídeos antigos.")
    sem_venda = [p["nome"] for p in projs if not p["vendas"]["qtd"]]
    if sem_venda and len(sem_venda) < len(projs):
        L.append("**Sem vendas pelo cupom:** " + ", ".join(sem_venda) + ".")
    elif sem_venda:
        L.append("Nenhum perfil vendeu pelo cupom na semana: confira se o link/cupom está na bio e na legenda.")
    # videos
    todos = []
    for p in projs:
        for v in p["videos"]:
            tv = sum((x.get("views") or 0) for x in v["redes"].values())
            todos.append((tv, p["nome"], v))
    todos.sort(key=lambda x: -x[0])
    if todos and todos[0][0]:
        L.append("**Vídeos com mais views (total, todas as redes):** " + "; ".join(
            f"#{v['n']} {v['titulo']} ({nome}, {fmt(tv)})" for tv, nome, v in todos[:3] if tv) + ".")
    antigos = [x for x in todos if x[2]["dia"] and x[2]["dia"] <= (fim - timedelta(days=3)).isoformat()]
    if len(antigos) >= 6:
        fracos = [x for x in antigos[-3:] if x[0] < 0.25 * (sum(a[0] for a in antigos) / len(antigos))]
        if fracos:
            L.append("**Vídeos abaixo de 25% da média** (postados há mais de 3 dias): " + "; ".join(
                f"#{v['n']} {v['titulo']} ({nome}, {fmt(tv)})" for tv, nome, v in fracos) + ". Reveja tema e abertura deles.")
    pend = sum(1 for p in projs for v in p["videos"] for r, x in v["redes"].items()
               if r != "youtube" and not (x.get("views") or 0))
    if pend:
        L.append(f"**Atenção:** {pend} post(s) de Instagram/TikTok ainda sem views medidas pela Buffer (ela mede 1x por dia); "
                 "esses números entram no próximo relatório.")
    return L


# ------------------------------------------------------------------ markdown
def md(rel, permitidos=None):
    """Relatorio em Markdown. `permitidos`: perfis que o leitor pode ver (None = todos)."""
    ini, fim = datetime.fromisoformat(rel["ini"]).date(), datetime.fromisoformat(rel["fim"]).date()
    projs = [p for p in rel["projetos"] if permitidos is None or p["p"] in permitidos]
    gerado = datetime.fromisoformat(rel["gerado_em"]).astimezone(TZ)
    o = [f"# Relatório semanal · {dm(ini)} a {dm(fim)}/{fim.year}", "",
         f"Gerado em {gerado.strftime('%d/%m/%Y %H:%M')} (Brasília). Fontes: Buffer (Instagram e TikTok) e API do YouTube; "
         "vendas pelos cupons (Kiwify).", "",
         "## Visão geral dos perfis", "",
         "| Perfil | Vídeos novos | Views (7 dias) | Curtidas (7 dias) | Views (total) | Curtidas (total) | Vendas | Faturamento |",
         "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for p in projs:
        o.append(f"| {p['nome']} ({p['cupom']}) | {sum(1 for v in p['videos'] if v['nova'])} | {fmt(_soma(p, 'views_sem'))} | "
                 f"{fmt(_soma(p, 'curtidas_sem'))} | {fmt(_soma(p, 'views'))} | {fmt(_soma(p, 'curtidas'))} | "
                 f"{p['vendas']['qtd']} | {brl(p['vendas']['bruto'])} |")
    o += ["", "## Por rede (todos os perfis)", "",
          "| Rede | Posts | Views (7 dias) | Curtidas (7 dias) | Views (total) | Curtidas (total) | Comentários | Compart. | Engaj. % |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in REDES:
        rr = [p["redes"][r] for p in projs]
        e = _eng(rr)
        o.append(f"| {REDE_NOME[r]} | {sum(x['posts'] for x in rr)} | {fmt(sum(x['views_sem'] or 0 for x in rr))} | "
                 f"{fmt(sum(x['curtidas_sem'] or 0 for x in rr))} | {fmt(sum(x['views'] or 0 for x in rr))} | "
                 f"{fmt(sum(x['curtidas'] or 0 for x in rr))} | {fmt(sum(x['comentarios'] or 0 for x in rr))} | "
                 f"{fmt(sum(x['compart'] or 0 for x in rr))} | {fmt(e, 1) if e is not None else '–'} |")
    for p in projs:
        o += ["", f"## {p['nome']} ({p['cupom']})", "",
              f"Vendas na semana: **{p['vendas']['qtd']}** ({brl(p['vendas']['bruto'])}).", "",
              "| Rede | Posts | Views (7 dias) | Curtidas (7 dias) | Views (total) | Alcance | Curtidas (total) | Comentários | Compart. | Salvos | Engaj. % |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for r in REDES:
            x = p["redes"][r]
            o.append(f"| {REDE_NOME[r]} | {x['posts']} | {fmt(x['views_sem'])} | {fmt(x['curtidas_sem'])} | {fmt(x['views'])} | "
                     f"{fmt(x['alcance'])} | {fmt(x['curtidas'])} | {fmt(x['comentarios'])} | {fmt(x['compart'])} | "
                     f"{fmt(x['salvos'])} | {fmt(x['eng'], 1) if x['eng'] is not None else '–'} |")
        o += ["", "### Insights de cada vídeo", "",
              "| # | Vídeo | Rede | Views | Alcance | Curtidas | Coment. | Compart. | Salvos | Engaj. % | Assistido médio (s) | Assistido total (min) |",
              "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        if not p["videos"]:
            o.append("| – | Nenhum vídeo publicado ainda | – | – | – | – | – | – | – | – | – | – |")
        for v in p["videos"]:
            marca = " ★ novo" if v["nova"] else ""
            for r in REDES:
                x = v["redes"].get(r)
                if not x:
                    continue
                aguard = " (aguardando Buffer)" if x.get("aguardando") else ""
                o.append(f"| {v['n']} | {v['titulo']}{marca} | {REDE_NOME[r]}{aguard} | {fmt(x['views'])} | {fmt(x['alcance'])} | "
                         f"{fmt(x['curtidas'])} | {fmt(x['comentarios'])} | {fmt(x['compart'])} | {fmt(x['salvos'])} | "
                         f"{fmt(x['eng'], 1) if x['eng'] is not None else '–'} | "
                         f"{fmt(x['media'], 1) if x['media'] is not None else '–'} | {fmt(x['tempo'], 1) if x['tempo'] is not None else '–'} |")
                marca = ""
        if p.get("insight"):
            o += ["", "### Insights da revisão semanal", ""] + p["insight"].splitlines()
    o += ["", "## Resumo e análise final", ""] + [f"- {t}" for t in analise(projs, ini, fim)]
    o += ["", "*Notas: \"7 dias\" é o ganho dos últimos 7 dias (diferença entre o total atual e o retrato guardado). "
          "Instagram e TikTok vêm da Buffer, que mede 1x por dia; o YouTube vem direto da API. "
          "Métricas que a rede não entrega aparecem como –.*", ""]
    return "\n".join(o)


def zip_bytes(nome, texto):
    """ZIP com a pasta Relatorios/ e o arquivo dentro."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"Relatórios/{nome}.md", texto.encode("utf-8"))
    return b.getvalue()
