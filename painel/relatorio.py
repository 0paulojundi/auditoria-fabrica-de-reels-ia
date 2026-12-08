"""Relatorio semanal, gerado SO quando o admin aperta o botao.

Janela: da segunda anterior 23h01 ate a segunda 23h00 (Brasilia). Os numeros vem da "foto" congelada na segunda 23h00
(ver sync._foto_semanal): o que mudar depois das 23h00 fica para a semana seguinte. A semana e comparada com a foto da
segunda anterior. Antes de gravar, o relatorio e montado 3 vezes e conferido (3 passagens iguais + checagens
independentes); se alguma falhar, nada e gerado.
O admin exporta em Markdown (Relatorios/Relatorio dia DD-MM - DD-MM.md)."""
import io
import json
import statistics
import zipfile
from datetime import datetime, time as hora, timedelta

from . import store, sync
from .config import PROJETOS, REDE_NOME, REDES, TZ
from .metricas import SOMA, do_post

GUARDAR = 26       # semanas guardadas
METRICAS = ("views", "alcance", "curtidas", "comentarios", "compart", "salvos", "eng", "media", "tempo")
SOMAVEIS = ("views", "alcance", "curtidas", "comentarios", "compart", "salvos")


class Falha(RuntimeError):
    pass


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


# ------------------------------------------------------------------ janela
def janela(agora=None):
    """(inicio, fim) da ultima semana fechada: segunda anterior 23h00 ate segunda 23h00. Leituras de 23h01 em diante
    pertencem a semana seguinte."""
    loc = (agora or sync.agora()).astimezone(TZ)
    seg = loc.date() - timedelta(days=loc.weekday())
    fim = datetime.combine(seg, hora(sync.CORTE_H), tzinfo=TZ)
    if loc < fim:
        fim -= timedelta(days=7)
    return fim - timedelta(days=7), fim


def chave(ini):
    return ini.astimezone(TZ).date().isoformat()


def nome_arquivo(ini, fim):
    """Ex.: Relatorio dia 30-11 - 07-12 (a barra nao vale em nome de arquivo)."""
    ini, fim = ini.astimezone(TZ), fim.astimezone(TZ)
    return f"Relatório dia {ini.day:02d}-{ini.month:02d} - {fim.day:02d}-{fim.month:02d}"


def rotulo(rel):
    ini, fim = datetime.fromisoformat(rel["ini"]).astimezone(TZ), datetime.fromisoformat(rel["fim"]).astimezone(TZ)
    return f"{dm(ini)} a {dm(fim)}"


# ------------------------------------------------------------------ construcao dos dados
def _foto_ou_atual(fim):
    """Foto congelada no corte; sem ela (recurso novo), usa os numeros de agora e avisa no relatorio."""
    foto = store.get(sync.chave_foto(fim))
    if foto:
        return foto, False
    return {"corte": fim.isoformat(), "em": sync.agora().isoformat(),
            "posts": {p: (store.get(f"posts:{p}", {}) or {}).get("posts", {}) for p in PROJETOS},
            "yt": (store.get("yt_vivo", {}) or {}).get("dados") or {}, "ig": sync.ig_dados(), "tt": sync.tt_dados()}, True


def _soma_redes(tot, r):
    t = tot.get(r) or {}
    return {k: (t.get(k) or 0) for k in SOMAVEIS}


def _base_historico(p, r, ini):
    """Sem foto da semana anterior: ultimo retrato diario guardado ate o dia do corte anterior (aproximado)."""
    hp = (store.get("historico", {}) or {}).get(p) or {}
    dia = ini.astimezone(TZ).date().isoformat()
    ks = [k for k in sorted(hp) if k <= dia]
    return (hp[ks[-1]].get(r) or {}) if ks else None


