"""Conexoes proprias do Auditoria com YouTube (Google OAuth), Instagram (Meta) e TikTok (Login Kit).

Serve para duas coisas, sem passar pela Buffer:
- publicar videos agendados (YouTube Shorts, Instagram Reels e Stories, TikTok);
- ler os posts de cada conta com as metricas, direto das APIs oficiais.

O video fica no Vercel Blob (o navegador envia direto para la). Daqui ele e lido em partes:
o Instagram baixa sozinho pela URL publica; YouTube e TikTok recebem o arquivo em pedacos.
"""
import base64
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import requests

from . import store
from .config import ARROBAS, PROJETOS, env
from .fontes import FB_API, IG_API, FonteErro, LimiteIG, TokenIG, ig_tipo

MB = 1024 * 1024


class PublicarErro(FonteErro):
    """Erro definitivo ou que pede acao (token, permissao, arquivo)."""


class Pendente(Exception):
    """A etapa ainda esta em andamento do lado da rede: tentar de novo no proximo ciclo."""


def _agora():
    return datetime.now(timezone.utc)


def _json(r, quem):
    try:
        return r.json()
    except ValueError:
        raise FonteErro(f"{quem} {r.status_code}: resposta inválida ({r.text[:150]})")


# ------------------------------------------------------------------ conexoes (store)
# yt_conn / tt_conn: {proj: {...tokens e dados da conta...}}. Instagram continua em ig_vivo["contas"].
def conexoes(rede):
    if rede == "instagram":
        return {p: c for p, c in ((store.get("ig_vivo", {}) or {}).get("contas") or {}).items() if c.get("token")}
    return store.get("yt_conn" if rede == "youtube" else "tt_conn", {}) or {}


def _salvar_conn(rede, proj, dados):
    chave = "yt_conn" if rede == "youtube" else "tt_conn"
    tudo = store.get(chave, {}) or {}
    if dados is None:
        tudo.pop(proj, None)
    else:
        tudo[proj] = dados
    store.put(chave, tudo)


def desconectar(rede, proj):
    if rede == "instagram":
        ig = store.get("ig_vivo", {}) or {}
        (ig.get("contas") or {}).pop(proj, None)
        store.put("ig_vivo", ig)
    else:
        _salvar_conn(rede, proj, None)


def ligado(rede, proj):
    return proj in conexoes(rede)


