"""Clientes da Buffer (posts e metricas) e da Kiwify (vendas e webhook)."""
import json
import re
import time
from datetime import datetime, timedelta, timezone

import requests

from . import store
from .config import CUPOM_PROJ, PROJETOS, env

# ------------------------------------------------------------------ Buffer
BUFFER_API = "https://api.buffer.com"
CAMPOS_POST = ("id status dueAt sentAt externalLink channelService text "
               "metadata { ... on InstagramPostMetadata { type } ... on TiktokPostMetadata { type } "
               "... on YoutubePostMetadata { type } } "
               "metricsUpdatedAt metrics { name value unit }")


class FonteErro(RuntimeError):
    pass


def _gql(chave, query, variaveis=None):
    for _ in range(3):
        r = requests.post(BUFFER_API, json={"query": query, "variables": variaveis or {}},
                          headers={"Authorization": f"Bearer {chave}"}, timeout=40)
        if r.status_code == 429:
            time.sleep(min(int(r.headers.get("Retry-After", "5")), 10))
            continue
        if r.status_code == 401:
            raise FonteErro("Chave da Buffer invalida (401).")
        r.raise_for_status()
        j = r.json()
        if j.get("errors"):
            raise FonteErro(str(j["errors"])[:300])
        return j["data"]
    raise FonteErro("Buffer: limite de requisicoes atingido, tente mais tarde.")


# ------------------------------------------------------------------ YouTube (numeros ao vivo)
YT_API = "https://www.googleapis.com/youtube/v3/videos"
_YT_ID = re.compile(r"(?:youtu\.be/|/shorts/|/live/|/embed/|[?&]v=)([A-Za-z0-9_-]{11})")


def youtube_id(link):
    m = _YT_ID.search(link or "")
    return m.group(1) if m else None


def youtube_stats(ids):
    """{id: {"views", "curtidas", "comentarios"}} direto da API do YouTube (atraso de minutos).
    Custa 1 ponto da cota diaria (10.000 gratis) a cada 50 videos."""
    chave = env("YOUTUBE_API_KEY")
    if not chave or not ids:
        return {}
    out = {}
    ids = sorted(set(ids))
    for i in range(0, len(ids), 50):
        r = requests.get(YT_API, params={"part": "statistics", "id": ",".join(ids[i:i + 50]), "key": chave,
                                         "fields": "items(id,statistics(viewCount,likeCount,commentCount))"},
                         timeout=15)
        if r.status_code in (400, 403):
            try:
                msg = r.json()["error"]["message"]
            except Exception:
                msg = r.text[:200]
            raise FonteErro(f"YouTube {r.status_code}: {msg}"[:300])
        r.raise_for_status()
        for it in r.json().get("items", []):
            s = it.get("statistics", {})
            out[it["id"]] = {k: int(s[c]) for k, c in (("views", "viewCount"), ("curtidas", "likeCount"),
                                                        ("comentarios", "commentCount")) if c in s}
    return out


# ------------------------------------------------------------------ TikTok (Research API)
# Research API do TikTok: dados publicos de videos (views, curtidas, comentarios, compartilhamentos).
# So para pesquisa academica aprovada pelo TikTok. Token de app (client credentials, ~2 h).
# Limite: 1.000 pedidos/dia, ate 100 videos por pedido, janela de no maximo 30 dias por consulta.
TT_API = "https://open.tiktokapis.com/v2"
TT_CAMPOS = "id,create_time,username,view_count,like_count,comment_count,share_count"
_TT_ID = re.compile(r"tiktok\.com/(?:@[^/?#]+/)?(?:video|photo|v)/(\d{8,})")
_TT_USER = re.compile(r"tiktok\.com/@([A-Za-z0-9_.]+)")


class LimiteTT(FonteErro):
    pass


def tiktok_id(link):
    m = _TT_ID.search(link or "")
    return m.group(1) if m else None


def tiktok_usuario(link):
    m = _TT_USER.search(link or "")
    return m.group(1).lower() if m else None


def tiktok_ok():
    return bool(env("TIKTOK_CLIENT_KEY") and env("TIKTOK_CLIENT_SECRET"))


def _tt_token(novo=False):
    salvo = store.get("tt_token", {}) or {}
    if not novo and salvo.get("token") and salvo.get("expira", 0) > time.time() + 60:
        return salvo["token"]
    r = requests.post(f"{TT_API}/oauth/token/", timeout=20,
                      headers={"Content-Type": "application/x-www-form-urlencoded"},
                      data={"client_key": env("TIKTOK_CLIENT_KEY"), "client_secret": env("TIKTOK_CLIENT_SECRET"),
                            "grant_type": "client_credentials"})
    try:
        j = r.json()
    except ValueError:
        raise FonteErro(f"TikTok {r.status_code}: resposta inválida")
    if not j.get("access_token"):
        raise FonteErro(f"TikTok recusou a chave do app: {j.get('error_description') or j.get('error') or r.status_code}"[:300])
    store.put("tt_token", {"token": j["access_token"], "expira": time.time() + int(j.get("expires_in") or 7200)})
    return j["access_token"]