def _diagnostico(titulo, v, mediana, dur):
    """Leitura do video so com regras sobre os numeros (nada inventado)."""
    L = []
    redes = v["redes"]
    total = sum((x.get("views") or 0) for x in redes.values())
    if mediana and total:
        razao = total / mediana
        if razao >= 1.3:
            L.append(f"Desempenho: {fmt(total)} views no total, {round(100 * razao)}% da mediana do perfil — acima do normal.")
        elif razao <= 0.7:
            L.append(f"Desempenho: {fmt(total)} views no total, {round(100 * razao)}% da mediana do perfil — abaixo do normal.")
        else:
            L.append(f"Desempenho: {fmt(total)} views no total, na faixa normal do perfil (mediana {fmt(mediana)}).")
    elif total:
        L.append(f"Desempenho: {fmt(total)} views no total (ainda sem outros vídeos para comparar).")
    com_views = {r: x for r, x in redes.items() if x.get("views")}
    if len(com_views) > 1:
        melhor = max(com_views, key=lambda r: com_views[r]["views"])
        pior = min(com_views, key=lambda r: com_views[r]["views"])
        L.append(f"Redes: melhor em {REDE_NOME[melhor]} ({fmt(com_views[melhor]['views'])}), "
                 f"menor em {REDE_NOME[pior]} ({fmt(com_views[pior]['views'])}).")
    for r in REDES:
        x = redes.get(r)
        if not x:
            continue
        nome = REDE_NOME[r]
        views = x.get("views") or 0
        if x.get("aguardando") or (r != "youtube" and not views):
            L.append(f"{nome}: ainda sem medição da Buffer (ela mede 1x por dia).")
            continue
        media = x.get("media")
        if media:
            if media < 3:
                L.append(f"{nome} · Gancho: assistido médio de {fmt(media, 1)} s, abaixo dos 3 s iniciais — a maioria sai durante a abertura.")
            else:
                L.append(f"{nome} · Gancho: assistido médio de {fmt(media, 1)} s, passou dos 3 s iniciais — a abertura segurou.")
            if dur:
                pct = min(100, 100 * media / dur)
                if pct < 40:
                    L.append(f"{nome} · Desenvolvimento/fechamento: retenção de {round(pct)}% do vídeo ({fmt(media, 1)} de {fmt(dur, 1)} s) — o público abandona no desenvolvimento e quase não vê o fechamento.")
                elif pct < 75:
                    L.append(f"{nome} · Desenvolvimento/fechamento: retenção de {round(pct)}% ({fmt(media, 1)} de {fmt(dur, 1)} s) — parte do público chega ao fechamento.")
                else:
                    L.append(f"{nome} · Desenvolvimento/fechamento: retenção de {round(pct)}% ({fmt(media, 1)} de {fmt(dur, 1)} s) — a maioria chega ao fechamento e vê a chamada final.")
            else:
                L.append(f"{nome} · Retenção em %: duração do vídeo desconhecida (envie a análise com postflow coletar + publicar-insights).")
        elif r == "youtube":
            L.append("YouTube · Retenção: a API pública não entrega tempo assistido (só views, curtidas e comentários).")
        if views:
            eng = 100 * ((x.get("curtidas") or 0) + (x.get("comentarios") or 0) + (x.get("compart") or 0)) / views
            L.append(f"{nome} · Engajamento: {fmt(eng, 1)}% (curtidas, comentários e compartilhamentos sobre views).")
            if (x.get("compart") or 0) / views >= 0.01:
                L.append(f"{nome} · Compartilhamento forte: {fmt(100 * x['compart'] / views, 1)}% das views viraram compartilhamentos.")
            if (x.get("salvos") or 0) / views >= 0.02:
                L.append(f"{nome} · Muito salvo: {fmt(100 * x['salvos'] / views, 1)}% das views salvaram o vídeo.")
    return L


