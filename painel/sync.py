"""Atualiza posts (Buffer) e vendas (Kiwify), gera avisos e dispara notificacoes push."""
import logging
import math
from datetime import datetime, time as hora, timedelta, timezone
from zoneinfo import ZoneInfo

from . import fontes, push, store
from .config import PROJETOS, REDE_NOME, REDES, TZ, env
from .metricas import AO_VIVO, HIST, REDES_BUFFER, do_post

log = logging.getLogger("auditoria")
FINAIS = {"sent", "error"}
VENDIDO = {"paid", "approved", "authorized", "completed"}
ESTORNO = {"refunded", "chargedback", "pending_refund", "refund_requested"}


def agora():
    return datetime.now(timezone.utc)


# A Buffer mede Instagram/TikTok ~3h23 (Brasilia) e essa medicao conta como o dia ANTERIOR.
# Ate esta hora (padrao 4h) o "dia" dessas redes ainda e o de ontem.
try:
    BUFFER_CORTE_H = max(0, min(12, int(env("BUFFER_CORTE_H", "4"))))
except ValueError:
    BUFFER_CORTE_H = 4


def dia_buffer():
    """Dia (data) ao qual pertence a medicao da Buffer que esta valendo agora."""
    return (agora().astimezone(TZ) - timedelta(hours=BUFFER_CORTE_H)).date()


def iso(s):
    if not s:
        return None
    s = s.strip()
    if len(s) == 16 and s[10] == " ":  # "YYYY-MM-DD HH:mm" (horario de Brasilia, webhooks)
        return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=timezone(timedelta(hours=-3)))
    return datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T"))


# ------------------------------------------------------------------ avisos
def novo_evento(tipo, proj, titulo, corpo, link=None):
    ev = store.get("eventos", [])
    e = {"id": (ev[-1]["id"] + 1) if ev else 1, "ts": agora().isoformat(), "tipo": tipo,
         "proj": proj, "titulo": titulo, "corpo": corpo, "link": link}
    ev = (ev + [e])[-500:]
    store.put("eventos", ev)
    try:
        push.enviar_para_projeto(proj, titulo, corpo)
    except Exception:
        log.exception("push falhou")
    return e


# ------------------------------------------------------------------ Buffer
def titulo_do_texto(texto):
    linhas = [l.strip() for l in (texto or "").splitlines() if l.strip() and not l.strip().startswith("#")]
    return linhas[0][:140] if linhas else "(sem titulo)"


def atualizar_posts(proj):
    salvo = store.get(f"posts:{proj}", {"posts": {}})
    antigos = salvo.get("posts", {})
    primeira = not antigos
    try:
        lista = fontes.buffer_posts(proj)
    except Exception as e:
        salvo.update(erro=str(e)[:300], tentado=agora().isoformat())
        store.put(f"posts:{proj}", salvo)
        return 0
    novos_ev = 0
    posts = {}
    for p in lista:
        rede = next((r for r in REDE_NOME if r in str(p.get("channelService", "")).lower()), "outra")
        ant = antigos.get(p["id"], {})
        reg = {"rede": rede, "status": p.get("status"), "dueAt": p.get("dueAt"), "sentAt": p.get("sentAt"),
               "link": p.get("externalLink"), "titulo": titulo_do_texto(p.get("text")),
               "tipo": ((p.get("metadata") or {}).get("type") or "").lower(),   # story, reel, post, short...
               "metricas": {m["name"]: m["value"] for m in (p.get("metrics") or [])},
               "metricasEm": p.get("metricsUpdatedAt"), "avisado": ant.get("avisado", False)}
        if reg["status"] in FINAIS and not reg["avisado"]:
            reg["avisado"] = True
            enviado = iso(reg["sentAt"]) or iso(reg["dueAt"])
            antigo = enviado and agora() - enviado > timedelta(hours=6)
            if not (primeira and antigo) and not (not ant and antigo) and reg["tipo"] != "story":
                nome = PROJETOS[proj]["nome"]
                if reg["status"] == "sent":
                    novo_evento("publicado", proj, f"{nome}: novo vídeo no {REDE_NOME.get(rede, rede)}",
                                reg["titulo"], reg["link"])
                else:
                    novo_evento("erro", proj, f"{nome}: erro ao publicar no {REDE_NOME.get(rede, rede)}",
                                reg["titulo"] + " (confira na Buffer)")
                novos_ev += 1
        posts[p["id"]] = reg
    store.put(f"posts:{proj}", {"posts": posts, "atualizado": agora().isoformat(), "erro": None})
    return novos_ev


# ------------------------------------------------------------------ Kiwify
def _resumo_venda(v, ant=None):
    pay = v.get("payment") or {}
    proj, cupom, origem = fontes.atribuir(v)
    ant = ant or {}
    if ant.get("origem") == "cupom":  # cupom vindo do webhook tem prioridade
        proj, cupom, origem = ant["proj"], ant["cupom"], ant["origem"]
    elif not proj and ant.get("proj"):
        proj, cupom, origem = ant["proj"], ant["cupom"], ant["origem"]
    return {"proj": proj, "cupom": cupom, "origem": origem, "status": v.get("status") or ant.get("status"),
            "bruto": pay.get("charge_amount", ant.get("bruto")), "liquido": pay.get("net_amount", ant.get("liquido")),
            "data": v.get("approved_date") or v.get("created_at") or ant.get("data"),
            "produto": (v.get("product") or {}).get("name") or ant.get("produto"),
            "metodo": v.get("payment_method") or ant.get("metodo"), "avisado": ant.get("avisado", False)}


def _avisar_venda(oid, r, ant_status):
    nome = PROJETOS[r["proj"]]["nome"] if r.get("proj") else "Sem cupom"
    valor = f"R$ {r['bruto'] / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if r.get("bruto") else ""
    if r["status"] in VENDIDO and not r.get("avisado"):
        r["avisado"] = True
        novo_evento("venda", r.get("proj"), f"Venda! {nome}" + (f" ({r['cupom']})" if r.get("cupom") else ""),
                    f"{r.get('produto') or 'Produto'} · {valor}")
    elif r["status"] in ESTORNO and ant_status in VENDIDO:
        novo_evento("reembolso", r.get("proj"), f"Reembolso: {nome}", f"{r.get('produto') or 'Produto'} · {valor}")


def atualizar_vendas(dias=30):
    if not fontes.kiwify_ok():
        return 0
    vendas = store.get("vendas", {})
    primeira = not vendas
    try:
        lista = fontes.kiwify_vendas(dias)
    except Exception as e:
        store.put("kiwify_status", {"erro": str(e)[:300], "em": agora().isoformat()})
        return 0
    n = 0
    for v in lista:
        oid = v["id"]
        ant = vendas.get(oid)
        r = _resumo_venda(v, ant)
        if primeira:
            r["avisado"] = r["status"] in VENDIDO  # nao avisa vendas antigas na 1a leitura
        else:
            _avisar_venda(oid, r, (ant or {}).get("status"))
        if r != ant:
            n += 1
        vendas[oid] = r
    store.put("vendas", vendas)
    store.put("kiwify_status", {"erro": None, "em": agora().isoformat(), "total": len(lista)})
    return n


