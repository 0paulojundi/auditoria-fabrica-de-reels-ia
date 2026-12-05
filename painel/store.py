"""Armazenamento: Upstash Redis (no Vercel) ou arquivo local (para testar no PC).

No Vercel, conecte um banco "Upstash for Redis" em Storage: ele cria sozinho as
variaveis KV_REST_API_URL / KV_REST_API_TOKEN (ou UPSTASH_REDIS_REST_URL / _TOKEN).
"""
import json
import threading
import time
from pathlib import Path

import requests

from .config import env

_URL = env("KV_REST_API_URL") or env("UPSTASH_REDIS_REST_URL")
_TOKEN = env("KV_REST_API_TOKEN") or env("UPSTASH_REDIS_REST_TOKEN")
_LOCAL = Path(__file__).resolve().parent.parent / ".dados_locais.json"
_lock = threading.Lock()
_s = requests.Session()

USANDO_REDIS = bool(_URL and _TOKEN)


def _cmd(*args):
    r = _s.post(_URL, json=[str(a) for a in args], headers={"Authorization": f"Bearer {_TOKEN}"}, timeout=15)
    r.raise_for_status()
    j = r.json()
    if "error" in j:
        raise RuntimeError(f"Redis: {j['error']}")
    return j.get("result")


def _ler_local():
    try:
        return json.loads(_LOCAL.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


# Memoria curta por instancia: evita repetir o mesmo GET no Redis dentro de poucos segundos
# (o plano gratis do Upstash tem limite de comandos por mes). Chaves "lentas" ficam mais tempo.
_memo = {}
_TTL = 4
_TTL_LONGO = {"usuarios": 60, "buffer_org:": 3600}


def _ttl(chave):
    return next((t for k, t in _TTL_LONGO.items() if chave.startswith(k)), _TTL)


def get(chave, padrao=None):
    if USANDO_REDIS:
        m = _memo.get(chave)
        if m and time.time() - m[0] < _ttl(chave):
            v = m[1]
        else:
            v = _cmd("GET", chave)
            _memo[chave] = (time.time(), v)
        return json.loads(v) if v is not None else padrao
    with _lock:
        return _ler_local().get(chave, padrao)


def put(chave, valor):
    txt = json.dumps(valor, ensure_ascii=False, separators=(",", ":"))
    if USANDO_REDIS:
        _cmd("SET", chave, txt)
        _memo[chave] = (time.time(), txt)
        return
    with _lock:
        d = _ler_local()
        d[chave] = valor
        _LOCAL.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def trava(chave, segundos=120):
    """True se conseguiu a trava (evita duas atualizacoes ao mesmo tempo)."""
    if USANDO_REDIS:
        return _cmd("SET", f"trava:{chave}", "1", "NX", "EX", segundos) == "OK"
    return True


def soltar(chave):
    if USANDO_REDIS:
        _cmd("DEL", f"trava:{chave}")