def _construir(web, ini, fim, vendas):
    """Monta os dados do relatorio a partir da foto de `fim` (e da foto de `ini`, se existir)."""
    store._memo.clear()   # cada passagem le o banco de novo
    foto, sem_foto = _foto_ou_atual(fim)
    ant = store.get(sync.chave_foto(ini))
    ref = sync.iso(foto.get("em"))
    ref_ant = sync.iso(ant.get("em")) if ant else None
    projs = []
    for p in PROJETOS:
        d = web.dados_projeto(p, fonte=foto, ref=ref)
        da = web.dados_projeto(p, fonte=ant, ref=ref_ant) if ant else None
        ant_por_pid = {}
        if da:
            for v in da["videos"]:
                for r, x in v["redes"].items():
                    ant_por_pid[x["pid"]] = x["m"]
        redes = {}
        for r in REDES:
            t = d["tot"][r]
            agora_t = _soma_redes(d["tot"], r)
            if da:
                base, aprox = _soma_redes(da["tot"], r), False
            else:
                b = _base_historico(p, r, ini)
                base, aprox = {k: ((b or {}).get(k) or 0) for k in SOMAVEIS}, True   # sem retrato antigo: conta tudo o que foi medido
            redes[r] = {"posts": d["cont"].get("sent_" + r, 0), **agora_t, "eng": t.get("eng"), "tempo": t.get("tempo"),
                        "views_sem": max(0, agora_t["views"] - base["views"]) if base else None,
                        "curtidas_sem": max(0, agora_t["curtidas"] - base["curtidas"]) if base else None,
                        "base_aprox": aprox}
        analise = ((store.get(f"analise:{p}", {}) or {}).get("videos")) or {}
        todos_views = [sum((x["m"].get("views") or 0) for x in v["redes"].values() if x.get("status") == "sent")
                       for v in d["videos"] if v.get("publicado")]
        mediana = statistics.median(todos_views) if len(todos_views) >= 3 else None
        videos = []
        for v in d["videos"]:
            if not v.get("publicado"):
                continue
            q = v.get("quando")
            nova = bool(q and ini < q.astimezone(TZ) <= fim)
            reds = {}
            for r, x in v["redes"].items():
                if x.get("status") != "sent":
                    continue
                m = x["m"]
                prev = ant_por_pid.get(x["pid"])
                if prev is not None:
                    g_v, g_c = max(0, (m.get("views") or 0) - (prev.get("views") or 0)), max(0, (m.get("curtidas") or 0) - (prev.get("curtidas") or 0))
                elif nova:
                    g_v, g_c = m.get("views") or 0, m.get("curtidas") or 0
                else:
                    g_v = g_c = None
                reds[r] = {**{k: m.get(k) for k in METRICAS}, "ganho_views": g_v, "ganho_curtidas": g_c,
                           "aguardando": bool(x.get("aguardando")), "link": x.get("link") or "", "pid": x["pid"]}
            if not reds:
                continue
            est = next((analise[i] for i in v.get("ids", []) if i in analise), None)
            vid = {"n": v["n"], "titulo": v["titulo"], "dia": q.astimezone(TZ).isoformat() if q else None, "nova": nova,
                   "ids": sorted(v.get("ids", [])), "redes": reds, "estrutura": est}
            vid["insights"] = _diagnostico(v["titulo"], vid, mediana, (est or {}).get("duracao_s"))
            videos.append(vid)
        stories = []
        for s in d["stories"]:
            q = s["quando"]
            if q and ini < q.astimezone(TZ) <= fim:
                stories.append({"rede": s["rede"], "quando": q.astimezone(TZ).isoformat(), "link": s.get("link") or "",
                                "metricas": s["metricas"]})
        vendas_p = [v for v in vendas if v.get("proj") == p and v.get("status") in sync.VENDIDO and v.get("quando")
                    and ini < v["quando"].astimezone(TZ) <= fim]
        ins = store.get(f"insights:{p}") or {}
        projs.append({"p": p, "nome": PROJETOS[p]["nome"], "cupom": PROJETOS[p]["cupom"], "redes": redes, "videos": videos,
                      "stories": stories, "mediana_views": mediana,
                      "vendas": {"qtd": len(vendas_p), "bruto": sum(v.get("bruto") or 0 for v in vendas_p)},
                      "insight": (ins.get("md") or "")[:6000], "insight_semana": ins.get("semana")})
    hist = store.get("historico", {}) or {}
    dias = sorted({d for h in hist.values() for d in (h or {})})
    return {"ini": ini.isoformat(), "fim": fim.isoformat(), "projetos": projs, "desde": dias[0] if dias else None,
            "foto": {"em": foto.get("em"), "sem_foto": sem_foto, "anterior_em": ant.get("em") if ant else None}}