def receber_webhook(payload):
    oid = payload.get("order_id")
    if not oid:
        return
    vendas = store.get("vendas", {})
    ant = vendas.get(oid)
    proj, cupom, origem = fontes.atribuir(payload)
    base = dict(ant or {})
    if proj and (origem == "cupom" or not base.get("proj")):
        base.update(proj=proj, cupom=cupom, origem=origem)
    base["status"] = payload.get("order_status") or base.get("status")
    try:
        completa = fontes.kiwify_venda(oid)
        r = _resumo_venda(completa, base)
    except Exception:
        log.exception("nao consegui buscar a venda %s", oid)
        r = _resumo_venda({"status": base.get("status"), "product": payload.get("Product") or {}}, base)
    if payload.get("order_status"):
        r["status"] = payload["order_status"]
    _avisar_venda(oid, r, (ant or {}).get("status"))
    vendas[oid] = r
    store.put("vendas", vendas)
    diag = store.get("kiwify_diag", {})
    diag.update(ultimo_webhook=agora().isoformat(), campos=sorted(fontes.campos(payload))[:200],
                tem_cupom=any(p in c.lower() for c in fontes.campos(payload) for p in fontes.PALAVRAS_CUPOM))
    store.put("kiwify_diag", diag)


# ------------------------------------------------------------------ YouTube ao vivo
# Cota gratis: 10.000 pontos/dia (zera a meia-noite do Pacifico). Cada leitura custa 1 ponto
# por grupo de ate 50 videos. Usamos no maximo YT_COTA, deixando folga.
YT_COTA = 9000
YT_CICLO_ANTIGOS = 1800   # cada video fora dos 50 mais recentes e relido a cada 30 min
YT_MIN = 10               # nunca mais rapido que 10 s
BUFFER_A_CADA = timedelta(minutes=3)  # a Buffer so muda ~1x/dia; 3 min basta para pegar o "publicado"


def yt_intervalo(n_videos):
    """Segundos entre leituras dos 50 mais recentes, para o dia caber na cota."""
    lotes_antigos = math.ceil(max(0, n_videos - 50) / 50)
    disponivel = max(1000, YT_COTA - lotes_antigos * 86400 / YT_CICLO_ANTIGOS)
    return max(YT_MIN, math.ceil(86400 / disponivel))


def _dia_cota():
    return datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()


def _ids_youtube():
    """IDs dos videos publicados no YouTube, do mais recente para o mais antigo."""
    achados = []
    for proj in PROJETOS:
        for p in (store.get(f"posts:{proj}", {}) or {}).get("posts", {}).values():
            if p.get("rede") == "youtube" and p.get("status") == "sent":
                vid = fontes.youtube_id(p.get("link"))
                if vid:
                    achados.append((p.get("sentAt") or p.get("dueAt") or "", vid))
    vistos, ids = set(), []
    for _, vid in sorted(achados, reverse=True):
        if vid not in vistos:
            vistos.add(vid)
            ids.append(vid)
    return ids


def atualizar_youtube(vivo, forcar=False):
    """Le os 50 mais recentes a cada yt_intervalo() e, em rodizio, um lote dos antigos.
    Altera e grava "yt_vivo". Devolve (leu, mudou)."""
    ids = vivo.get("ids") or []
    if not env("YOUTUBE_API_KEY") or not ids:
        return False, False
    agora_ = agora()
    tentado = vivo.get("tentado")
    if not forcar and tentado and agora_ - iso(tentado) < timedelta(seconds=yt_intervalo(len(ids))):
        return False, False
    uso = vivo.get("uso") or {}
    if uso.get("dia") != _dia_cota():
        uso = {"dia": _dia_cota(), "pontos": 0}
    if uso["pontos"] >= YT_COTA + 500:
        return False, False
    lote = ids[:50]
    antigos = ids[50:]
    if antigos:
        n_lotes = math.ceil(len(antigos) / 50)
        passo = timedelta(seconds=YT_CICLO_ANTIGOS / n_lotes)
        if not vivo.get("antigos_em") or agora_ - iso(vivo["antigos_em"]) >= passo:
            i = vivo.get("prox_antigo", 0) % n_lotes
            lote = lote + antigos[i * 50:(i + 1) * 50]
            vivo["prox_antigo"] = i + 1
            vivo["antigos_em"] = agora_.isoformat()
    vivo["tentado"] = agora_.isoformat()
    vivo["videos"] = len(ids)
    try:
        novos = fontes.youtube_stats(lote)
        vivo["erro"] = None
    except Exception as e:
        vivo["erro"] = str(e)[:300]
        if "quota" in str(e).lower():
            uso["pontos"] = YT_COTA + 500  # cota acabou: para ate zerar
        vivo["uso"] = uso
        store.put("yt_vivo", vivo)
        return True, False
    uso["pontos"] += math.ceil(len(set(lote)) / 50)
    dados = vivo.get("dados") or {}
    mudou = any(dados.get(k) != v for k, v in novos.items())
    dados.update(novos)
    vivo.update(dados=dados, uso=uso)
    if mudou:
        vivo["mudou_em"] = agora_.isoformat()
    store.put("yt_vivo", vivo)
    return True, mudou


# ------------------------------------------------------------------ Instagram ao vivo
IG_MIN, IG_MAX, IG_INICIAL = 20, 600, 30   # segundos entre leituras de cada conta
IG_PAUSA_LIMITE = timedelta(minutes=30)
IG_ANTIGOS_A_CADA = timedelta(minutes=30)  # posts alem dos 50 mais recentes: 1 pagina a cada 30 min
IG_RENOVAR_A_CADA = timedelta(days=7)      # token dura 60 dias; renova toda semana


def _ig_ajusta(c, uso):
    """Mais rapido quando sobra limite, mais devagar quando a Meta diz que esta perto do fim."""
    c["uso"] = uso
    iv = c.get("intervalo") or IG_INICIAL
    if uso >= 90:
        c["pausa_ate"] = (agora() + IG_PAUSA_LIMITE).isoformat()
        iv = IG_MAX
    elif uso >= 75:
        iv *= 2
    elif uso >= 50:
        iv *= 1.5
    elif uso < 25:
        iv *= 0.8
    c["intervalo"] = round(min(IG_MAX, max(IG_MIN, iv)))