def tiktok_videos(usuarios, inicio, fim, cursor=None, search_id=None):
    """Videos publicados entre inicio e fim (date, no maximo 30 dias) pelas contas em usuarios.
    Devolve (lista, cursor, search_id, tem_mais). Cada item: id, user, quando (ISO) e m (metricas)."""
    corpo = {"query": {"and": [{"operation": "IN", "field_name": "username", "field_values": list(usuarios)}]},
             "start_date": inicio.strftime("%Y%m%d"), "end_date": fim.strftime("%Y%m%d"), "max_count": 100}
    if cursor is not None:
        corpo["cursor"] = cursor
    if search_id:
        corpo["search_id"] = search_id
    for tentativa in range(2):
        r = requests.post(f"{TT_API}/research/video/query/", params={"fields": TT_CAMPOS}, json=corpo, timeout=40,
                          headers={"Authorization": f"Bearer {_tt_token(novo=tentativa > 0)}"})
        try:
            j = r.json()
        except ValueError:
            raise FonteErro(f"TikTok {r.status_code}: resposta inválida")
        err = j.get("error") or {}
        cod = err.get("code") or ("ok" if r.status_code == 200 else str(r.status_code))
        if cod in ("access_token_invalid", "access_token_expired") and tentativa == 0:
            continue
        if cod == "rate_limit_exceeded" or r.status_code == 429:
            raise LimiteTT("Limite diário da Research API atingido.")
        if cod != "ok":
            raise FonteErro(f"TikTok {cod}: {err.get('message') or ''}"[:300])
        break
    d = j.get("data") or {}
    out = []
    for v in d.get("videos") or []:
        m = {}
        for chave, campo in (("views", "view_count"), ("curtidas", "like_count"),
                             ("comentarios", "comment_count"), ("compart", "share_count")):
            if isinstance(v.get(campo), (int, float)):
                m[chave] = v[campo]
        quando = datetime.fromtimestamp(v["create_time"], timezone.utc).isoformat() if v.get("create_time") else None
        out.append({"id": str(v.get("id")), "user": (v.get("username") or "").lower(), "quando": quando, "m": m})
    return out, d.get("cursor"), d.get("search_id"), bool(d.get("has_more"))


# ------------------------------------------------------------------ Instagram (numeros ao vivo)
# API do Instagram com login do Instagram (conta Profissional). 1 chamada traz os 50 posts mais
# recentes ja com curtidas, comentarios e insights. O limite da Meta varia por conta; cada resposta
# informa o % usado (cabecalhos X-Business-Use-Case-Usage / X-App-Usage) e o app se ajusta por ele.
IG_API = "https://graph.instagram.com"     # token do "login do Instagram" (comeca com IG): apps antigos
FB_API = "https://graph.facebook.com"      # token do "Login unificado" (apps novos da Meta)
IG_MET_REELS = "views,reach,saved,shares,likes,comments,ig_reels_avg_watch_time,ig_reels_video_view_total_time"
IG_MET_BASICO = "views,reach,saved,shares,likes,comments"
IG_MET_NENHUMA = "-"   # sem permissao de insights: so curtidas e comentarios
_IG_CODIGO = re.compile(r"instagram\.com/(?:[^/?#]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)")


class LimiteIG(FonteErro):
    pass


class TokenIG(FonteErro):
    pass


def ig_codigo(link):
    m = _IG_CODIGO.search(link or "")
    return m.group(1) if m else None


def _ig_uso(headers):
    """Maior % de uso informado pela Meta (0-100)."""
    maior = 0
    for h in ("X-Business-Use-Case-Usage", "X-App-Usage", "X-Ad-Account-Usage"):
        bruto = headers.get(h)
        if not bruto:
            continue
        try:
            obj = json.loads(bruto)
        except ValueError:
            continue
        pilha = [obj]
        while pilha:
            x = pilha.pop()
            if isinstance(x, dict):
                for k, v in x.items():
                    if isinstance(v, (int, float)) and k != "estimated_time_to_regain_access" and \
                            (k.endswith(("count", "time", "pct", "cputime"))):
                        maior = max(maior, v)
                    elif isinstance(v, (dict, list)):
                        pilha.append(v)
            elif isinstance(x, list):
                pilha.extend(x)
    return maior


def ig_tipo(token):
    return "instagram" if (token or "").startswith("IG") else "unificado"


def _ig(caminho, token, params=None):
    base = IG_API if ig_tipo(token) == "instagram" else FB_API
    r = requests.get(base + caminho, params={**(params or {}), "access_token": token}, timeout=25)
    uso = _ig_uso(r.headers)
    try:
        j = r.json()
    except ValueError:
        r.raise_for_status()
        raise FonteErro(f"Instagram {r.status_code}: resposta inválida")
    if "error" in j:
        e = j["error"]
        cod, msg = e.get("code"), (e.get("message") or "")[:200]
        if cod in (4, 17, 32, 613, 80002) or e.get("error_subcode") == 2446079:
            raise LimiteIG(f"Limite da Meta atingido ({cod}): {msg}")
        if cod == 190:
            raise TokenIG(f"Token inválido ou vencido: {msg}")
        raise FonteErro(f"Instagram {cod}: {msg}")
    return j, uso