def _canon(rel):
    return json.dumps(rel, sort_keys=True, ensure_ascii=False, default=str)


def _checagens(rel, web):
    """Conferencias independentes: recalcula os totais direto dos posts da foto e confere regras do relatorio."""
    ini, fim = datetime.fromisoformat(rel["ini"]), datetime.fromisoformat(rel["fim"])
    foto, _ = _foto_ou_atual(fim)
    out = []

    def ok(nome, cond, detalhe=""):
        out.append((nome, bool(cond), detalhe))

    ok("Janela de 7 dias (segunda 23h00 a segunda 23h00)", fim - ini == timedelta(days=7) and fim.astimezone(TZ).weekday() == 0
       and fim.astimezone(TZ).hour == sync.CORTE_H and fim.astimezone(TZ).minute == 0)
    em = sync.iso(foto.get("em"))
    ok("Dados lidos até o corte (nenhuma leitura depois das 23h00)", rel["foto"]["sem_foto"] or (em and em <= fim), str(em))
    erros = []
    stories_ids = set()
    for pr in rel["projetos"]:
        p = pr["p"]
        posts = (foto.get("posts") or {}).get(p, {}) or {}
        yt, ig, tt = foto.get("yt") or {}, foto.get("ig") or {}, foto.get("tt") or {}
        soma = {r: {k: 0 for k in SOMAVEIS} for r in REDES}
        n = {r: 0 for r in REDES}
        for pid, i in posts.items():
            if i.get("tipo") == "story":
                stories_ids.add(pid)
                continue
            if i.get("status") != "sent" or i.get("rede") not in REDES:
                continue
            m, _ = do_post(i, yt, ig, p, tt)
            n[i["rede"]] += 1
            for k in SOMAVEIS:
                if isinstance(m.get(k), (int, float)):
                    soma[i["rede"]][k] += m[k]
        for r in REDES:
            x = pr["redes"][r]
            if x["posts"] != n[r]:
                erros.append(f"{p}/{r}: posts {x['posts']} != {n[r]}")
            for k in SOMAVEIS:
                if abs((x[k] or 0) - soma[r][k]) > 1e-6:
                    erros.append(f"{p}/{r}/{k}: {x[k]} != {soma[r][k]}")
            por_video = sum((v["redes"][r].get("views") or 0) for v in pr["videos"] if r in v["redes"])
            if abs(por_video - soma[r]["views"]) > 1e-6:
                erros.append(f"{p}/{r}: views dos vídeos {por_video} != total {soma[r]['views']}")
            for k in ("views_sem", "curtidas_sem"):
                if x[k] is not None and x[k] < 0:
                    erros.append(f"{p}/{r}/{k} negativo")
        for v in pr["videos"]:
            if stories_ids & set(v["ids"]):
                erros.append(f"{p}: story contado como vídeo ({v['titulo']})")
            for r, x in v["redes"].items():
                for k in ("ganho_views", "ganho_curtidas"):
                    if x[k] is not None and x[k] < 0:
                        erros.append(f"{p}/{v['titulo']}/{r}/{k} negativo")
        for s in pr["stories"]:
            if not ini < datetime.fromisoformat(s["quando"]) <= fim:
                erros.append(f"{p}: story fora da janela")
    ok("Totais por rede = soma direta dos posts da foto (recalculado à parte)", not erros, "; ".join(erros[:5]))
    ok("Stories fora da contagem de posts e vídeos", not any(stories_ids & set(v["ids"]) for pr in rel["projetos"] for v in pr["videos"]))
    ok("Ganhos da semana nunca negativos", not any("negativo" in e for e in erros))
    ok("Os 5 perfis presentes", len(rel["projetos"]) == len(PROJETOS))
    return out