def _ig_le_conta(proj, c, dados, forcar):
    """Le uma conta se estiver na hora. Devolve (leu, mudou)."""
    agora_ = agora()
    if c.get("pausa_ate") and agora_ < iso(c["pausa_ate"]) and not forcar:
        return False, False
    if not forcar and c.get("lido_em") and agora_ - iso(c["lido_em"]) < timedelta(seconds=c.get("intervalo") or IG_INICIAL):
        return False, False
    c["lido_em"] = agora_.isoformat()
    met = c.get("metricas") or fontes.IG_MET_REELS
    if met == fontes.IG_MET_NENHUMA and (not c.get("sem_insights_em") or agora_ - iso(c["sem_insights_em"]) >= timedelta(hours=6)):
        met = fontes.IG_MET_REELS   # de 6 em 6 h tenta de novo as metricas (a Meta pode ter liberado)
    paginas = [None]
    if c.get("cursor") and (not c.get("antigos_em") or agora_ - iso(c["antigos_em"]) >= IG_ANTIGOS_A_CADA):
        paginas.append(c["cursor"])
        c["antigos_em"] = agora_.isoformat()
    mudou = False
    try:
        for pg in paginas:
            itens, prox, uso = fontes.ig_midias(c["token"], met, pg, c.get("ig_id"))
            _ig_ajusta(c, uso)
            if pg is None and not c.get("cursor"):
                c["cursor"] = prox          # comeca o rodizio das paginas antigas
            elif pg is not None:
                c["cursor"] = prox          # proxima pagina antiga (None = volta ao inicio)
            for it in itens:
                reg = {**it["m"], "_q": it["quando"], "_p": proj}
                if dados.get(it["codigo"]) != reg:
                    dados[it["codigo"]] = reg
                    mudou = True
            if pg is None:
                c["midias"] = len(itens)
        c["metricas"] = met
        c["erro"] = None if met != fontes.IG_MET_NENHUMA else \
            "Sem permissão para views/alcance (instagram_manage_insights): lendo só curtidas e comentários."
    except fontes.LimiteIG as e:
        c.update(erro=str(e)[:200], pausa_ate=(agora_ + IG_PAUSA_LIMITE).isoformat(), intervalo=IG_MAX)
    except fontes.TokenIG as e:
        c.update(erro=str(e)[:200] + " Gere um token novo e cole em Integrações.",
                 pausa_ate=(agora_ + timedelta(hours=1)).isoformat())
    except fontes.FonteErro as e:
        msg = str(e)
        if ("(#10)" in msg or "permission" in msg.lower()) and met != fontes.IG_MET_NENHUMA:
            # app sem permissao de insights (instagram_manage_insights): le so curtidas e comentarios
            c.update(metricas=fontes.IG_MET_NENHUMA, sem_insights_em=agora_.isoformat(), lido_em=None)
            c["erro"] = ("Sem permissão para views/alcance (instagram_manage_insights). Lendo só curtidas e comentários; "
                         "o app tenta de novo a cada 6 h.")
        elif "metric" in msg.lower() and met != fontes.IG_MET_BASICO:
            c["metricas"] = fontes.IG_MET_BASICO   # conta sem Reels ou metrica nao aceita: usa o basico
            c["erro"] = msg[:200]
        else:
            c["erro"] = msg[:200]
    except Exception as e:
        c["erro"] = f"{type(e).__name__}: {str(e)[:150]}"
    # renova o token toda semana (vale 60 dias a partir da renovacao). O token do Login unificado
    # nao usa essa renovacao: a validade e a escolhida na configuracao da Meta.
    if c.get("token") and fontes.ig_tipo(c["token"]) == "instagram" and (not c.get("token_em") or agora_ - iso(c["token_em"]) >= IG_RENOVAR_A_CADA) \
            and not (c.get("erro") or "").startswith("Token"):
        try:
            novo, exp = fontes.ig_renovar(c["token"])
            c.pop("erro_renovar", None)
            c.update(token=novo, token_em=agora_.isoformat(),
                     expira=(agora_ + timedelta(seconds=exp or 5184000)).isoformat())
        except Exception as e:
            c["erro_renovar"] = str(e)[:200]
            c["token_em"] = (agora_ - IG_RENOVAR_A_CADA + timedelta(days=1)).isoformat()  # tenta de novo amanha
    return True, mudou


def atualizar_instagram(forcar=False):
    """Le as contas do Instagram que estiverem na hora. Devolve (leu, mudou, menor_intervalo)."""
    ig = store.get("ig_vivo", {}) or {}
    contas = {p: c for p, c in (ig.get("contas") or {}).items() if c.get("token")}
    if not contas:
        return False, False, None
    dados = ig.get("dados") or {}
    leu = mudou = False
    for proj, c in contas.items():
        l_, m_ = _ig_le_conta(proj, c, dados, forcar)
        leu, mudou = leu or l_, mudou or m_
    if leu:
        ig["contas"].update(contas)
        ig["dados"] = dados
        if mudou:
            ig["mudou_em"] = agora().isoformat()
        store.put("ig_vivo", ig)
    return leu, mudou, min(c.get("intervalo") or IG_INICIAL for c in contas.values())


def ig_dados():
    return (store.get("ig_vivo", {}) or {}).get("dados") or {}


# ------------------------------------------------------------------ TikTok (Research API)
# 1.000 pedidos/dia (zera a meia-noite UTC). 1 pedido traz ate 100 videos das 5 contas juntas, dos
# ultimos 30 dias. Os mais antigos (ate 180 dias) entram em rodizio, uma janela de 30 dias a cada 2 h.
TT_COTA = 900
TT_MIN = 120               # segundos entre leituras (a Research API atualiza devagar)
TT_MAX_PAGINAS = 5         # ate 500 videos por janela
TT_JANELAS = 5             # janelas antigas: 30-60, 60-90 ... 150-180 dias
TT_ANTIGOS_A_CADA = timedelta(hours=2)


def tt_intervalo(pedidos_por_leitura=1):
    return max(TT_MIN, math.ceil(86400 * max(1, pedidos_por_leitura) / TT_COTA))


def _tt_mapa(tt):
    """{usuario_tiktok: perfil}. Usa o @ digitado em Integracoes; sem ele, o @ dos links da Buffer."""
    mapa = {}
    manuais = tt.get("usuarios") or {}
    for proj in PROJETOS:
        user = (manuais.get(proj) or "").strip().lstrip("@").lower()
        if not user:
            achados = {}
            for p in (store.get(f"posts:{proj}", {}) or {}).get("posts", {}).values():
                u = fontes.tiktok_usuario(p.get("link")) if p.get("rede") == "tiktok" else None
                if u:
                    achados[u] = achados.get(u, 0) + 1
            user = max(achados, key=achados.get) if achados else ""
        if user:
            mapa[user] = proj
    return mapa


def atualizar_tiktok(forcar=False):
    """Le views/curtidas/comentarios/compartilhamentos das 5 contas. Devolve (leu, mudou, intervalo)."""
    if not fontes.tiktok_ok():
        return False, False, None
    tt = store.get("tt_vivo", {}) or {}
    mapa = _tt_mapa(tt)
    if tt.get("mapa") != mapa:
        tt["mapa"] = mapa
        store.put("tt_vivo", tt)
    if not mapa:
        return False, False, None
    agora_ = agora()
    hoje = agora_.date()
    iv = tt_intervalo(tt.get("pedidos_recentes") or 1)
    uso = tt.get("uso") or {}
    if uso.get("dia") != hoje.isoformat():
        uso = {"dia": hoje.isoformat(), "pedidos": 0}
    if tt.get("pausa_ate") and iso(tt["pausa_ate"]) > agora_:
        return False, False, iv
    if not forcar and tt.get("tentado") and agora_ - iso(tt["tentado"]) < timedelta(seconds=iv):
        return False, False, iv
    if uso["pedidos"] >= TT_COTA:
        return False, False, iv
    janelas = [0]
    if not tt.get("antigos_em") or agora_ - iso(tt["antigos_em"]) >= TT_ANTIGOS_A_CADA:
        k = tt.get("prox_janela", 0) % TT_JANELAS + 1
        janelas.append(k)
        tt["prox_janela"] = k
        tt["antigos_em"] = agora_.isoformat()
    tt["tentado"] = agora_.isoformat()
    dados = tt.get("dados") or {}
    mudou = False
    try:
        for k in janelas:
            fim = hoje - timedelta(days=30 * k)
            inicio = fim - timedelta(days=29)
            cursor = sid = None
            pedidos = 0
            while pedidos < TT_MAX_PAGINAS:
                itens, cursor, sid, mais = fontes.tiktok_videos(sorted(mapa), inicio, fim, cursor, sid)
                pedidos += 1
                uso["pedidos"] += 1
                for it in itens:
                    reg = {**it["m"], "_q": it["quando"], "_p": mapa.get(it["user"])}
                    if dados.get(it["id"]) != reg:
                        dados[it["id"]] = reg
                        mudou = True
                if not mais:
                    break
            if k == 0:
                tt["pedidos_recentes"] = pedidos
                tt["videos"] = sum(1 for d in dados.values() if d.get("_q") and iso(d["_q"]).date() >= inicio)
        tt["erro"] = None
    except fontes.LimiteTT as e:
        amanha = datetime.combine(hoje + timedelta(days=1), datetime.min.time(), timezone.utc)
        tt.update(erro=str(e), pausa_ate=amanha.isoformat())
        uso["pedidos"] = max(uso["pedidos"], TT_COTA)
    except fontes.FonteErro as e:
        tt["erro"] = str(e)[:300]
    except Exception as e:
        tt["erro"] = f"{type(e).__name__}: {str(e)[:150]}"
    tt.update(dados=dados, uso=uso)
    if mudou:
        tt["mudou_em"] = agora_.isoformat()
    store.put("tt_vivo", tt)
    return True, mudou, tt_intervalo(tt.get("pedidos_recentes") or 1)