def ig_conta(token):
    """[{id, username}] das contas do Instagram que o token enxerga."""
    if ig_tipo(token) == "instagram":
        j, _ = _ig("/me", token, {"fields": "user_id,username"})
        return [{"id": None, "username": j.get("username") or j.get("user_id")}]
    # 1) Login unificado: /me e o usuario do sistema; as contas vem de assigned_instagram_accounts
    try:
        j, _ = _ig("/me/assigned_instagram_accounts", token, {"fields": "id,username"})
        contas = [{"id": c.get("id"), "username": c.get("username") or c.get("id"), "token": token}
                  for c in j.get("data", [])]
        if contas:
            return contas
    except TokenIG:
        raise
    except FonteErro:
        pass
    # 2) Token de usuario do Facebook (Graph API Explorer): cada Pagina traz o Instagram ligado a ela
    #    e um token de Pagina proprio (que nao vence se o token de usuario for de longa duracao)
    try:
        j, _ = _ig("/me/accounts", token, {"fields": "name,access_token,instagram_business_account{id,username}",
                                            "limit": 100})
        contas = [{"id": p["instagram_business_account"]["id"],
                   "username": p["instagram_business_account"].get("username") or p.get("name"),
                   "token": p.get("access_token") or token}
                  for p in j.get("data", []) if p.get("instagram_business_account")]
        if contas:
            return contas
    except TokenIG:
        raise
    except FonteErro:
        pass
    # 3) Token de Pagina: /me e a propria Pagina
    j, _ = _ig("/me", token, {"fields": "name,instagram_business_account{id,username}"})
    ig = j.get("instagram_business_account")
    if ig:
        return [{"id": ig["id"], "username": ig.get("username") or j.get("name"), "token": token}]
    raise FonteErro("Esse token não enxerga nenhuma conta do Instagram. Confira se a conta é Profissional, "
                    "está ligada a uma Página do Facebook e se as permissões instagram_basic e "
                    "instagram_manage_insights foram marcadas.")


def ig_renovar(token):
    """Troca por um token novo de 60 dias (o atual precisa ter mais de 24 h e estar valido)."""
    j, _ = _ig("/refresh_access_token", token, {"grant_type": "ig_refresh_token"})
    return j["access_token"], j.get("expires_in")


def _ig_valor(item):
    if "total_value" in item:
        return (item["total_value"] or {}).get("value")
    vals = item.get("values") or []
    return vals[0].get("value") if vals else None


def ig_midias(token, metricas=IG_MET_REELS, depois=None, conta_id=None):
    """(lista, cursor_da_proxima_pagina, %uso). Cada item: codigo, id, quando e metricas no formato do app."""
    campos = "id,permalink,timestamp,media_product_type,like_count,comments_count"
    if metricas and metricas != IG_MET_NENHUMA:
        campos += f",insights.metric({metricas})"
    params = {"fields": campos, "limit": 50}
    if depois:
        params["after"] = depois
    caminho = "/me/media" if ig_tipo(token) == "instagram" else f"/{conta_id}/media"
    j, uso = _ig(caminho, token, params)
    out = []
    for m in j.get("data", []):
        ins = {i.get("name"): _ig_valor(i) for i in ((m.get("insights") or {}).get("data") or [])}
        met = {}
        for chave, nome in (("views", "views"), ("alcance", "reach"), ("salvos", "saved"), ("compart", "shares")):
            if isinstance(ins.get(nome), (int, float)):
                met[chave] = ins[nome]
        # curtidas/comentarios: o campo do post e quase em tempo real (o insight pode atrasar)
        cur = m.get("like_count", ins.get("likes"))
        com = m.get("comments_count", ins.get("comments"))
        if isinstance(cur, (int, float)):
            met["curtidas"] = cur
        if isinstance(com, (int, float)):
            met["comentarios"] = com
        if isinstance(ins.get("ig_reels_avg_watch_time"), (int, float)):
            met["media"] = round(ins["ig_reels_avg_watch_time"] / 1000, 1)
        if isinstance(ins.get("ig_reels_video_view_total_time"), (int, float)):
            met["tempo"] = round(ins["ig_reels_video_view_total_time"] / 60000, 1)
        cod = ig_codigo(m.get("permalink"))
        if cod:
            out.append({"codigo": cod, "id": m.get("id"), "quando": m.get("timestamp"), "m": met})
    prox = ((j.get("paging") or {}).get("cursors") or {}).get("after") if (j.get("paging") or {}).get("next") else None
    return out, prox, uso


def buffer_posts(proj):
    """Todos os posts (agendados, publicados, com erro) da conta Buffer do projeto."""
    chave = env(PROJETOS[proj]["buffer_env"])
    if not chave:
        raise FonteErro(f"Falta a variavel {PROJETOS[proj]['buffer_env']}.")
    org = store.get(f"buffer_org:{proj}")
    if not org:
        org = _gql(chave, "query { account { organizations { id } } }")["account"]["organizations"][0]["id"]
        store.put(f"buffer_org:{proj}", org)
    q = ("query($org: OrganizationId!, $after: String) { posts(first: 100, after: $after, "
         "input: { organizationId: $org, filter: { status: [scheduled, sending, sent, error] } }) "
         "{ edges { node { %s } } pageInfo { hasNextPage endCursor } } }") % CAMPOS_POST
    out, after = [], None
    for _ in range(10):
        d = _gql(chave, q, {"org": org, "after": after})["posts"]
        out += [e["node"] for e in d["edges"]]
        if not d["pageInfo"]["hasNextPage"]:
            break
        after = d["pageInfo"]["endCursor"]
    return out