def montar_verificado(web, ini, fim):
    """Monta o relatorio 3 vezes (lendo o banco de novo a cada vez), exige que sejam identicos e passa as checagens."""
    vendas = None
    ultimo = ""
    for tentativa in range(3):
        passes = []
        for _ in range(3):
            vendas = web.dados_vendas(list(PROJETOS), dias=30)["lista"]
            passes.append(_construir(web, ini, fim, vendas))
        iguais = len({_canon(x) for x in passes}) == 1
        rel = passes[0]
        chk = _checagens(rel, web)
        falhas = [f"{n}: {d}" for n, ok_, d in chk if not ok_]
        if iguais and not falhas:
            rel["gerado_em"] = sync.agora().isoformat()
            rel["verificacao"] = {"passagens": 3, "identicas": True, "tentativas": tentativa + 1,
                                  "checagens": [n for n, _, _ in chk], "em": rel["gerado_em"]}
            return rel
        ultimo = ("passagens diferentes entre si; " if not iguais else "") + "; ".join(falhas)
    raise Falha("Verificação falhou 3 vezes seguidas, nada foi gerado. " + ultimo[:600])


def gerar(web):
    """Gera (ou refaz) o relatorio da ultima semana fechada. So chamado pelo botao do admin."""
    ini, fim = janela()
    if not store.trava("relatorio", 120):
        raise Falha("Já há um relatório sendo gerado. Aguarde alguns segundos.")
    try:
        rel = montar_verificado(web, ini, fim)
        rels = store.get("relatorios2", {}) or {}
        rels[chave(ini)] = rel
        for velho in sorted(rels)[:-GUARDAR]:
            del rels[velho]
        store.put("relatorios2", rels)
    finally:
        store.soltar("relatorio")
    return chave(ini)


# ------------------------------------------------------------------ leitura / analise
def filtrar(rel, permitidos=None):
    projs = [p for p in rel["projetos"] if permitidos is None or p["p"] in permitidos]
    return {**rel, "projetos": projs}


def _soma(proj, campo):
    return sum((proj["redes"][r].get(campo) or 0) for r in REDES)


def _eng(lista):
    v = sum((x.get("views") or 0) for x in lista)
    if not v:
        return None
    return 100 * sum((x.get("curtidas") or 0) + (x.get("comentarios") or 0) + (x.get("compart") or 0) for x in lista) / v


