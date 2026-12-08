"""Notificacoes push do PWA (Web Push com chaves VAPID). Gratis, sem servico externo."""
import json
import logging

from . import contas, store
from .config import SITE_VENDAS, env

log = logging.getLogger("auditoria")


def chave_publica():
    return env("VAPID_PUBLIC_KEY")


def inscrever(usuario, sub):
    lst = [s for s in store.get(f"push:{usuario}", []) if s.get("endpoint") != sub.get("endpoint")]
    store.put(f"push:{usuario}", (lst + [sub])[-10:])


def desinscrever(usuario, endpoint):
    store.put(f"push:{usuario}", [s for s in store.get(f"push:{usuario}", []) if s.get("endpoint") != endpoint])


def _enviar(usuario, titulo, corpo, url="/avisos", erros=None):
    erros = erros if erros is not None else []
    if not env("VAPID_PRIVATE_KEY"):
        erros.append("VAPID_PRIVATE_KEY não está configurada no Vercel")
        return 0
    from pywebpush import WebPushException, webpush
    subs = store.get(f"push:{usuario}", [])
    if not subs:
        erros.append("nenhum aparelho inscrito")
    vivos, ok = [], 0
    for s in subs:
        try:
            webpush(subscription_info=s, data=json.dumps({"title": titulo, "body": corpo, "url": url}),
                    vapid_private_key=env("VAPID_PRIVATE_KEY"),
                    vapid_claims={"sub": env("VAPID_SUB") or SITE_VENDAS.rstrip("/")}, ttl=86400)
            vivos.append(s)
            ok += 1
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            if code not in (404, 410):  # 404/410 = inscricao expirada, descarta
                vivos.append(s)
            erros.append(f"servidor de push respondeu {code or 'erro'}")
            log.warning("push %s: %s", usuario, e)
        except Exception as e:  # chave VAPID invalida etc.
            vivos.append(s)
            erros.append(f"{type(e).__name__}: {str(e)[:120]}")
            log.warning("push %s: %s", usuario, e)
    if len(vivos) != len(subs):
        store.put(f"push:{usuario}", vivos)
    return ok


def enviar_para_projeto(proj, titulo, corpo):
    """Admins recebem tudo; gestor so do proprio projeto. Venda sem perfil (proj None) so admin."""
    for uid, u in contas.todas().items():
        if u["papel"] == "admin" or (proj and proj in u.get("projetos", [])):
            _enviar(uid, titulo, corpo)


def enviar_teste(usuario):
    erros = []
    n = _enviar(usuario, "Notificações ativadas", "Você vai receber um aviso a cada vídeo publicado e a cada venda.", erros=erros)
    return n, erros