# ------------------------------------------------------------------ Kiwify
KIWIFY_API = "https://public-api.kiwify.com/v1"
CHAVES_RASTREIO = ("sck", "src", "utm_source", "utm_campaign", "utm_content", "utm_medium",
                   "utm_term", "s1", "s2", "s3")
PALAVRAS_CUPOM = ("coupon", "cupom", "cupon", "discount", "desconto")


def kiwify_ok():
    return all(env(k) for k in ("KIWIFY_CLIENT_ID", "KIWIFY_CLIENT_SECRET", "KIWIFY_ACCOUNT_ID"))


def _kiwify_token(forcar=False):
    t = store.get("kiwify_token")
    if t and not forcar and t["exp"] > time.time() + 300:
        return t["token"]
    r = requests.post(f"{KIWIFY_API}/oauth/token", timeout=30,
                      data={"client_id": env("KIWIFY_CLIENT_ID"), "client_secret": env("KIWIFY_CLIENT_SECRET")})
    if r.status_code != 200:
        raise FonteErro(f"Kiwify recusou as credenciais: {r.text[:200]}")
    j = r.json()
    store.put("kiwify_token", {"token": j["access_token"], "exp": time.time() + int(j.get("expires_in", 86400))})
    return j["access_token"]


def _kiwify(metodo, caminho, **kw):
    for tentativa in range(2):
        h = {"Authorization": f"Bearer {_kiwify_token(forcar=tentativa > 0)}",
             "x-kiwify-account-id": env("KIWIFY_ACCOUNT_ID")}
        r = requests.request(metodo, f"{KIWIFY_API}{caminho}", headers=h, timeout=40, **kw)
        if r.status_code in (400, 401) and "token" in r.text.lower() and tentativa == 0:
            continue
        if r.status_code >= 400:
            raise FonteErro(f"Kiwify {caminho}: {r.status_code} {r.text[:200]}")
        return r.json()


def kiwify_vendas(dias=30):
    fim = datetime.now(timezone.utc)
    ini = fim - timedelta(days=min(dias, 89))
    f = lambda d: d.strftime("%Y-%m-%d %H:%M:%S.000")
    out, pag = [], 1
    while pag <= 20:
        j = _kiwify("GET", "/sales", params={"start_date": f(ini), "end_date": f(fim),
                                             "view_full_sale_details": "true",
                                             "page_size": "100", "page_number": str(pag)})
        dados = j.get("data", [])
        out += dados
        if len(dados) < 100:
            break
        pag += 1
    return out


def kiwify_venda(order_id):
    return _kiwify("GET", f"/sales/{order_id}")


def kiwify_conectar_webhook(url, token):
    """Cria (ou atualiza) o webhook da Kiwify apontando para este app."""
    corpo = {"name": "Auditoria - Fabrica de Reels IA", "url": url, "products": "all", "token": token,
             "triggers": ["compra_aprovada", "compra_reembolsada", "chargeback", "compra_recusada"]}
    existentes = _kiwify("GET", "/webhooks", params={"page_size": "100"}).get("data", [])
    for w in existentes:
        if w.get("url", "").split("?")[0] == url:
            return _kiwify("PUT", f"/webhooks/{w['id']}", json=corpo), "atualizado"
    return _kiwify("POST", "/webhooks", json=corpo), "criado"


def atribuir(obj):
    """Descobre o perfil da venda. Retorna (projeto, cupom, origem) ou (None, None, None).

    1) qualquer campo com 'coupon/cupom/discount' no nome cujo valor seja um dos cupons;
    2) parametros de rastreio (sck, utm_*, src...) iguais a um dos cupons
       (o site de vendas repassa ?sck=COMO etc. para o checkout).
    """
    achados = []

    def andar(o, chave="", caminho=""):
        if isinstance(o, dict):
            for k, v in o.items():
                andar(v, str(k), f"{caminho}.{k}".lower())
        elif isinstance(o, list):
            for v in o:
                andar(v, chave, caminho)
        elif isinstance(o, str):
            k = chave.lower()
            val = o.strip().upper()
            if val in CUPOM_PROJ:
                if any(p in caminho for p in PALAVRAS_CUPOM):
                    achados.append((0, CUPOM_PROJ[val], val, "cupom"))
                elif k in CHAVES_RASTREIO:
                    achados.append((1, CUPOM_PROJ[val], val, f"link ({k})"))
    andar(obj)
    if not achados:
        return None, None, None
    achados.sort()
    _, proj, cupom, origem = achados[0]
    return proj, cupom, origem


def campos(obj, prefixo=""):
    """Lista os nomes dos campos (sem valores), para diagnosticar o que a Kiwify envia."""
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out |= campos(v, f"{prefixo}.{k}" if prefixo else k)
    elif isinstance(obj, list) and obj:
        out |= campos(obj[0], prefixo + "[]")
    else:
        out.add(prefixo)
    return out