def analise(rel):
    """Resumo final: regras simples sobre os numeros (nada inventado)."""
    projs = rel["projetos"]
    ini, fim = datetime.fromisoformat(rel["ini"]).astimezone(TZ), datetime.fromisoformat(rel["fim"]).astimezone(TZ)
    L = []
    if not projs:
        return ["Nenhum perfil para analisar."]
    views_sem = sum(_soma(p, "views_sem") for p in projs)
    curt_sem = sum(_soma(p, "curtidas_sem") for p in projs)
    novos = sum(1 for p in projs for v in p["videos"] if v["nova"])
    qtd = sum(p["vendas"]["qtd"] for p in projs)
    bruto = sum(p["vendas"]["bruto"] for p in projs)
    n_st = sum(len(p["stories"]) for p in projs)
    L.append(f"De {dm(ini)} 23h01 a {dm(fim)} 23h00, os {len(projs)} perfil(is) somaram **{fmt(views_sem)} views** e "
             f"**{fmt(curt_sem)} curtidas** nos vídeos (stories à parte), com **{novos} vídeo(s) novo(s)**, "
             f"**{n_st} story(ies)** e **{qtd} venda(s) pelos cupons ({brl(bruto)})**.")
    por_rede = [(r, sum(p["redes"][r].get("views_sem") or 0 for p in projs), _eng([p["redes"][r] for p in projs])) for r in REDES]
    if any(x[1] for x in por_rede):
        r, vs, _ = max(por_rede, key=lambda x: x[1])
        L.append(f"**Rede que mais entregou:** {REDE_NOME[r]}, com {fmt(vs)} views na semana ({round(100 * vs / views_sem) if views_sem else 0}% do total).")
    com_eng = [x for x in por_rede if x[2] is not None]
    if len(com_eng) > 1:
        melhor, pior = max(com_eng, key=lambda x: x[2]), min(com_eng, key=lambda x: x[2])
        L.append(f"**Engajamento:** melhor em {REDE_NOME[melhor[0]]} ({fmt(melhor[2], 1)}%) e menor em {REDE_NOME[pior[0]]} "
                 f"({fmt(pior[2], 1)}%). Vale revisar gancho e chamada final na rede de menor engajamento.")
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
    todos = [(sum((x.get("views") or 0) for x in v["redes"].values()), p["nome"], v) for p in projs for v in p["videos"]]
    todos.sort(key=lambda x: -x[0])
    if todos and todos[0][0]:
        L.append("**Vídeos com mais views (todas as redes):** " + "; ".join(
            f"{v['titulo']} ({nome}, {fmt(tv)})" for tv, nome, v in todos[:3] if tv) + ".")
    gancho = [(p["nome"], v["titulo"], r) for p in projs for v in p["videos"] for r, x in v["redes"].items()
              if x.get("media") and x["media"] < 3]
    if gancho:
        L.append(f"**Gancho a reforçar:** {len(gancho)} vídeo(s)/rede(s) com assistido médio abaixo de 3 s — " + "; ".join(
            f"{t} ({REDE_NOME[r]}, {n})" for n, t, r in gancho[:4]) + ".")
    pend = sum(1 for p in projs for v in p["videos"] for r, x in v["redes"].items() if r != "youtube" and not (x.get("views") or 0))
    if pend:
        L.append(f"**Atenção:** {pend} post(s) de Instagram/TikTok ainda sem views medidas pela Buffer (ela mede 1x por dia); entram no próximo relatório.")
    if rel["foto"]["sem_foto"]:
        L.append("**Aviso:** esta semana não tinha a foto congelada de segunda 23h00 (recurso novo), então os números são os de "
                 f"{sync.iso(rel['foto']['em']).astimezone(TZ).strftime('%d/%m %H:%M')}. A partir da próxima segunda o corte é exato.")
    desde = rel.get("desde")
    if desde and desde > ini.astimezone(TZ).date().isoformat():
        L.append(f"**Dados parciais:** o app só tem leituras a partir de {desde[8:10]}/{desde[5:7]}; o relatório mostra tudo o que foi "
                 f"medido de {desde[8:10]}/{desde[5:7]} até {dm(fim)}.")
    if any(r["base_aprox"] for p in projs for r in p["redes"].values()):
        L.append("**Base aproximada:** sem a foto da segunda anterior, o ganho da semana usa o último retrato diário do histórico.")
    return L