def tt_dados():
    return (store.get("tt_vivo", {}) or {}).get("dados") or {}


# ------------------------------------------------------------------ historico diario
def _inicio_por_publicacao(ini, itens, primeiro_dia):
    """Divide o 1o retrato por dia de publicacao dos posts. Um video postado hoje valia 0 ontem, entao
    a base de "ontem/semana/mes" so inclui os posts que ja existiam nessa data. Quando o retrato ja
    existia (sem esta divisao), reparte o total da rede entre os posts publicados ate o 1o dia,
    proporcionalmente as views de hoje."""
    pd = {}
    for r in REDES:
        cand = [(d, m) for rr, d, m in itens if rr == r and d <= primeiro_dia]
        for k in HIST:
            alvo = (ini.get(r) or {}).get(k, 0) or 0
            if not alvo:
                continue
            if not cand:
                pd.setdefault(primeiro_dia, {}).setdefault(r, {})[k] = alvo
                continue
            pesos = [(m.get(k) if isinstance(m.get(k), (int, float)) else 0) for _, m in cand]
            soma = sum(pesos)
            for (d, _), w in zip(cand, pesos):
                parte = alvo * (w / soma if soma else 1 / len(cand))
                pd.setdefault(d, {}).setdefault(r, {})
                pd[d][r][k] = pd[d][r].get(k, 0) + parte
    return pd


def _historico(yt_dados, ig=None, tt=None):
    """Total acumulado por perfil e rede, 1 linha por dia (o ultimo valor do dia fica).
    Mistura Buffer (Instagram/TikTok, 1x por dia) com YouTube ao vivo. Guarda 2 anos."""
    hist = store.get("historico", {}) or {}
    base = store.get("historico_base", {}) or {}
    dia = agora().astimezone(TZ).date().isoformat()
    dia_b = dia_buffer().isoformat()
    mudou = base_mudou = False
    for proj in PROJETOS:
        posts = (store.get(f"posts:{proj}", {}) or {}).get("posts", {})
        if not posts:
            continue
        tot = {r: {k: 0 for k in HIST} for r in REDES}
        itens = []   # (rede, dia de publicacao, metricas) de cada post
        for p in posts.values():
            if p.get("status") != "sent" or p.get("rede") not in tot or p.get("tipo") == "story":
                continue   # Stories nao entram nos totais (tem caixa propria no relatorio)
            m, _ = do_post(p, yt_dados, ig, proj, tt)
            for k in HIST:
                if isinstance(m.get(k), (int, float)):
                    tot[p["rede"]][k] += m[k]
            try:
                quando = iso(p.get("sentAt") or p.get("dueAt"))
                d_pub = quando.astimezone(TZ).date().isoformat() if quando else dia
            except (ValueError, TypeError):
                d_pub = dia
            itens.append((p["rede"], d_pub, m))
        hp = hist.setdefault(proj, {})
        bp = base.setdefault(proj, {})
        if dia not in bp:   # 1o retrato do dia: base para "hoje" enquanto nao existe o dia anterior
            bp[dia] = tot
            bp.setdefault("_inicio", tot)   # 1o retrato de todos: base da semana/mes ate existir historico
            for velho in sorted(k for k in bp if not k.startswith("_"))[:-3]:
                del bp[velho]
            base_mudou = True
        if "_inicio" in bp and "_inicio_pd" not in bp:
            bp["_inicio_pd"] = _inicio_por_publicacao(bp["_inicio"], itens, min(hp) if hp else dia)
            base_mudou = True
        # YouTube grava no dia do calendario; Instagram/TikTok no dia da Buffer (a medicao das 3h23
        # fecha o dia anterior). Dia novo nasce como copia do retrato completo.
        for k_ in {dia, dia_b}:
            if k_ not in hp:
                hp[k_] = {r: dict(v) for r, v in tot.items()}
                mudou = True
        for r in REDES:
            k_ = dia_b if r in REDES_BUFFER else dia
            if hp[k_].get(r) != tot[r]:
                hp[k_][r] = dict(tot[r])
                mudou = True
        for velho in sorted(hp)[:-730]:
            del hp[velho]
    if mudou:
        store.put("historico", hist)
    if base_mudou:
        store.put("historico_base", base)


# ------------------------------------------------------------------ foto de segunda 8h (relatorio)
CORTE_H = 8   # o relatorio semanal fecha na segunda, 8h00 (Brasilia)


def proximo_corte(ref=None):
    """Proxima segunda 8h00 (hoje, se ainda nao passou). Dados lidos depois dela entram na semana seguinte."""
    loc = (ref or agora()).astimezone(TZ)
    seg = loc.date() - timedelta(days=loc.weekday())
    c = datetime.combine(seg, hora(CORTE_H), tzinfo=TZ)
    return c if loc <= c else c + timedelta(days=7)


def chave_foto(corte):
    return "foto:" + corte.astimezone(TZ).date().isoformat()


def _foto_semanal(yt_dados, ig, tt):
    """Guarda, a cada leitura ate segunda 8h00, os numeros brutos de todos os posts. A ultima foto tirada antes do
    corte fica congelada: leituras das 8h01 em diante vao para a foto da semana seguinte."""
    corte = proximo_corte()
    chave = chave_foto(corte)
    store.put(chave, {"corte": corte.isoformat(), "em": agora().isoformat(),
                      "posts": {p: (store.get(f"posts:{p}", {}) or {}).get("posts", {}) for p in PROJETOS},
                      "yt": yt_dados or {}, "ig": ig or {}, "tt": tt or {}})
    idx = store.get("fotos_idx", []) or []
    if chave not in idx:
        idx = sorted(idx + [chave])
        for velha in idx[:-10]:
            store.put(velha, None)
        store.put("fotos_idx", idx[-10:])


# ------------------------------------------------------------------ tudo
def ciclo(so=None, forcar=False):
    """Uma rodada: Buffer + Kiwify (a cada 3 min) e YouTube (o mais rapido que a cota deixa).
    Devolve (avisos_novos, versao_dos_dados, segundos_ate_a_proxima)."""
    n = 0
    vivo = store.get("yt_vivo", {}) or {}
    ultimo = store.get("sync_em")
    ids_mudaram = False
    if (forcar or not ultimo or agora() - iso(ultimo) >= BUFFER_A_CADA) and store.trava("sync", 110):
        try:
            for proj in PROJETOS:
                if so and proj != so:
                    continue
                n += atualizar_posts(proj)
            n += atualizar_vendas()
            if not so:
                ultimo = agora().isoformat()
                store.put("sync_em", ultimo)
            ids = _ids_youtube()
            if ids != vivo.get("ids"):
                vivo["ids"] = ids
                ids_mudaram = True
            leu_buffer = True
        finally:
            store.soltar("sync")
    else:
        leu_buffer = False
    try:
        leu, _ = atualizar_youtube(vivo, forcar)
    except Exception:
        log.exception("youtube falhou")
        leu = False
    if ids_mudaram and not leu:
        store.put("yt_vivo", vivo)
    if leu_buffer:   # retrato do dia depois de ler Buffer e YouTube, para nao gravar o YouTube zerado
        try:
            _historico(vivo.get("dados"), ig_dados(), tt_dados())
        except Exception:
            log.exception("historico falhou")
        try:
            _foto_semanal(vivo.get("dados"), ig_dados(), tt_dados())
        except Exception:
            log.exception("foto semanal falhou")
    iv_ig = iv_tt = None
    try:
        if "instagram" in AO_VIVO:   # Instagram e TikTok vem da Buffer; a leitura direta so roda se ligada
            _, _, iv_ig = atualizar_instagram(forcar)
    except Exception:
        log.exception("instagram falhou")
    try:
        if "tiktok" in AO_VIVO:
            _, _, iv_tt = atualizar_tiktok(forcar)
    except Exception:
        log.exception("tiktok falhou")
    ig_em = (store.get("ig_vivo", {}) or {}).get("mudou_em")
    tt_em = (store.get("tt_vivo", {}) or {}).get("mudou_em")
    tem_yt = bool(env("YOUTUBE_API_KEY") and vivo.get("ids"))
    opcoes = [x for x in (yt_intervalo(len(vivo.get("ids") or [])) if tem_yt else None, iv_ig, iv_tt) if x]
    intervalo = min(opcoes) if opcoes else 30
    return n, f"{ultimo}|{vivo.get('mudou_em')}|{ig_em}|{tt_em}", intervalo