"""Clientes da Buffer (posts e metricas) e da Kiwify (vendas e webhook)."""
import json
import re
import time
from datetime import datetime, timedelta, timezone

import requests

from . import store
from .config import CUPOM_PROJ, PROJETOS, env

# ------------------------------------------------------------------ Buffer
BUFFER_API = "https://api.buffer.com"
CAMPOS_POST = ("id status dueAt sentAt externalLink channelService text "
               "metricsUpdatedAt metrics { name value unit }")


class FonteErro(RuntimeError):
    pass


def _gql(chave, query, variaveis=None):
    for _ in range(3):
        r = requests.post(BUFFER_API, json={"query": query, "variables": variaveis or {}},
                          headers={"Authorization": f"Bearer {chave}"}, timeout=40)
        if r.status_code == 429:
            time.sleep(min(int(r.headers.get("Retry-After", "5")), 10))
            continue
        if r.status_code == 401:
            raise FonteErro("Chave da Buffer invalida (401).")
        r.raise_for_status()
        j = r.json()
        if j.get("errors"):
            raise FonteErro(str(j["errors"])[:300])
        return j["data"]
    raise FonteErro("Buffer: limite de requisicoes atingido, tente mais tarde.")


# ------------------------------------------------------------------ YouTube (numeros ao vivo)
YT_API = "https://www.googleapis.com/youtube/v3/videos"
_YT_ID = re.compile(r"(?:youtu\.be/|/shorts/|/live/|/embed/|[?&]v=)([A-Za-z0-9_-]{11})")


def youtube_id(link):
    m = _YT_ID.search(link or "")
    return m.group(1) if m else None


def youtube_stats(ids):
    """{id: {"views", "curtidas", "comentarios"}} direto da API do YouTube (atraso de minutos).
    Custa 1 ponto da cota diaria (10.000 gratis) a cada 50 videos."""
    chave = env("YOUTUBE_API_KEY")
    if not chave or not ids:
        return {}
    out = {}
    ids = sorted(set(ids))
    for i in range(0, len(ids), 50):
        r = requests.get(YT_API, params={"part": "statistics", "id": ",".join(ids[i:i + 50]), "key": chave,
                                         "fields": "items(id,statistics(viewCount,likeCount,commentCount))"},
                         timeout=15)
        if r.status_code in (400, 403):
            try:
                msg = r.json()["error"]["message"]
            except Exception:
                msg = r.text[:200]
            raise FonteErro(f"YouTube {r.status_code}: {msg}"[:300])
        r.raise_for_status()
        for it in r.json().get("items", []):
            s = it.get("statistics", {})
            out[it["id"]] = {k: int(s[c]) for k, c in (("views", "viewCount"), ("curtidas", "likeCount"),
                                                        ("comentarios", "commentCount")) if c in s}
    return out


# ------------------------------------------------------------------ TikTok (Research API)
# Research API do TikTok: dados publicos de videos (views, curtidas, comentarios, compartilhamentos).
# So para pesquisa academica aprovada pelo TikTok. Token de app (client credentials, ~2 h).
# Limite: 1.000 pedidos/dia, ate 100 videos por pedido, janela de no maximo 30 dias por consulta.
TT_API = "https://open.tiktokapis.com/v2"
TT_CAMPOS = "id,create_time,username,view_count,like_count,comment_count,share_count"
_TT_ID = re.compile(r"tiktok\.com/(?:@[^/?#]+/)?(?:video|photo|v)/(\d{8,})")
_TT_USER = re.compile(r"tiktok\.com/@([A-Za-z0-9_.]+)")


class LimiteTT(FonteErro):
    pass


def tiktok_id(link):
    m = _TT_ID.search(link or "")
    return m.group(1) if m else None


def tiktok_usuario(link):
    m = _TT_USER.search(link or "")
    return m.group(1).lower() if m else None


def tiktok_ok():
    return bool(env("TIKTOK_CLIENT_KEY") and env("TIKTOK_CLIENT_SECRET"))


def _tt_token(novo=False):
    salvo = store.get("tt_token", {}) or {}
    if not novo and salvo.get("token") and salvo.get("expira", 0) > time.time() + 60:
        return salvo["token"]
    r = requests.post(f"{TT_API}/oauth/token/", timeout=20,
                      headers={"Content-Type": "application/x-www-form-urlencoded"},
                      data={"client_key": env("TIKTOK_CLIENT_KEY"), "client_secret": env("TIKTOK_CLIENT_SECRET"),
                            "grant_type": "client_credentials"})
    try:
        j = r.json()
    except ValueError:
        raise FonteErro(f"TikTok {r.status_code}: resposta inválida")
    if not j.get("access_token"):
        raise FonteErro(f"TikTok recusou a chave do app: {j.get('error_description') or j.get('error') or r.status_code}"[:300])
    store.put("tt_token", {"token": j["access_token"], "expira": time.time() + int(j.get("expires_in") or 7200)})
    return j["access_token"]


