"""Teste no PC: python rodar_local.py  ->  http://localhost:8060 (usa arquivo local no lugar do Redis)."""
import os
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / "Auditoria - VARIAVEIS DO VERCEL (nao publicar).env"
for linha in ENV.read_text(encoding="utf-8").splitlines():
    if "=" in linha and not linha.startswith("#"):
        k, v = linha.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

from flask import send_from_directory  # noqa: E402

from painel.web import app  # noqa: E402

PUB = Path(__file__).resolve().parent / "public"


@app.route("/<path:arq>")
def estatico(arq):  # no Vercel quem serve /public e o proprio Vercel
    if (PUB / arq).is_file():
        return send_from_directory(PUB, arq)
    from flask import abort
    abort(404)


if __name__ == "__main__":
    app.run(port=8060, debug=False, threaded=True)