def atualizar_tudo(so=None, forcar=False):
    """Usado pelo cron e por Integracoes. Retorna quantos avisos novos."""
    return ciclo(so, forcar)[0]
"""Atualiza posts (Buffer) e vendas (Kiwify), gera avisos e dispara notificacoes push."""
import logging
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import fontes, push, store
from .config import PROJETOS, REDE_NOME, REDES, TZ, env
from .metricas import AO_VIVO, HIST, REDES_BUFFER, do_post

log = logging.getLogger("auditoria")
FINAIS = {"sent", "error"}
VENDIDO = {"paid", "approved", "authorized", "completed"}
ESTORNO = {"refunded", "chargedback", "pending_refund", "refund_requested"}


def agora():
    return datetime.now(timezone.utc)


# A Buffer mede Instagram/TikTok ~3h23 (Brasilia) e essa medicao conta como o dia ANTERIOR.
# Ate esta hora (padrao 4h) o "dia" dessas redes ainda e o de ontem.
try:
    BUFFER_CORTE_H = max(0, min(12, int(env("BUFFER_CORTE_H", "4"))))
except ValueError:
    BUFFER_CORTE_H = 4


def dia_buffer():
    """Dia (data) ao qual pertence a medicao da Buffer que esta valendo agora."""
    return (agora().astimezone(TZ) - timedelta(hours=BUFFER_CORTE_H)).date()


def iso(s):
    if not s:
        return None
    s = s.strip()
    if len(s) == 16 and s[10] == " ":  # "YYYY-MM-DD HH:mm" (horario de Brasilia, webhooks)
        return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=timezone(timedelta(hours=-3)))
    return datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T"))


# ------------------------------------------------------------------ avisos
def novo_evento(tipo, proj, titulo, corpo, link=None):
    ev = store.get("eventos", [])
    e = {"id": (ev[-1]["id"] + 1) if ev else 1, "ts": agora().isoformat(), "tipo": tipo,
         "proj": proj, "titulo": titulo, "corpo": corpo, "link": link}
    ev = (ev + [e])[-500:]
    store.put("eventos", ev)
    try:
        push.enviar_para_projeto(proj, titulo, corpo)
    except Exception:
        log.exception("push falhou")
    return e


# ------------------------------------------------------------------ Buffer
def titulo_do_texto(texto):
    linhas = [l.strip() for l in (texto or "").splitlines() if l.strip() and not l.strip().startswith("#")]
    return linhas[0][:140] if linhas else "(sem titulo)"


def atualizar_posts(proj):
    salvo = store.get(f"posts:{proj}", {"posts": {}})
    antigos = salvo.get("posts", {})
    primeira = not antigos
    try:
        lista = fontes.buffer_posts(proj)
    except Exception as e:
        salvo.update(erro=str(e)[:300], tentado=agora().isoformat())
        store.put(f"posts:{proj}", salvo)
        return 0
    novos_ev = 0
    posts = {}
    for p in lista:
        rede = next((r for r in REDE_NOME if r in str(p.get("channelService", "")).lower()), "outra")
        ant = antigos.get(p["id"], {})
        reg = {"rede": rede, "status": p.get("status"), "dueAt": p.get("dueAt"), "sentAt": p.get("sentAt"),
               "link": p.get("externalLink"), "titulo": titulo_do_texto(p.get("text")),
               "metricas": {m["name"]: m["value"] for m in (p.get("metrics") or [])},
               "metricasEm": p.get("metricsUpdatedAt"), "avisado": ant.get("avisado", False)}
        if reg["status"] in FINAIS and not reg["avisado"]:
            reg["avisado"] = True
            enviado = iso(reg["sentAt"]) or iso(reg["dueAt"])
            antigo = enviado and agora() - enviado > timedelta(hours=6)
            if not (primeira and antigo) and not (not ant and antigo):
                nome = PROJETOS[proj]["nome"]
                if reg["status"] == "sent":
                    novo_evento("publicado", proj, f"{nome}: novo vídeo no {REDE_NOME.get(rede, rede)}",
                                reg["titulo"], reg["link"])
                else:
                    novo_evento("erro", proj, f"{nome}: erro ao publicar no {REDE_NOME.get(rede, rede)}",
                                reg["titulo"] + " (confira na Buffer)")
                novos_ev += 1
        posts[p["id"]] = reg
    store.put(f"posts:{proj}", {"posts": posts, "atualizado": agora().isoformat(), "erro": None})
    return novos_ev


# ------------------------------------------------------------------ Kiwify
def _resumo_venda(v, ant=None):
    pay = v.get("payment") or {}
    proj, cupom, origem = fontes.atribuir(v)
    ant = ant or {}
    if ant.get("origem") == "cupom":  # cupom vindo do webhook tem prioridade
        proj, cupom, origem = ant["proj"], ant["cupom"], ant["origem"]
    elif not proj and ant.get("proj"):
        proj, cupom, origem = ant["proj"], ant["cupom"], ant["origem"]
    return {"proj": proj, "cupom": cupom, "origem": origem, "status": v.get("status") or ant.get("status"),
            "bruto": pay.get("charge_amount", ant.get("bruto")), "liquido": pay.get("net_amount", ant.get("liquido")),
            "data": v.get("approved_date") or v.get("created_at") or ant.get("data"),
            "produto": (v.get("product") or {}).get("name") or ant.get("produto"),
            "metodo": v.get("payment_method") or ant.get("metodo"), "avisado": ant.get("avisado", False)}


def _avisar_venda(oid, r, ant_status):
    nome = PROJETOS[r["proj"]]["nome"] if r.get("proj") else "Sem cupom"
    valor = f"R$ {r['bruto'] / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if r.get("bruto") else ""
    if r["status"] in VENDIDO and not r.get("avisado"):
        r["avisado"] = True
        novo_evento("venda", r.get("proj"), f"Venda! {nome}" + (f" ({r['cupom']})" if r.get("cupom") else ""),
                    f"{r.get('produto') or 'Produto'} · {valor}")
    elif r["status"] in ESTORNO and ant_status in VENDIDO:
        novo_evento("reembolso", r.get("proj"), f"Reembolso: {nome}", f"{r.get('produto') or 'Produto'} · {valor}")


def atualizar_vendas(dias=30):
    if not fontes.kiwify_ok():
        return 0
    vendas = store.get("vendas", {})
    primeira = not vendas
    try:
        lista = fontes.kiwify_vendas(dias)
    except Exception as e:
        store.put("kiwify_status", {"erro": str(e)[:300], "em": agora().isoformat()})
        return 0
    n = 0
    for v in lista:
        oid = v["id"]
        ant = vendas.get(oid)
        r = _resumo_venda(v, ant)
        if primeira:
            r["avisado"] = r["status"] in VENDIDO  # nao avisa vendas antigas na 1a leitura
        else:
            _avisar_venda(oid, r, (ant or {}).get("status"))
        if r != ant:
            n += 1
        vendas[oid] = r
    store.put("vendas", vendas)
    store.put("kiwify_status", {"erro": None, "em": agora().isoformat(), "total": len(lista)})
    return n