def tiktok_videos(usuarios, inicio, fim, cursor=None, search_id=None):
    """Videos publicados entre inicio e fim (date, no maximo 30 dias) pelas contas em usuarios.
    Devolve (lista, cursor, search_id, tem_mais). Cada item: id, user, quando (ISO) e m (metricas)."""
    corpo = {"query": {"and": [{"operation": "IN", "field_name": "username", "field_values": list(usuarios)}]},
             "start_date": inicio.strftime("%Y%m%d"), "end_date": fim.strftime("%Y%m%d"), "max_count": 100}
    if cursor is not None:
        corpo["cursor"] = cursor
    if search_id:
        corpo["search_id"] = search_id
    for tentativa in range(2):
        r = requests.post(f"{TT_API}/research/video/query/", params={"fields": TT_CAMPOS}, json=corpo, timeout=40,
                          headers={"Authorization": f"Bearer {_tt_token(novo=tentativa > 0)}"})
        try:
            j = r.json()
        except ValueError:
            raise FonteErro(f"TikTok {r.status_code}: resposta inválida")
        err = j.get("error") or {}
        cod = err.get("code") or ("ok" if r.status_code == 200 else str(r.status_code))
        if cod in ("access_token_invalid", "access_token_expired") and tentativa == 0:
            continue
        if cod == "rate_limit_exceeded" or r.status_code == 429:
            raise LimiteTT("Limite diário da Research API atingido.")
        if cod != "ok":
            raise FonteErro(f"TikTok {cod}: {err.get('message') or ''}"[:300])
        break
    d = j.get("data") or {}
    out = []
    for v in d.get("videos") or []:
        m = {}
        for chave, campo in (("views", "view_count"), ("curtidas", "like_count"),
                             ("comentarios", "comment_count"), ("compart", "share_count")):
            if isinstance(v.get(campo), (int, float)):
                m[chave] = v[campo]
        quando = datetime.fromtimestamp(v["create_time"], timezone.utc).isoformat() if v.get("create_time") else None
        out.append({"id": str(v.get("id")), "user": (v.get("username") or "").lower(), "quando": quando, "m": m})
    return out, d.get("cursor"), d.get("search_id"), bool(d.get("has_more"))


# ------------------------------------------------------------------ Instagram (numeros ao vivo)
# API do Instagram com login do Instagram (conta Profissional). 1 chamada traz os 50 posts mais
# recentes ja com curtidas, comentarios e insights. O limite da Meta varia por conta; cada resposta
# informa o % usado (cabecalhos X-Business-Use-Case-Usage / X-App-Usage) e o app se ajusta por ele.
IG_API = "https://graph.instagram.com"     # token do "login do Instagram" (comeca com IG): apps antigos
FB_API = "https://graph.facebook.com"      # token do "Login unificado" (apps novos da Meta)
IG_MET_REELS = "views,reach,saved,shares,likes,comments,ig_reels_avg_watch_time,ig_reels_video_view_total_time"
IG_MET_BASICO = "views,reach,saved,shares,likes,comments"
IG_MET_NENHUMA = "-"   # sem permissao de insights: so curtidas e comentarios
_IG_CODIGO = re.compile(r"instagram\.com/(?:[^/?#]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)")


class LimiteIG(FonteErro):
    pass


class TokenIG(FonteErro):
    pass


def ig_codigo(link):
    m = _IG_CODIGO.search(link or "")
    return m.group(1) if m else None


def _ig_uso(headers):
    """Maior % de uso informado pela Meta (0-100)."""
    maior = 0
    for h in ("X-Business-Use-Case-Usage", "X-App-Usage", "X-Ad-Account-Usage"):
        bruto = headers.get(h)
        if not bruto:
            continue
        try:
            obj = json.loads(bruto)
        except ValueError:
            continue
        pilha = [obj]
        while pilha:
            x = pilha.pop()
            if isinstance(x, dict):
                for k, v in x.items():
                    if isinstance(v, (int, float)) and k != "estimated_time_to_regain_access" and \
                            (k.endswith(("count", "time", "pct", "cputime"))):
                        maior = max(maior, v)
                    elif isinstance(v, (dict, list)):
                        pilha.append(v)
            elif isinstance(x, list):
                pilha.extend(x)
    return maior


def ig_tipo(token):
    return "instagram" if (token or "").startswith("IG") else "unificado"


def _ig(caminho, token, params=None):
    base = IG_API if ig_tipo(token) == "instagram" else FB_API
    r = requests.get(base + caminho, params={**(params or {}), "access_token": token}, timeout=25)
    uso = _ig_uso(r.headers)
    try:
        j = r.json()
    except ValueError:
        r.raise_for_status()
        raise FonteErro(f"Instagram {r.status_code}: resposta inválida")
    if "error" in j:
        e = j["error"]
        cod, msg = e.get("code"), (e.get("message") or "")[:200]
        if cod in (4, 17, 32, 613, 80002) or e.get("error_subcode") == 2446079:
            raise LimiteIG(f"Limite da Meta atingido ({cod}): {msg}")
        if cod == 190:
            raise TokenIG(f"Token inválido ou vencido: {msg}")
        raise FonteErro(f"Instagram {cod}: {msg}")
    return j, uso


