"""Contas. Senhas guardadas so como hash. Na 1a execucao, carrega data/usuarios_inicial.json.

admin: ve tudo e gerencia contas. gestor: ve so os projetos da lista "projetos".
"""
import json
import re
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from . import store
from .config import PROJETOS

INICIAL = Path(__file__).resolve().parent / "data" / "usuarios_inicial.json"
USUARIO_OK = re.compile(r"^[a-z0-9._-]{3,32}$")
METODO = "pbkdf2:sha256:600000"


def todas():
    d = store.get("usuarios")
    if d is None:
        d = json.loads(INICIAL.read_text(encoding="utf-8")) if INICIAL.exists() else {}
        store.put("usuarios", d)
    return d


def pode_ver(u, proj):
    return bool(u) and (u.get("papel") == "admin" or proj in u.get("projetos", []))


def visiveis(u):
    return [p for p in PROJETOS if pode_ver(u, p)]


def _senha_ruim(s):
    return "A senha precisa de pelo menos 8 caracteres." if len(s or "") < 8 else None


def criar(usuario, nome, senha, papel, projetos):
    usuario = (usuario or "").strip().lower()
    if not USUARIO_OK.match(usuario):
        return "Usuário: 3 a 32 caracteres (minúsculas, números, ponto, _ ou -)."
    if _senha_ruim(senha):
        return _senha_ruim(senha)
    if papel not in ("admin", "gestor"):
        return "Cargo inválido."
    d = todas()
    if usuario in d:
        return "Esse usuário já existe."
    d[usuario] = {"nome": (nome or usuario).strip(), "hash": generate_password_hash(senha, METODO),
                  "papel": papel, "projetos": [p for p in projetos if p in PROJETOS]}
    store.put("usuarios", d)


def _admins(d):
    return sum(1 for u in d.values() if u["papel"] == "admin")


def atualizar(usuario, senha=None, **campos):
    d = todas()
    if usuario not in d:
        return "Usuário não encontrado."
    if senha:
        if _senha_ruim(senha):
            return _senha_ruim(senha)
        d[usuario]["hash"] = generate_password_hash(senha, METODO)
    if "papel" in campos:
        if campos["papel"] not in ("admin", "gestor"):
            return "Cargo inválido."
        if campos["papel"] == "gestor" and d[usuario]["papel"] == "admin" and _admins(d) <= 1:
            return "Precisa existir pelo menos um admin."
    if "projetos" in campos:
        campos["projetos"] = [p for p in campos["projetos"] if p in PROJETOS]
    d[usuario].update(campos)
    store.put("usuarios", d)


def excluir(usuario):
    d = todas()
    if usuario not in d:
        return "Usuário não encontrado."
    if d[usuario]["papel"] == "admin" and _admins(d) <= 1:
        return "Não dá para excluir o último admin."
    del d[usuario]
    store.put("usuarios", d)
    store.put(f"push:{usuario}", [])


def autenticar(usuario, senha):
    u = todas().get((usuario or "").strip().lower())
    return u if u and check_password_hash(u["hash"], senha or "") else None