def receber_webhook(payload):
    oid = payload.get("order_id")
    if not oid:
        return
    vendas = store.get("vendas", {})
    ant = vendas.get(oid)
    proj, cupom, origem = fontes.atribuir(payload)
    base = dict(ant or {})
    if proj and (origem == "cupom" or not base.get("proj")):
        base.update(proj=proj, cupom=cupom, origem=origem)
    base["status"] = payload.get("order_status") or base.get("status")
    try:
        completa = fontes.kiwify_venda(oid)
        r = _resumo_venda(completa, base)
    except Exception:
        log.exception("nao consegui buscar a venda %s", oid)
        r = _resumo_venda({"status": base.get("status"), "product": payload.get("Product") or {}}, base)
    if payload.get("order_status"):
        r["status"] = payload["order_status"]
    _avisar_venda(oid, r, (ant or {}).get("status"))
    vendas[oid] = r
    store.put("vendas", vendas)
    diag = store.get("kiwify_diag", {})
    diag.update(ultimo_webhook=agora().isoformat(), campos=sorted(fontes.campos(payload))[:200],
                tem_cupom=any(p in c.lower() for c in fontes.campos(payload) for p in fontes.PALAVRAS_CUPOM))
    store.put("kiwify_diag", diag)


# ------------------------------------------------------------------ YouTube ao vivo
# Cota gratis: 10.000 pontos/dia (zera a meia-noite do Pacifico). Cada leitura custa 1 ponto
# por grupo de ate 50 videos. Usamos no maximo YT_COTA, deixando folga.
YT_COTA = 9000
YT_CICLO_ANTIGOS = 1800   # cada video fora dos 50 mais recentes e relido a cada 30 min
YT_MIN = 10               # nunca mais rapido que 10 s
BUFFER_A_CADA = timedelta(minutes=3)  # a Buffer so muda ~1x/dia; 3 min basta para pegar o "publicado"


def yt_intervalo(n_videos):
    """Segundos entre leituras dos 50 mais recentes, para o dia caber na cota."""
    lotes_antigos = math.ceil(max(0, n_videos - 50) / 50)
    disponivel = max(1000, YT_COTA - lotes_antigos * 86400 / YT_CICLO_ANTIGOS)
    return max(YT_MIN, math.ceil(86400 / disponivel))


def _dia_cota():
    return datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()


def _ids_youtube():
    """IDs dos videos publicados no YouTube, do mais recente para o mais antigo."""
    achados = []
    for proj in PROJETOS:
        for p in (store.get(f"posts:{proj}", {}) or {}).get("posts", {}).values():
            if p.get("rede") == "youtube" and p.get("status") == "sent":
                vid = fontes.youtube_id(p.get("link"))
                if vid:
                    achados.append((p.get("sentAt") or p.get("dueAt") or "", vid))
    vistos, ids = set(), []
    for _, vid in sorted(achados, reverse=True):
        if vid not in vistos:
            vistos.add(vid)
            ids.append(vid)
    return ids


def atualizar_youtube(vivo, forcar=False):
    """Le os 50 mais recentes a cada yt_intervalo() e, em rodizio, um lote dos antigos.
    Altera e grava "yt_vivo". Devolve (leu, mudou)."""
    ids = vivo.get("ids") or []
    if not env("YOUTUBE_API_KEY") or not ids:
        return False, False
    agora_ = agora()
    tentado = vivo.get("tentado")
    if not forcar and tentado and agora_ - iso(tentado) < timedelta(seconds=yt_intervalo(len(ids))):
        return False, False
    uso = vivo.get("uso") or {}
    if uso.get("dia") != _dia_cota():
        uso = {"dia": _dia_cota(), "pontos": 0}
    if uso["pontos"] >= YT_COTA + 500:
        return False, False
    lote = ids[:50]
    antigos = ids[50:]
    if antigos:
        n_lotes = math.ceil(len(antigos) / 50)
        passo = timedelta(seconds=YT_CICLO_ANTIGOS / n_lotes)
        if not vivo.get("antigos_em") or agora_ - iso(vivo["antigos_em"]) >= passo:
            i = vivo.get("prox_antigo", 0) % n_lotes
            lote = lote + antigos[i * 50:(i + 1) * 50]
            vivo["prox_antigo"] = i + 1
            vivo["antigos_em"] = agora_.isoformat()
    vivo["tentado"] = agora_.isoformat()
    vivo["videos"] = len(ids)
    try:
        novos = fontes.youtube_stats(lote)
        vivo["erro"] = None
    except Exception as e:
        vivo["erro"] = str(e)[:300]
        if "quota" in str(e).lower():
            uso["pontos"] = YT_COTA + 500  # cota acabou: para ate zerar
        vivo["uso"] = uso
        store.put("yt_vivo", vivo)
        return True, False
    uso["pontos"] += math.ceil(len(set(lote)) / 50)
    dados = vivo.get("dados") or {}
    mudou = any(dados.get(k) != v for k, v in novos.items())
    dados.update(novos)
    vivo.update(dados=dados, uso=uso)
    if mudou:
        vivo["mudou_em"] = agora_.isoformat()
    store.put("yt_vivo", vivo)
    return True, mudou


# ------------------------------------------------------------------ Instagram ao vivo
IG_MIN, IG_MAX, IG_INICIAL = 20, 600, 30   # segundos entre leituras de cada conta
IG_PAUSA_LIMITE = timedelta(minutes=30)
IG_ANTIGOS_A_CADA = timedelta(minutes=30)  # posts alem dos 50 mais recentes: 1 pagina a cada 30 min
IG_RENOVAR_A_CADA = timedelta(days=7)      # token dura 60 dias; renova toda semana


def _ig_ajusta(c, uso):
    """Mais rapido quando sobra limite, mais devagar quando a Meta diz que esta perto do fim."""
    c["uso"] = uso
    iv = c.get("intervalo") or IG_INICIAL
    if uso >= 90:
        c["pausa_ate"] = (agora() + IG_PAUSA_LIMITE).isoformat()
        iv = IG_MAX
    elif uso >= 75:
        iv *= 2
    elif uso >= 50:
        iv *= 1.5
    elif uso < 25:
        iv *= 0.8
    c["intervalo"] = round(min(IG_MAX, max(IG_MIN, iv)))