def ig_conta(token):
    """[{id, username}] das contas do Instagram que o token enxerga."""
    if ig_tipo(token) == "instagram":
        j, _ = _ig("/me", token, {"fields": "user_id,username"})
        return [{"id": None, "username": j.get("username") or j.get("user_id")}]
    # 1) Login unificado: /me e o usuario do sistema; as contas vem de assigned_instagram_accounts
    try:
        j, _ = _ig("/me/assigned_instagram_accounts", token, {"fields": "id,username"})
        contas = [{"id": c.get("id"), "username": c.get("username") or c.get("id"), "token": token}
                  for c in j.get("data", [])]
        if contas:
            return contas
    except TokenIG:
        raise
    except FonteErro:
        pass
    # 2) Token de usuario do Facebook (Graph API Explorer): cada Pagina traz o Instagram ligado a ela
    #    e um token de Pagina proprio (que nao vence se o token de usuario for de longa duracao)
    try:
        j, _ = _ig("/me/accounts", token, {"fields": "name,access_token,instagram_business_account{id,username}",
                                            "limit": 100})
        contas = [{"id": p["instagram_business_account"]["id"],
                   "username": p["instagram_business_account"].get("username") or p.get("name"),
                   "token": p.get("access_token") or token}
                  for p in j.get("data", []) if p.get("instagram_business_account")]
        if contas:
            return contas
    except TokenIG:
        raise
    except FonteErro:
        pass
    # 3) Token de Pagina: /me e a propria Pagina
    j, _ = _ig("/me", token, {"fields": "name,instagram_business_account{id,username}"})
    ig = j.get("instagram_business_account")
    if ig:
        return [{"id": ig["id"], "username": ig.get("username") or j.get("name"), "token": token}]
    raise FonteErro("Esse token não enxerga nenhuma conta do Instagram. Confira se a conta é Profissional, "
                    "está ligada a uma Página do Facebook e se as permissões instagram_basic e "
                    "instagram_manage_insights foram marcadas.")


def ig_renovar(token):
    """Troca por um token novo de 60 dias (o atual precisa ter mais de 24 h e estar valido)."""
    j, _ = _ig("/refresh_access_token", token, {"grant_type": "ig_refresh_token"})
    return j["access_token"], j.get("expires_in")


def _ig_valor(item):
    if "total_value" in item:
        return (item["total_value"] or {}).get("value")
    vals = item.get("values") or []
    return vals[0].get("value") if vals else None


def ig_midias(token, metricas=IG_MET_REELS, depois=None, conta_id=None):
    """(lista, cursor_da_proxima_pagina, %uso). Cada item: codigo, id, quando e metricas no formato do app."""
    campos = "id,permalink,timestamp,media_product_type,like_count,comments_count"
    if metricas and metricas != IG_MET_NENHUMA:
        campos += f",insights.metric({metricas})"
    params = {"fields": campos, "limit": 50}
    if depois:
        params["after"] = depois
    caminho = "/me/media" if ig_tipo(token) == "instagram" else f"/{conta_id}/media"
    j, uso = _ig(caminho, token, params)
    out = []
    for m in j.get("data", []):
        ins = {i.get("name"): _ig_valor(i) for i in ((m.get("insights") or {}).get("data") or [])}
        met = {}
        for chave, nome in (("views", "views"), ("alcance", "reach"), ("salvos", "saved"), ("compart", "shares")):
            if isinstance(ins.get(nome), (int, float)):
                met[chave] = ins[nome]
        # curtidas/comentarios: o campo do post e quase em tempo real (o insight pode atrasar)
        cur = m.get("like_count", ins.get("likes"))
        com = m.get("comments_count", ins.get("comments"))
        if isinstance(cur, (int, float)):
            met["curtidas"] = cur
        if isinstance(com, (int, float)):
            met["comentarios"] = com
        if isinstance(ins.get("ig_reels_avg_watch_time"), (int, float)):
            met["media"] = round(ins["ig_reels_avg_watch_time"] / 1000, 1)
        if isinstance(ins.get("ig_reels_video_view_total_time"), (int, float)):
            met["tempo"] = round(ins["ig_reels_video_view_total_time"] / 60000, 1)
        cod = ig_codigo(m.get("permalink"))
        if cod:
            out.append({"codigo": cod, "id": m.get("id"), "quando": m.get("timestamp"), "m": met})
    prox = ((j.get("paging") or {}).get("cursors") or {}).get("after") if (j.get("paging") or {}).get("next") else None
    return out, prox, uso


def buffer_posts(proj):
    """Todos os posts (agendados, publicados, com erro) da conta Buffer do projeto."""
    chave = env(PROJETOS[proj]["buffer_env"])
    if not chave:
        raise FonteErro(f"Falta a variavel {PROJETOS[proj]['buffer_env']}.")
    org = store.get(f"buffer_org:{proj}")
    if not org:
        org = _gql(chave, "query { account { organizations { id } } }")["account"]["organizations"][0]["id"]
        store.put(f"buffer_org:{proj}", org)
    q = ("query($org: OrganizationId!, $after: String) { posts(first: 100, after: $after, "
         "input: { organizationId: $org, filter: { status: [scheduled, sending, sent, error] } }) "
         "{ edges { node { %s } } pageInfo { hasNextPage endCursor } } }") % CAMPOS_POST
    out, after = [], None
    for _ in range(10):
        d = _gql(chave, q, {"org": org, "after": after})["posts"]
        out += [e["node"] for e in d["edges"]]
        if not d["pageInfo"]["hasNextPage"]:
            break
        after = d["pageInfo"]["endCursor"]
    return out