def visao(rel):
    """Tabelas de visao geral (usadas na pagina e no .md)."""
    projs = rel["projetos"]
    perfis = [{"nome": p["nome"], "cupom": p["cupom"], "novos": sum(1 for v in p["videos"] if v["nova"]),
               "views_sem": _soma(p, "views_sem"), "curtidas_sem": _soma(p, "curtidas_sem"), "views": _soma(p, "views"),
               "curtidas": _soma(p, "curtidas"), "videos": len(p["videos"]), "stories": len(p["stories"]),
               "vendas": p["vendas"]["qtd"], "bruto": p["vendas"]["bruto"]} for p in projs]
    redes = []
    for r in REDES:
        rr = [p["redes"][r] for p in projs]
        e = _eng(rr)
        redes.append({"rede": r, "nome": REDE_NOME[r], "posts": sum(x["posts"] for x in rr),
                      "views_sem": sum(x["views_sem"] or 0 for x in rr), "curtidas_sem": sum(x["curtidas_sem"] or 0 for x in rr),
                      "views": sum(x["views"] or 0 for x in rr), "curtidas": sum(x["curtidas"] or 0 for x in rr),
                      "comentarios": sum(x["comentarios"] or 0 for x in rr), "compart": sum(x["compart"] or 0 for x in rr), "eng": e})
    return {"perfis": perfis, "redes": redes, "analise": analise(rel)}


def stories_tot(p):
    """Soma das metricas de stories do perfil, por rede: {rede: {"qtd": n, "metricas": {nome: soma}}}."""
    out = {}
    for s in p["stories"]:
        o = out.setdefault(s["rede"], {"qtd": 0, "metricas": {}})
        o["qtd"] += 1
        for k, v in (s["metricas"] or {}).items():
            if isinstance(v, (int, float)):
                o["metricas"][k] = o["metricas"].get(k, 0) + v
    return out