def _ig_le_conta(proj, c, dados, forcar):
    """Le uma conta se estiver na hora. Devolve (leu, mudou)."""
    agora_ = agora()
    if c.get("pausa_ate") and agora_ < iso(c["pausa_ate"]) and not forcar:
        return False, False
    if not forcar and c.get("lido_em") and agora_ - iso(c["lido_em"]) < timedelta(seconds=c.get("intervalo") or IG_INICIAL):
        return False, False
    c["lido_em"] = agora_.isoformat()
    met = c.get("metricas") or fontes.IG_MET_REELS
    if met == fontes.IG_MET_NENHUMA and (not c.get("sem_insights_em") or agora_ - iso(c["sem_insights_em"]) >= timedelta(hours=6)):
        met = fontes.IG_MET_REELS   # de 6 em 6 h tenta de novo as metricas (a Meta pode ter liberado)
    paginas = [None]
    if c.get("cursor") and (not c.get("antigos_em") or agora_ - iso(c["antigos_em"]) >= IG_ANTIGOS_A_CADA):
        paginas.append(c["cursor"])
        c["antigos_em"] = agora_.isoformat()
    mudou = False
    try:
        for pg in paginas:
            itens, prox, uso = fontes.ig_midias(c["token"], met, pg, c.get("ig_id"))
            _ig_ajusta(c, uso)
            if pg is None and not c.get("cursor"):
                c["cursor"] = prox          # comeca o rodizio das paginas antigas
            elif pg is not None:
                c["cursor"] = prox          # proxima pagina antiga (None = volta ao inicio)
            for it in itens:
                reg = {**it["m"], "_q": it["quando"], "_p": proj}
                if dados.get(it["codigo"]) != reg:
                    dados[it["codigo"]] = reg
                    mudou = True
            if pg is None:
                c["midias"] = len(itens)
        c["metricas"] = met
        c["erro"] = None if met != fontes.IG_MET_NENHUMA else \
            "Sem permissão para views/alcance (instagram_manage_insights): lendo só curtidas e comentários."
    except fontes.LimiteIG as e:
        c.update(erro=str(e)[:200], pausa_ate=(agora_ + IG_PAUSA_LIMITE).isoformat(), intervalo=IG_MAX)
    except fontes.TokenIG as e:
        c.update(erro=str(e)[:200] + " Gere um token novo e cole em Integrações.",
                 pausa_ate=(agora_ + timedelta(hours=1)).isoformat())
    except fontes.FonteErro as e:
        msg = str(e)
        if ("(#10)" in msg or "permission" in msg.lower()) and met != fontes.IG_MET_NENHUMA:
            # app sem permissao de insights (instagram_manage_insights): le so curtidas e comentarios
            c.update(metricas=fontes.IG_MET_NENHUMA, sem_insights_em=agora_.isoformat(), lido_em=None)
            c["erro"] = ("Sem permissão para views/alcance (instagram_manage_insights). Lendo só curtidas e comentários; "
                         "o app tenta de novo a cada 6 h.")
        elif "metric" in msg.lower() and met != fontes.IG_MET_BASICO:
            c["metricas"] = fontes.IG_MET_BASICO   # conta sem Reels ou metrica nao aceita: usa o basico
            c["erro"] = msg[:200]
        else:
            c["erro"] = msg[:200]
    except Exception as e:
        c["erro"] = f"{type(e).__name__}: {str(e)[:150]}"
    # renova o token toda semana (vale 60 dias a partir da renovacao). O token do Login unificado
    # nao usa essa renovacao: a validade e a escolhida na configuracao da Meta.
    if c.get("token") and fontes.ig_tipo(c["token"]) == "instagram" and (not c.get("token_em") or agora_ - iso(c["token_em"]) >= IG_RENOVAR_A_CADA) \
            and not (c.get("erro") or "").startswith("Token"):
        try:
            novo, exp = fontes.ig_renovar(c["token"])
            c.pop("erro_renovar", None)
            c.update(token=novo, token_em=agora_.isoformat(),
                     expira=(agora_ + timedelta(seconds=exp or 5184000)).isoformat())
        except Exception as e:
            c["erro_renovar"] = str(e)[:200]
            c["token_em"] = (agora_ - IG_RENOVAR_A_CADA + timedelta(days=1)).isoformat()  # tenta de novo amanha
    return True, mudou


def atualizar_instagram(forcar=False):
    """Le as contas do Instagram que estiverem na hora. Devolve (leu, mudou, menor_intervalo)."""
    ig = store.get("ig_vivo", {}) or {}
    contas = {p: c for p, c in (ig.get("contas") or {}).items() if c.get("token")}
    if not contas:
        return False, False, None
    dados = ig.get("dados") or {}
    leu = mudou = False
    for proj, c in contas.items():
        l_, m_ = _ig_le_conta(proj, c, dados, forcar)
        leu, mudou = leu or l_, mudou or m_
    if leu:
        ig["contas"].update(contas)
        ig["dados"] = dados
        if mudou:
            ig["mudou_em"] = agora().isoformat()
        store.put("ig_vivo", ig)
    return leu, mudou, min(c.get("intervalo") or IG_INICIAL for c in contas.values())


def ig_dados():
    return (store.get("ig_vivo", {}) or {}).get("dados") or {}


# ------------------------------------------------------------------ TikTok (Research API)
# 1.000 pedidos/dia (zera a meia-noite UTC). 1 pedido traz ate 100 videos das 5 contas juntas, dos
# ultimos 30 dias. Os mais antigos (ate 180 dias) entram em rodizio, uma janela de 30 dias a cada 2 h.
TT_COTA = 900
TT_MIN = 120               # segundos entre leituras (a Research API atualiza devagar)
TT_MAX_PAGINAS = 5         # ate 500 videos por janela
TT_JANELAS = 5             # janelas antigas: 30-60, 60-90 ... 150-180 dias
TT_ANTIGOS_A_CADA = timedelta(hours=2)


def tt_intervalo(pedidos_por_leitura=1):
    return max(TT_MIN, math.ceil(86400 * max(1, pedidos_por_leitura) / TT_COTA))


def _tt_mapa(tt):
    """{usuario_tiktok: perfil}. Usa o @ digitado em Integracoes; sem ele, o @ dos links da Buffer."""
    mapa = {}
    manuais = tt.get("usuarios") or {}
    for proj in PROJETOS:
        user = (manuais.get(proj) or "").strip().lstrip("@").lower()
        if not user:
            achados = {}
            for p in (store.get(f"posts:{proj}", {}) or {}).get("posts", {}).values():
                u = fontes.tiktok_usuario(p.get("link")) if p.get("rede") == "tiktok" else None
                if u:
                    achados[u] = achados.get(u, 0) + 1
            user = max(achados, key=achados.get) if achados else ""
        if user:
            mapa[user] = proj
    return mapa


def atualizar_tiktok(forcar=False):
    """Le views/curtidas/comentarios/compartilhamentos das 5 contas. Devolve (leu, mudou, intervalo)."""
    if not fontes.tiktok_ok():
        return False, False, None
    tt = store.get("tt_vivo", {}) or {}
    mapa = _tt_mapa(tt)
    if tt.get("mapa") != mapa:
        tt["mapa"] = mapa
        store.put("tt_vivo", tt)
    if not mapa:
        return False, False, None
    agora_ = agora()
    hoje = agora_.date()
    iv = tt_intervalo(tt.get("pedidos_recentes") or 1)
    uso = tt.get("uso") or {}
    if uso.get("dia") != hoje.isoformat():
        uso = {"dia": hoje.isoformat(), "pedidos": 0}
    if tt.get("pausa_ate") and iso(tt["pausa_ate"]) > agora_:
        return False, False, iv
    if not forcar and tt.get("tentado") and agora_ - iso(tt["tentado"]) < timedelta(seconds=iv):
        return False, False, iv
    if uso["pedidos"] >= TT_COTA:
        return False, False, iv
    janelas = [0]
    if not tt.get("antigos_em") or agora_ - iso(tt["antigos_em"]) >= TT_ANTIGOS_A_CADA:
        k = tt.get("prox_janela", 0) % TT_JANELAS + 1
        janelas.append(k)
        tt["prox_janela"] = k
        tt["antigos_em"] = agora_.isoformat()
    tt["tentado"] = agora_.isoformat()
    dados = tt.get("dados") or {}
    mudou = False
    try:
        for k in janelas:
            fim = hoje - timedelta(days=30 * k)
            inicio = fim - timedelta(days=29)
            cursor = sid = None
            pedidos = 0
            while pedidos < TT_MAX_PAGINAS:
                itens, cursor, sid, mais = fontes.tiktok_videos(sorted(mapa), inicio, fim, cursor, sid)
                pedidos += 1
                uso["pedidos"] += 1
                for it in itens:
                    reg = {**it["m"], "_q": it["quando"], "_p": mapa.get(it["user"])}
                    if dados.get(it["id"]) != reg:
                        dados[it["id"]] = reg
                        mudou = True
                if not mais:
                    break
            if k == 0:
                tt["pedidos_recentes"] = pedidos
                tt["videos"] = sum(1 for d in dados.values() if d.get("_q") and iso(d["_q"]).date() >= inicio)
        tt["erro"] = None
    except fontes.LimiteTT as e:
        amanha = datetime.combine(hoje + timedelta(days=1), datetime.min.time(), timezone.utc)
        tt.update(erro=str(e), pausa_ate=amanha.isoformat())
        uso["pedidos"] = max(uso["pedidos"], TT_COTA)
    except fontes.FonteErro as e:
        tt["erro"] = str(e)[:300]
    except Exception as e:
        tt["erro"] = f"{type(e).__name__}: {str(e)[:150]}"
    tt.update(dados=dados, uso=uso)
    if mudou:
        tt["mudou_em"] = agora_.isoformat()
    store.put("tt_vivo", tt)
    return True, mudou, tt_intervalo(tt.get("pedidos_recentes") or 1)