# ------------------------------------------------------------------ Kiwify
KIWIFY_API = "https://public-api.kiwify.com/v1"
CHAVES_RASTREIO = ("sck", "src", "utm_source", "utm_campaign", "utm_content", "utm_medium",
                   "utm_term", "s1", "s2", "s3")
PALAVRAS_CUPOM = ("coupon", "cupom", "cupon", "discount", "desconto")


def kiwify_ok():
    return all(env(k) for k in ("KIWIFY_CLIENT_ID", "KIWIFY_CLIENT_SECRET", "KIWIFY_ACCOUNT_ID"))


def _kiwify_token(forcar=False):
    t = store.get("kiwify_token")
    if t and not forcar and t["exp"] > time.time() + 300:
        return t["token"]
    r = requests.post(f"{KIWIFY_API}/oauth/token", timeout=30,
                      data={"client_id": env("KIWIFY_CLIENT_ID"), "client_secret": env("KIWIFY_CLIENT_SECRET")})
    if r.status_code != 200:
        raise FonteErro(f"Kiwify recusou as credenciais: {r.text[:200]}")
    j = r.json()
    store.put("kiwify_token", {"token": j["access_token"], "exp": time.time() + int(j.get("expires_in", 86400))})
    return j["access_token"]


def _kiwify(metodo, caminho, **kw):
    for tentativa in range(2):
        h = {"Authorization": f"Bearer {_kiwify_token(forcar=tentativa > 0)}",
             "x-kiwify-account-id": env("KIWIFY_ACCOUNT_ID")}
        r = requests.request(metodo, f"{KIWIFY_API}{caminho}", headers=h, timeout=40, **kw)
        if r.status_code in (400, 401) and "token" in r.text.lower() and tentativa == 0:
            continue
        if r.status_code >= 400:
            raise FonteErro(f"Kiwify {caminho}: {r.status_code} {r.text[:200]}")
        return r.json()


def kiwify_vendas(dias=30):
    fim = datetime.now(timezone.utc)
    ini = fim - timedelta(days=min(dias, 89))
    f = lambda d: d.strftime("%Y-%m-%d %H:%M:%S.000")
    out, pag = [], 1
    while pag <= 20:
        j = _kiwify("GET", "/sales", params={"start_date": f(ini), "end_date": f(fim),
                                             "view_full_sale_details": "true",
                                             "page_size": "100", "page_number": str(pag)})
        dados = j.get("data", [])
        out += dados
        if len(dados) < 100:
            break
        pag += 1
    return out


def kiwify_venda(order_id):
    return _kiwify("GET", f"/sales/{order_id}")


def kiwify_conectar_webhook(url, token):
    """Cria (ou atualiza) o webhook da Kiwify apontando para este app."""
    corpo = {"name": "Auditoria - Fabrica de Reels IA", "url": url, "products": "all", "token": token,
             "triggers": ["compra_aprovada", "compra_reembolsada", "chargeback", "compra_recusada"]}
    existentes = _kiwify("GET", "/webhooks", params={"page_size": "100"}).get("data", [])
    for w in existentes:
        if w.get("url", "").split("?")[0] == url:
            return _kiwify("PUT", f"/webhooks/{w['id']}", json=corpo), "atualizado"
    return _kiwify("POST", "/webhooks", json=corpo), "criado"


def atribuir(obj):
    """Descobre o perfil da venda. Retorna (projeto, cupom, origem) ou (None, None, None).

    1) qualquer campo com 'coupon/cupom/discount' no nome cujo valor seja um dos cupons;
    2) parametros de rastreio (sck, utm_*, src...) iguais a um dos cupons
       (o site de vendas repassa ?sck=COMO etc. para o checkout).
    """
    achados = []

    def andar(o, chave="", caminho=""):
        if isinstance(o, dict):
            for k, v in o.items():
                andar(v, str(k), f"{caminho}.{k}".lower())
        elif isinstance(o, list):
            for v in o:
                andar(v, chave, caminho)
        elif isinstance(o, str):
            k = chave.lower()
            val = o.strip().upper()
            if val in CUPOM_PROJ:
                if any(p in caminho for p in PALAVRAS_CUPOM):
                    achados.append((0, CUPOM_PROJ[val], val, "cupom"))
                elif k in CHAVES_RASTREIO:
                    achados.append((1, CUPOM_PROJ[val], val, f"link ({k})"))
    andar(obj)
    if not achados:
        return None, None, None
    achados.sort()
    _, proj, cupom, origem = achados[0]
    return proj, cupom, origem


def campos(obj, prefixo=""):
    """Lista os nomes dos campos (sem valores), para diagnosticar o que a Kiwify envia."""
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out |= campos(v, f"{prefixo}.{k}" if prefixo else k)
    elif isinstance(obj, list) and obj:
        out |= campos(obj[0], prefixo + "[]")
    else:
        out.add(prefixo)
    return out