# ------------------------------------------------------------------ markdown
def md(rel):
    rel_v = visao(rel)
    ini, fim = datetime.fromisoformat(rel["ini"]).astimezone(TZ), datetime.fromisoformat(rel["fim"]).astimezone(TZ)
    gerado = datetime.fromisoformat(rel["gerado_em"]).astimezone(TZ)
    ver = rel["verificacao"]
    o = [f"# Relatório semanal · {dm(ini)} 23h01 a {dm(fim)}/{fim.year} 23h00", "",
         f"Gerado em {gerado.strftime('%d/%m/%Y %H:%M')} (Brasília). Dados congelados na segunda 23h00"
         + (f" (foto de {sync.iso(rel['foto']['em']).astimezone(TZ).strftime('%d/%m %H:%M')})" if rel['foto'].get('em') else "")
         + ". Fontes: Buffer (Instagram e TikTok), API do YouTube e vendas pelos cupons (Kiwify).",
         f"Verificação: relatório montado {ver['passagens']} vezes, passagens idênticas e {len(ver['checagens'])} conferências aprovadas.", "",
         "## Visão geral dos perfis", "",
         "| Perfil | Vídeos novos | Views (semana) | Curtidas (semana) | Views (total) | Curtidas (total) | Stories | Vendas | Faturamento |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for p in rel_v["perfis"]:
        o.append(f"| {p['nome']} ({p['cupom']}) | {p['novos']} | {fmt(p['views_sem'])} | {fmt(p['curtidas_sem'])} | {fmt(p['views'])} | "
                 f"{fmt(p['curtidas'])} | {p['stories']} | {p['vendas']} | {brl(p['bruto'])} |")
    o += ["", "## Por rede (vídeos, sem stories)", "",
          "| Rede | Posts | Views (semana) | Curtidas (semana) | Views (total) | Curtidas (total) | Comentários | Compart. | Engaj. % |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rel_v["redes"]:
        o.append(f"| {r['nome']} | {r['posts']} | {fmt(r['views_sem'])} | {fmt(r['curtidas_sem'])} | {fmt(r['views'])} | {fmt(r['curtidas'])} | "
                 f"{fmt(r['comentarios'])} | {fmt(r['compart'])} | {fmt(r['eng'], 1) if r['eng'] is not None else '–'} |")
    for p in rel["projetos"]:
        o += ["", f"## {p['nome']} ({p['cupom']})", "", f"Vendas na semana: **{p['vendas']['qtd']}** ({brl(p['vendas']['bruto'])}).", "",
              "| Rede | Posts | Views (semana) | Curtidas (semana) | Views (total) | Alcance | Curtidas (total) | Comentários | Compart. | Salvos | Engaj. % |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for r in REDES:
            x = p["redes"][r]
            o.append(f"| {REDE_NOME[r]} | {x['posts']} | {fmt(x['views_sem'])} | {fmt(x['curtidas_sem'])} | {fmt(x['views'])} | {fmt(x['alcance'])} | "
                     f"{fmt(x['curtidas'])} | {fmt(x['comentarios'])} | {fmt(x['compart'])} | {fmt(x['salvos'])} | "
                     f"{fmt(x['eng'], 1) if x['eng'] is not None else '–'} |")
        o += ["", "### Vídeos", ""]
        if not p["videos"]:
            o.append("Nenhum vídeo publicado ainda.")
        for v in p["videos"]:
            o += ["", f"#### {v['titulo']}{' ★ novo' if v['nova'] else ''}", "",
                  "| Rede | Views | Ganho na semana | Alcance | Curtidas | Coment. | Compart. | Salvos | Engaj. % | Assistido médio (s) | Assistido total (min) |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
            for r in REDES:
                x = v["redes"].get(r)
                if not x:
                    continue
                o.append(f"| {REDE_NOME[r]}{' (aguardando Buffer)' if x['aguardando'] else ''} | {fmt(x['views'])} | {fmt(x['ganho_views'])} | "
                         f"{fmt(x['alcance'])} | {fmt(x['curtidas'])} | {fmt(x['comentarios'])} | {fmt(x['compart'])} | {fmt(x['salvos'])} | "
                         f"{fmt(x['eng'], 1) if x['eng'] is not None else '–'} | {fmt(x['media'], 1) if x['media'] is not None else '–'} | "
                         f"{fmt(x['tempo'], 1) if x['tempo'] is not None else '–'} |")
            est = v.get("estrutura")
            o += ["", "**Estrutura do vídeo**", ""]
            if est:
                o += [f"- **Gancho (0–3 s):** {est.get('gancho') or '–'}", f"- **Desenvolvimento:** {est.get('desenvolvimento') or '–'}",
                      f"- **Fechamento:** {est.get('fechamento') or '–'}"]
                if est.get("duracao_s"):
                    o.append(f"- **Duração:** {fmt(est['duracao_s'], 1)} s")
            else:
                o.append("- Gancho, desenvolvimento e fechamento ainda não enviados para este vídeo "
                         "(rode `python -m postflow coletar` e `python -m postflow publicar-insights` no PC).")
            o += ["", "**Insights do vídeo**", ""] + [f"- {t}" for t in v["insights"]]
        o += ["", "### Stories (Instagram e TikTok, fora da contagem de posts)", ""]
        st = stories_tot(p)
        if not p["stories"]:
            o.append("Nenhum story na semana.")
        for r, x in st.items():
            o.append(f"- **{REDE_NOME.get(r, r)}:** {x['qtd']} story(ies) · " + (", ".join(f"{k} {fmt(v)}" for k, v in x["metricas"].items()) or "sem métricas"))
        if p.get("insight"):
            o += ["", f"### Leitura qualitativa da revisão semanal ({p.get('insight_semana') or ''})", ""] + p["insight"].splitlines()
    o += ["", "## Resumo e análise final", ""] + [f"- {t}" for t in rel_v["analise"]]
    o += ["", "*Notas: \"semana\" é o ganho entre a foto da segunda anterior 23h00 e a foto desta segunda 23h00. Instagram e TikTok vêm da Buffer "
          "(mede 1x por dia); o YouTube vem direto da API. Métricas que a rede não entrega aparecem como –. Stories não entram nos posts.*", ""]
    return "\n".join(o)


def zip_bytes(nome, texto):
    """ZIP com a pasta Relatorios/ e o arquivo dentro."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"Relatórios/{nome}.md", texto.encode("utf-8"))
    return b.getvalue()