def tt_dados():
    return (store.get("tt_vivo", {}) or {}).get("dados") or {}


# ------------------------------------------------------------------ historico diario
def _inicio_por_publicacao(ini, itens, primeiro_dia):
    """Divide o 1o retrato por dia de publicacao dos posts. Um video postado hoje valia 0 ontem, entao
    a base de "ontem/semana/mes" so inclui os posts que ja existiam nessa data. Quando o retrato ja
    existia (sem esta divisao), reparte o total da rede entre os posts publicados ate o 1o dia,
    proporcionalmente as views de hoje."""
    pd = {}
    for r in REDES:
        cand = [(d, m) for rr, d, m in itens if rr == r and d <= primeiro_dia]
        for k in HIST:
            alvo = (ini.get(r) or {}).get(k, 0) or 0
            if not alvo:
                continue
            if not cand:
                pd.setdefault(primeiro_dia, {}).setdefault(r, {})[k] = alvo
                continue
            pesos = [(m.get(k) if isinstance(m.get(k), (int, float)) else 0) for _, m in cand]
            soma = sum(pesos)
            for (d, _), w in zip(cand, pesos):
                parte = alvo * (w / soma if soma else 1 / len(cand))
                pd.setdefault(d, {}).setdefault(r, {})
                pd[d][r][k] = pd[d][r].get(k, 0) + parte
    return pd


def _historico(yt_dados, ig=None, tt=None):
    """Total acumulado por perfil e rede, 1 linha por dia (o ultimo valor do dia fica).
    Mistura Buffer (Instagram/TikTok, 1x por dia) com YouTube ao vivo. Guarda 2 anos."""
    hist = store.get("historico", {}) or {}
    base = store.get("historico_base", {}) or {}
    dia = agora().astimezone(TZ).date().isoformat()
    dia_b = dia_buffer().isoformat()
    mudou = base_mudou = False
    for proj in PROJETOS:
        posts = (store.get(f"posts:{proj}", {}) or {}).get("posts", {})
        if not posts:
            continue
        tot = {r: {k: 0 for k in HIST} for r in REDES}
        itens = []   # (rede, dia de publicacao, metricas) de cada post
        for p in posts.values():
            if p.get("status") != "sent" or p.get("rede") not in tot:
                continue
            m, _ = do_post(p, yt_dados, ig, proj, tt)
            for k in HIST:
                if isinstance(m.get(k), (int, float)):
                    tot[p["rede"]][k] += m[k]
            try:
                quando = iso(p.get("sentAt") or p.get("dueAt"))
                d_pub = quando.astimezone(TZ).date().isoformat() if quando else dia
            except (ValueError, TypeError):
                d_pub = dia
            itens.append((p["rede"], d_pub, m))
        hp = hist.setdefault(proj, {})
        bp = base.setdefault(proj, {})
        if dia not in bp:   # 1o retrato do dia: base para "hoje" enquanto nao existe o dia anterior
            bp[dia] = tot
            bp.setdefault("_inicio", tot)   # 1o retrato de todos: base da semana/mes ate existir historico
            for velho in sorted(k for k in bp if not k.startswith("_"))[:-3]:
                del bp[velho]
            base_mudou = True
        if "_inicio" in bp and "_inicio_pd" not in bp:
            bp["_inicio_pd"] = _inicio_por_publicacao(bp["_inicio"], itens, min(hp) if hp else dia)
            base_mudou = True
        # YouTube grava no dia do calendario; Instagram/TikTok no dia da Buffer (a medicao das 3h23
        # fecha o dia anterior). Dia novo nasce como copia do retrato completo.
        for k_ in {dia, dia_b}:
            if k_ not in hp:
                hp[k_] = {r: dict(v) for r, v in tot.items()}
                mudou = True
        for r in REDES:
            k_ = dia_b if r in REDES_BUFFER else dia
            if hp[k_].get(r) != tot[r]:
                hp[k_][r] = dict(tot[r])
                mudou = True
        for velho in sorted(hp)[:-730]:
            del hp[velho]
    if mudou:
        store.put("historico", hist)
    if base_mudou:
        store.put("historico_base", base)


# ------------------------------------------------------------------ tudo
def ciclo(so=None, forcar=False):
    """Uma rodada: Buffer + Kiwify (a cada 3 min) e YouTube (o mais rapido que a cota deixa).
    Devolve (avisos_novos, versao_dos_dados, segundos_ate_a_proxima)."""
    n = 0
    vivo = store.get("yt_vivo", {}) or {}
    ultimo = store.get("sync_em")
    ids_mudaram = False
    if (forcar or not ultimo or agora() - iso(ultimo) >= BUFFER_A_CADA) and store.trava("sync", 110):
        try:
            for proj in PROJETOS:
                if so and proj != so:
                    continue
                n += atualizar_posts(proj)
            n += atualizar_vendas()
            if not so:
                ultimo = agora().isoformat()
                store.put("sync_em", ultimo)
            ids = _ids_youtube()
            if ids != vivo.get("ids"):
                vivo["ids"] = ids
                ids_mudaram = True
            leu_buffer = True
        finally:
            store.soltar("sync")
    else:
        leu_buffer = False
    try:
        leu, _ = atualizar_youtube(vivo, forcar)
    except Exception:
        log.exception("youtube falhou")
        leu = False
    if ids_mudaram and not leu:
        store.put("yt_vivo", vivo)
    if leu_buffer:   # retrato do dia depois de ler Buffer e YouTube, para nao gravar o YouTube zerado
        try:
            _historico(vivo.get("dados"), ig_dados(), tt_dados())
        except Exception:
            log.exception("historico falhou")
    iv_ig = iv_tt = None
    try:
        if "instagram" in AO_VIVO:   # Instagram e TikTok vem da Buffer; a leitura direta so roda se ligada
            _, _, iv_ig = atualizar_instagram(forcar)
    except Exception:
        log.exception("instagram falhou")
    try:
        if "tiktok" in AO_VIVO:
            _, _, iv_tt = atualizar_tiktok(forcar)
    except Exception:
        log.exception("tiktok falhou")
    ig_em = (store.get("ig_vivo", {}) or {}).get("mudou_em")
    tt_em = (store.get("tt_vivo", {}) or {}).get("mudou_em")
    tem_yt = bool(env("YOUTUBE_API_KEY") and vivo.get("ids"))
    opcoes = [x for x in (yt_intervalo(len(vivo.get("ids") or [])) if tem_yt else None, iv_ig, iv_tt) if x]
    intervalo = min(opcoes) if opcoes else 30
    return n, f"{ultimo}|{vivo.get('mudou_em')}|{ig_em}|{tt_em}", intervalo


def atualizar_tudo(so=None, forcar=False):
    """Usado pelo cron e por Integracoes. Retorna quantos avisos novos."""
    return ciclo(so, forcar)[0]