def _limpo(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def perfil_do_arroba(usuario):
    """Perfil do app que tem esse @ (ou nome parecido)."""
    u = _limpo(usuario)
    for p, arrobas in ARROBAS.items():
        if any(u == _limpo(a) for a in arrobas):
            return p
    for p, P in PROJETOS.items():
        n = _limpo(P["nome"])
        if u and (u in n or n in u):
            return p
    return None


# ------------------------------------------------------------------ Vercel Blob (onde o video fica)
BLOB_API = "https://vercel.com/api/blob"
BLOB_VERSAO = "13"
TIPOS_VIDEO = ["video/mp4", "video/quicktime", "video/webm", "video/x-m4v"]


def blob_ok():
    return env("BLOB_READ_WRITE_TOKEN").startswith("vercel_blob_rw_")


def _blob_loja(token):
    partes = token.split("_")
    return partes[3] if len(partes) > 3 else ""


def blob_token_cliente(pathname, max_bytes=1024 * MB):
    """Token de uso unico (1 h) para o navegador enviar o video direto para o Blob (sem passar pelo
    app, que no Vercel aceita no maximo 4,5 MB por pedido). Mesmo formato do pacote @vercel/blob."""
    rw = env("BLOB_READ_WRITE_TOKEN")
    loja = _blob_loja(rw)
    if not loja:
        raise PublicarErro("BLOB_READ_WRITE_TOKEN ausente ou inválido. Crie um Blob Store no Vercel (Storage).")
    carga = {"pathname": pathname, "maximumSizeInBytes": int(max_bytes), "allowedContentTypes": TIPOS_VIDEO,
             "addRandomSuffix": True, "validUntil": int((time.time() + 3600) * 1000)}
    payload = base64.b64encode(json.dumps(carga, separators=(",", ":")).encode()).decode()
    assinatura = hmac.new(rw.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"vercel_blob_client_{loja}_" + base64.b64encode(f"{assinatura}.{payload}".encode()).decode()


def blob_apagar(urls):
    rw = env("BLOB_READ_WRITE_TOKEN")
    urls = [u for u in urls if u]
    if not (rw and urls):
        return
    r = requests.post(f"{BLOB_API}/delete", json={"urls": urls}, timeout=30,
                      headers={"authorization": f"Bearer {rw}", "x-api-version": BLOB_VERSAO,
                               "x-vercel-blob-store-id": _blob_loja(rw), "content-type": "application/json"})
    if r.status_code >= 400:
        raise FonteErro(f"Blob delete {r.status_code}: {r.text[:200]}")


def blob_tamanho(url):
    r = requests.head(url, timeout=20, allow_redirects=True)
    if r.status_code >= 400:
        raise PublicarErro(f"O vídeo não está mais disponível ({r.status_code}). Envie de novo.")
    return int(r.headers.get("Content-Length") or 0)


def blob_trecho(url, inicio, fim):
    """Bytes [inicio, fim] (inclusivo) do video guardado no Blob."""
    r = requests.get(url, headers={"Range": f"bytes={inicio}-{fim}"}, timeout=60)
    if r.status_code not in (200, 206):
        raise FonteErro(f"Leitura do vídeo falhou ({r.status_code}).")
    dados = r.content
    if r.status_code == 200 and (inicio or len(dados) > fim - inicio + 1):
        dados = dados[inicio:fim + 1]
    return dados


# ------------------------------------------------------------------ YouTube (Google OAuth)
G_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
G_TOKEN = "https://oauth2.googleapis.com/token"
G_ESCOPOS = " ".join(["https://www.googleapis.com/auth/youtube.upload",
                      "https://www.googleapis.com/auth/youtube.readonly",
                      "https://www.googleapis.com/auth/yt-analytics.readonly"])
YT_DATA = "https://www.googleapis.com/youtube/v3"
YT_UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
YT_ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"
YT_PARTE = 16 * MB   # multiplo de 256 KB


def google_ok():
    return bool(env("GOOGLE_CLIENT_ID") and env("GOOGLE_CLIENT_SECRET"))


def google_url(redirect, state):
    return G_AUTH + "?" + urlencode({"client_id": env("GOOGLE_CLIENT_ID"), "redirect_uri": redirect,
                                     "response_type": "code", "scope": G_ESCOPOS, "access_type": "offline",
                                     "prompt": "consent select_account", "include_granted_scopes": "true",
                                     "state": state})


def google_conectar(proj, code, redirect):
    r = requests.post(G_TOKEN, timeout=20, data={"code": code, "client_id": env("GOOGLE_CLIENT_ID"),
                                                 "client_secret": env("GOOGLE_CLIENT_SECRET"),
                                                 "redirect_uri": redirect, "grant_type": "authorization_code"})
    j = _json(r, "Google")
    if not j.get("access_token"):
        raise PublicarErro(f"Google recusou o login: {j.get('error_description') or j.get('error')}")
    if not j.get("refresh_token"):
        raise PublicarErro("O Google não devolveu o refresh_token. Tente de novo (o app pede o consentimento outra vez).")
    canal = _yt_canal(j["access_token"])
    _salvar_conn("youtube", proj, {"refresh": j["refresh_token"], "access": j["access_token"],
                                   "expira": time.time() + int(j.get("expires_in") or 3600),
                                   "canal_id": canal["id"], "canal": canal["titulo"], "uploads": canal["uploads"],
                                   "escopos": j.get("scope", ""), "conectado_em": _agora().isoformat()})
    return canal["titulo"]


def _yt_acesso(proj):
    c = (store.get("yt_conn", {}) or {}).get(proj)
    if not c:
        raise PublicarErro("YouTube não conectado neste perfil (Integrações › Conectar YouTube).")
    if c.get("access") and c.get("expira", 0) > time.time() + 120:
        return c["access"]
    r = requests.post(G_TOKEN, timeout=20, data={"client_id": env("GOOGLE_CLIENT_ID"),
                                                 "client_secret": env("GOOGLE_CLIENT_SECRET"),
                                                 "refresh_token": c["refresh"], "grant_type": "refresh_token"})
    j = _json(r, "Google")
    if not j.get("access_token"):
        c["erro"] = "Login do YouTube vencido ou revogado: conecte de novo em Integrações."
        _salvar_conn("youtube", proj, c)
        raise PublicarErro(c["erro"] + f" ({j.get('error')})")
    c.update(access=j["access_token"], expira=time.time() + int(j.get("expires_in") or 3600), erro=None)
    _salvar_conn("youtube", proj, c)
    return c["access"]


def _yt(metodo, url, proj, **kw):
    h = {**kw.pop("headers", {}), "Authorization": f"Bearer {_yt_acesso(proj)}"}
    r = requests.request(metodo, url, headers=h, timeout=kw.pop("timeout", 30), **kw)
    if r.status_code >= 400:
        try:
            e = r.json()["error"]
            msg = e.get("message") or str(e)
            motivo = ((e.get("errors") or [{}])[0]).get("reason", "")
        except Exception:
            msg, motivo = r.text[:200], ""
        if motivo in ("quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded"):
            raise Pendente(f"YouTube: limite atingido ({motivo}), tenta de novo mais tarde.")
        raise PublicarErro(f"YouTube {r.status_code}: {msg}"[:300])
    return r


def _yt_canal(access):
    r = requests.get(f"{YT_DATA}/channels", timeout=20, headers={"Authorization": f"Bearer {access}"},
                     params={"part": "snippet,contentDetails", "mine": "true"})
    j = _json(r, "YouTube")
    itens = j.get("items") or []
    if not itens:
        raise PublicarErro("Essa conta do Google não tem canal no YouTube (ou o canal escolhido não foi autorizado).")
    c = itens[0]
    return {"id": c["id"], "titulo": c["snippet"]["title"],
            "uploads": c["contentDetails"]["relatedPlaylists"]["uploads"]}


def yt_iniciar(proj, titulo, descricao, tamanho, publicar_em=None):
    """Abre o envio retomavel. publicar_em (datetime UTC) = o proprio YouTube publica na hora marcada."""
    status = {"privacyStatus": "public", "selfDeclaredMadeForKids": False}
    if publicar_em:
        status = {"privacyStatus": "private", "publishAt": publicar_em.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                  "selfDeclaredMadeForKids": False}
    corpo = {"snippet": {"title": (titulo or "Vídeo")[:100], "description": (descricao or "")[:4900], "categoryId": "22"},
             "status": status}
    r = _yt("POST", YT_UPLOAD, proj, params={"uploadType": "resumable", "part": "snippet,status"}, json=corpo,
            headers={"X-Upload-Content-Length": str(tamanho), "X-Upload-Content-Type": "video/mp4"})
    sessao = r.headers.get("Location")
    if not sessao:
        raise PublicarErro("YouTube não abriu o envio (sem Location).")
    return sessao


def yt_enviar_parte(proj, sessao, url_video, inicio, tamanho):
    """Envia um pedaco. Devolve (proximo_offset, video_id ou None)."""
    fim = min(inicio + YT_PARTE, tamanho) - 1
    dados = blob_trecho(url_video, inicio, fim)
    r = requests.put(sessao, data=dados, timeout=120,
                     headers={"Authorization": f"Bearer {_yt_acesso(proj)}", "Content-Length": str(len(dados)),
                              "Content-Range": f"bytes {inicio}-{fim}/{tamanho}"})
    if r.status_code == 308:
        faixa = r.headers.get("Range")   # "bytes=0-N"
        return (int(faixa.split("-")[-1]) + 1 if faixa else 0), None
    if r.status_code in (200, 201):
        return tamanho, _json(r, "YouTube").get("id")
    if r.status_code == 404:
        raise PublicarErro("A sessão de envio do YouTube expirou; o envio recomeça do zero.")
    raise FonteErro(f"YouTube envio {r.status_code}: {r.text[:200]}")


def yt_apagar(proj, video_id):
    _yt("DELETE", f"{YT_DATA}/videos", proj, params={"id": video_id})


def _iso_duracao(d):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return None
    dd, h, mi, s = (int(x or 0) for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + s


def yt_posts(proj):
    """Videos do canal (ate 100 mais recentes) com metricas. Custa ~3 pontos da cota por leitura."""
    c = (store.get("yt_conn", {}) or {}).get(proj) or {}
    if not c.get("uploads"):
        raise PublicarErro("Canal sem lista de envios.")
    ids, info, pagina = [], {}, None
    for _ in range(2):
        params = {"part": "snippet,contentDetails", "playlistId": c["uploads"], "maxResults": 50}
        if pagina:
            params["pageToken"] = pagina
        j = _yt("GET", f"{YT_DATA}/playlistItems", proj, params=params).json()
        for it in j.get("items") or []:
            vid = (it.get("contentDetails") or {}).get("videoId")
            if vid:
                ids.append(vid)
                info[vid] = {"titulo": (it.get("snippet") or {}).get("title") or ""}
        pagina = j.get("nextPageToken")
        if not pagina:
            break
    met = {}
    for i in range(0, len(ids), 50):
        j = _yt("GET", f"{YT_DATA}/videos", proj, params={"part": "statistics,contentDetails,status,snippet",
                                                          "id": ",".join(ids[i:i + 50])}).json()
        for it in j.get("items") or []:
            met[it["id"]] = it
    # analytics (tempo assistido, compartilhamentos): opcional, falha sem derrubar a leitura
    anal = {}
    try:
        hoje = _agora().date().isoformat()
        j = _yt("GET", YT_ANALYTICS, proj, params={
            "ids": "channel==MINE", "startDate": "2010-01-01", "endDate": hoje, "dimensions": "video",
            "metrics": "views,likes,comments,shares,averageViewDuration,estimatedMinutesWatched",
            "sort": "-views", "maxResults": 200}).json()
        cols = [h["name"] for h in j.get("columnHeaders") or []]
        for linha in j.get("rows") or []:
            anal[linha[0]] = dict(zip(cols, linha))
    except Exception:
        pass
    out = []
    for vid in ids:
        it = met.get(vid)
        if not it:
            continue
        st, cd, sn = it.get("statistics") or {}, it.get("contentDetails") or {}, it.get("snippet") or {}
        stt = it.get("status") or {}
        dur = _iso_duracao(cd.get("duration"))
        curto = dur is not None and dur <= 180
        m = {}
        for nome, campo in (("Views", "viewCount"), ("Likes", "likeCount"), ("Comments", "commentCount")):
            if campo in st:
                m[nome] = int(st[campo])
        a = anal.get(vid) or {}
        if a.get("shares") is not None:
            m["Shares"] = a["shares"]
        if a.get("averageViewDuration") is not None:
            m["Average watch time"] = a["averageViewDuration"]
        if a.get("estimatedMinutesWatched") is not None:
            m["Watch time"] = a["estimatedMinutesWatched"]
        privado = stt.get("privacyStatus") != "public"
        agendado = privado and stt.get("publishAt")
        out.append({"id": vid, "rede": "youtube", "tipo": "short" if curto else "video",
                    "status": "scheduled" if agendado else ("private" if privado else "sent"),
                    "sentAt": sn.get("publishedAt") if not agendado else None,
                    "dueAt": stt.get("publishAt") if agendado else None,
                    "link": f"https://youtube.com/shorts/{vid}" if curto else f"https://youtu.be/{vid}",
                    "texto": sn.get("title") or info.get(vid, {}).get("titulo"), "metricas": m})
    return out


# ------------------------------------------------------------------ Instagram (Meta)
META_ESCOPOS = ",".join(["instagram_basic", "instagram_content_publish", "instagram_manage_insights",
                         "pages_show_list", "pages_read_engagement", "business_management"])
META_VERSAO = "v21.0"


def meta_ok():
    return bool(env("META_APP_ID") and env("META_APP_SECRET"))


def meta_url(redirect, state):
    return f"https://www.facebook.com/{META_VERSAO}/dialog/oauth?" + urlencode({
        "client_id": env("META_APP_ID"), "redirect_uri": redirect, "state": state, "scope": META_ESCOPOS,
        "response_type": "code"})


def meta_conectar(code, redirect):
    """Login do Facebook: troca o code por um token de longa duracao e liga cada Instagram ao perfil
    do app pelo @. Devolve [(perfil, @)] e [@ sem perfil]."""
    r = requests.get(f"{FB_API}/{META_VERSAO}/oauth/access_token", timeout=20, params={
        "client_id": env("META_APP_ID"), "client_secret": env("META_APP_SECRET"), "redirect_uri": redirect,
        "code": code})
    j = _json(r, "Meta")
    curto = j.get("access_token")
    if not curto:
        raise PublicarErro(f"Meta recusou o login: {(j.get('error') or {}).get('message') or j}"[:300])
    r = requests.get(f"{FB_API}/{META_VERSAO}/oauth/access_token", timeout=20, params={
        "grant_type": "fb_exchange_token", "client_id": env("META_APP_ID"),
        "client_secret": env("META_APP_SECRET"), "fb_exchange_token": curto})
    longo = _json(r, "Meta").get("access_token") or curto
    from .fontes import ig_conta
    contas = ig_conta(longo)
    ig = store.get("ig_vivo", {}) or {}
    ig.setdefault("contas", {})
    ligados, sobras = [], []
    for c in contas:
        p = perfil_do_arroba(c.get("username"))
        if not p:
            sobras.append(c.get("username"))
            continue
        ant = ig["contas"].get(p) or {}
        ig["contas"][p] = {**ant, "token": c.get("token") or longo, "user": c.get("username"), "ig_id": c.get("id"),
                           "tipo": ig_tipo(longo), "conectado_em": _agora().isoformat(),
                           "token_em": _agora().isoformat(), "erro": None, "pausa_ate": None}
        ligados.append((p, c.get("username")))
    store.put("ig_vivo", ig)
    return ligados, sobras


def _ig_base(token):
    return IG_API if ig_tipo(token) == "instagram" else FB_API


def _ig_conta(proj):
    c = conexoes("instagram").get(proj)
    if not c:
        raise PublicarErro("Instagram não conectado neste perfil (Integrações › Conectar Instagram).")
    return c, c.get("ig_id") or "me"


def _ig_pedido(metodo, caminho, token, dados=None):
    r = requests.request(metodo, _ig_base(token) + caminho, timeout=40,
                         params={"access_token": token, **({} if metodo == "POST" else (dados or {}))},
                         data=dados if metodo == "POST" else None)
    j = _json(r, "Instagram")
    if "error" in j:
        e = j["error"]
        cod, msg = e.get("code"), (e.get("error_user_msg") or e.get("message") or "")[:220]
        if cod in (4, 17, 32, 613, 80002) or e.get("error_subcode") == 2446079:
            raise Pendente(f"Limite da Meta atingido: {msg}")
        if cod == 190:
            raise TokenIG(f"Token do Instagram inválido ou vencido: {msg}")
        if cod in (10, 200) or "permission" in msg.lower():
            raise PublicarErro(f"Sem permissão na Meta ({cod}): {msg}. Conecte de novo marcando instagram_content_publish.")
        if cod == 9007 or e.get("error_subcode") == 2207027:
            raise Pendente("O Instagram ainda está processando o vídeo.")
        raise PublicarErro(f"Instagram {cod}: {msg}")
    return j


def ig_criar_container(proj, formato, video_url, legenda):
    c, conta = _ig_conta(proj)
    dados = {"video_url": video_url}
    if formato == "ig_story":
        dados["media_type"] = "STORIES"
    else:
        dados.update(media_type="REELS", caption=(legenda or "")[:2200], share_to_feed="true")
    return _ig_pedido("POST", f"/{conta}/media", c["token"], dados)["id"]


def ig_status_container(proj, cid):
    c, _ = _ig_conta(proj)
    j = _ig_pedido("GET", f"/{cid}", c["token"], {"fields": "status_code,status"})
    return j.get("status_code"), j.get("status")


def ig_publicar(proj, cid):
    c, conta = _ig_conta(proj)
    mid = _ig_pedido("POST", f"/{conta}/media_publish", c["token"], {"creation_id": cid})["id"]
    link = None
    try:
        link = _ig_pedido("GET", f"/{mid}", c["token"], {"fields": "permalink"}).get("permalink")
    except Exception:
        pass
    return mid, link


IG_MET_POST = ("views,reach,saved,shares,likes,comments,ig_reels_avg_watch_time,ig_reels_video_view_total_time",
               "views,reach,saved,shares,likes,comments", None)
IG_MET_STORY = ("views,reach,replies,shares,total_interactions", "reach,replies", None)


def _ig_lista(token, caminho, campos, metricas):
    ultimo = None
    for met in metricas:
        f = campos + (f",insights.metric({met})" if met else "")
        try:
            return _ig_pedido("GET", caminho, token, {"fields": f, "limit": 50}).get("data") or []
        except (PublicarErro, FonteErro) as e:
            ultimo = e
            if isinstance(e, TokenIG):
                raise
            continue
    raise ultimo


def _ig_ins(m):
    out = {}
    for i in ((m.get("insights") or {}).get("data") or []):
        if "total_value" in i:
            v = (i["total_value"] or {}).get("value")
        else:
            vals = i.get("values") or []
            v = vals[0].get("value") if vals else None
        if isinstance(v, (int, float)):
            out[i.get("name")] = v
    return out


def ig_posts(proj):
    """Reels, posts do feed e stories da conta, com metricas. Stories so aparecem nas primeiras 24 h:
    o sync guarda cada um assim que ve, com o ultimo numero lido."""
    c, conta = _ig_conta(proj)
    tok = c["token"]
    caminho = "/me" if conta == "me" else f"/{conta}"
    out = []
    itens = _ig_lista(tok, f"{caminho}/media",
                      "id,caption,permalink,timestamp,media_product_type,media_type,like_count,comments_count",
                      IG_MET_POST)
    for m in itens:
        ins = _ig_ins(m)
        met = {}
        for nome, campo in (("Views", "views"), ("Reach", "reach"), ("Saves", "saved"), ("Shares", "shares")):
            if campo in ins:
                met[nome] = ins[campo]
        cur, com = m.get("like_count", ins.get("likes")), m.get("comments_count", ins.get("comments"))
        if isinstance(cur, (int, float)):
            met["Likes"] = cur
        if isinstance(com, (int, float)):
            met["Comments"] = com
        if "ig_reels_avg_watch_time" in ins:
            met["Average watch time"] = round(ins["ig_reels_avg_watch_time"] / 1000, 1)
        if "ig_reels_video_view_total_time" in ins:
            met["Watch time"] = round(ins["ig_reels_video_view_total_time"] / 60000, 1)
        tipo = {"REELS": "reel", "STORY": "story"}.get(m.get("media_product_type"), "post")
        out.append({"id": m["id"], "rede": "instagram", "tipo": tipo, "status": "sent", "sentAt": m.get("timestamp"),
                    "link": m.get("permalink"), "texto": m.get("caption"), "metricas": met})
    try:
        stories = _ig_lista(tok, f"{caminho}/stories", "id,permalink,timestamp,media_type", IG_MET_STORY)
    except TokenIG:
        raise
    except Exception:
        stories = []
    for s in stories:
        ins = _ig_ins(s)
        met = {}
        for nome, campo in (("Views", "views"), ("Reach", "reach"), ("Replies", "replies"), ("Shares", "shares"),
                            ("Interactions", "total_interactions")):
            if campo in ins:
                met[nome] = ins[campo]
        out.append({"id": s["id"], "rede": "instagram", "tipo": "story", "status": "sent", "sentAt": s.get("timestamp"),
                    "link": s.get("permalink"), "texto": "Story", "metricas": met})
    return out


# ------------------------------------------------------------------ TikTok (Login Kit + Content Posting)
TT_API = "https://open.tiktokapis.com/v2"
TT_AUTH = "https://www.tiktok.com/v2/auth/authorize/"
TT_ESCOPOS = "user.info.basic,video.list,video.publish"


def tiktok_ok():
    return bool(env("TIKTOK_CLIENT_KEY") and env("TIKTOK_CLIENT_SECRET"))


def tt_url(redirect, state):
    return TT_AUTH + "?" + urlencode({"client_key": env("TIKTOK_CLIENT_KEY"), "scope": TT_ESCOPOS,
                                      "response_type": "code", "redirect_uri": redirect, "state": state})


def _tt_token(dados):
    r = requests.post(f"{TT_API}/oauth/token/", timeout=20, data=dados,
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    j = _json(r, "TikTok")
    if not j.get("access_token"):
        raise PublicarErro(f"TikTok recusou: {j.get('error_description') or j.get('error') or r.status_code}"[:300])
    return j


def tt_conectar(proj, code, redirect):
    j = _tt_token({"client_key": env("TIKTOK_CLIENT_KEY"), "client_secret": env("TIKTOK_CLIENT_SECRET"),
                   "code": code, "grant_type": "authorization_code", "redirect_uri": redirect})
    agora = time.time()
    c = {"access": j["access_token"], "expira": agora + int(j.get("expires_in") or 86400),
         "refresh": j.get("refresh_token"), "refresh_expira": agora + int(j.get("refresh_expires_in") or 0),
         "open_id": j.get("open_id"), "escopos": j.get("scope", ""), "conectado_em": _agora().isoformat()}
    try:
        r = requests.get(f"{TT_API}/user/info/", timeout=20, params={"fields": "open_id,display_name,avatar_url"},
                         headers={"Authorization": f"Bearer {c['access']}"})
        u = ((_json(r, "TikTok").get("data") or {}).get("user") or {})
        c["nome"] = u.get("display_name")
    except Exception:
        pass
    _salvar_conn("tiktok", proj, c)
    return c.get("nome") or "conta"


def _tt_acesso(proj):
    c = (store.get("tt_conn", {}) or {}).get(proj)
    if not c:
        raise PublicarErro("TikTok não conectado neste perfil (Integrações › Conectar TikTok).")
    if c.get("access") and c.get("expira", 0) > time.time() + 300:
        return c["access"]
    try:
        j = _tt_token({"client_key": env("TIKTOK_CLIENT_KEY"), "client_secret": env("TIKTOK_CLIENT_SECRET"),
                       "grant_type": "refresh_token", "refresh_token": c.get("refresh") or ""})
    except PublicarErro as e:
        c["erro"] = "Login do TikTok vencido: conecte de novo em Integrações."
        _salvar_conn("tiktok", proj, c)
        raise PublicarErro(c["erro"] + f" ({e})")
    agora = time.time()
    c.update(access=j["access_token"], expira=agora + int(j.get("expires_in") or 86400),
             refresh=j.get("refresh_token") or c.get("refresh"), erro=None)
    if j.get("refresh_expires_in"):
        c["refresh_expira"] = agora + int(j["refresh_expires_in"])
    _salvar_conn("tiktok", proj, c)
    return c["access"]


def _tt(caminho, proj, corpo=None, params=None):
    r = requests.post(f"{TT_API}{caminho}", timeout=40, params=params, json=corpo or {},
                      headers={"Authorization": f"Bearer {_tt_acesso(proj)}",
                               "Content-Type": "application/json; charset=UTF-8"})
    j = _json(r, "TikTok")
    e = j.get("error") or {}
    cod = e.get("code") or ("ok" if r.status_code == 200 else str(r.status_code))
    if cod == "ok":
        return j.get("data") or {}
    if cod in ("rate_limit_exceeded", "spam_risk_too_many_posts", "spam_risk_too_many_pending_share") or r.status_code == 429:
        raise Pendente(f"TikTok: limite atingido ({cod}).")
    if cod == "scope_not_authorized":
        raise PublicarErro("TikTok: falta permissão (video.publish / video.list). Conecte de novo em Integrações.")
    if cod == "unaudited_client_can_only_post_to_private_accounts":
        raise PublicarErro("TikTok: app ainda não aprovado na auditoria; só posta em conta privada.")
    raise PublicarErro(f"TikTok {cod}: {e.get('message') or ''}"[:300])


def tt_iniciar(proj, titulo, tamanho):
    """Abre a postagem direta (FILE_UPLOAD). Devolve publish_id, upload_url, tamanho do pedaco e a privacidade usada."""
    info = _tt("/post/publish/creator_info/query/", proj)
    opcoes = info.get("privacy_level_options") or ["SELF_ONLY"]
    priv = "PUBLIC_TO_EVERYONE" if "PUBLIC_TO_EVERYONE" in opcoes else opcoes[0]
    if tamanho <= 64 * MB:
        pedaco, total = tamanho, 1
    else:
        pedaco = 10 * MB
        total = tamanho // pedaco
    d = _tt("/post/publish/video/init/", proj, {
        "post_info": {"title": (titulo or "")[:2200], "privacy_level": priv, "disable_duet": False,
                      "disable_comment": False, "disable_stitch": False},
        "source_info": {"source": "FILE_UPLOAD", "video_size": tamanho, "chunk_size": pedaco,
                        "total_chunk_count": total}})
    return {"publish_id": d["publish_id"], "upload_url": d["upload_url"], "pedaco": pedaco, "total": total,
            "privacidade": priv}


def tt_enviar_parte(upload_url, url_video, n, pedaco, total, tamanho):
    """Envia o pedaco n (0..total-1); o ultimo leva o resto do arquivo."""
    inicio = n * pedaco
    fim = tamanho - 1 if n == total - 1 else inicio + pedaco - 1
    dados = blob_trecho(url_video, inicio, fim)
    r = requests.put(upload_url, data=dados, timeout=120,
                     headers={"Content-Type": "video/mp4", "Content-Length": str(len(dados)),
                              "Content-Range": f"bytes {inicio}-{fim}/{tamanho}"})
    if r.status_code not in (200, 201, 206):
        raise FonteErro(f"TikTok envio {r.status_code}: {r.text[:200]}")


def tt_status(proj, publish_id):
    d = _tt("/post/publish/status/fetch/", proj, {"publish_id": publish_id})
    ids = d.get("publicaly_available_post_id") or d.get("publicly_available_post_id") or []
    return d.get("status"), (str(ids[0]) if ids else None), d.get("fail_reason")


def tt_posts(proj):
    """Videos da conta (ate 60 mais recentes) com metricas (Display API)."""
    out, cursor = [], None
    campos = "id,title,video_description,create_time,share_url,view_count,like_count,comment_count,share_count,duration"
    for _ in range(3):
        corpo = {"max_count": 20}
        if cursor:
            corpo["cursor"] = cursor
        d = _tt("/video/list/", proj, corpo, params={"fields": campos})
        for v in d.get("videos") or []:
            m = {}
            for nome, campo in (("Views", "view_count"), ("Likes", "like_count"), ("Comments", "comment_count"),
                                ("Shares", "share_count")):
                if isinstance(v.get(campo), (int, float)):
                    m[nome] = v[campo]
            quando = datetime.fromtimestamp(v["create_time"], timezone.utc).isoformat() if v.get("create_time") else None
            out.append({"id": str(v["id"]), "rede": "tiktok", "tipo": "video", "status": "sent", "sentAt": quando,
                        "link": v.get("share_url"), "texto": v.get("title") or v.get("video_description"),
                        "metricas": m})
        if not d.get("has_more"):
            break
        cursor = d.get("cursor")
    return out


# ------------------------------------------------------------------ leitura unica por rede
LER = {"youtube": yt_posts, "instagram": ig_posts, "tiktok": tt_posts}
