"""Metricas de cada post: nomes da Buffer normalizados + numeros direto do YouTube, Instagram e TikTok."""
from . import fontes

# (chave, rotulo, prefixos do nome da metrica na Buffer) - "avg" antes de "watch"
COLUNAS = [
    ("views", "Views", ("video views", "views", "plays", "impressions")),
    ("alcance", "Alcance", ("reach",)),
    ("curtidas", "Curtidas", ("reactions", "likes")),
    ("comentarios", "Comentários", ("comments",)),
    ("compart", "Compart.", ("shares",)),
    ("salvos", "Salvos", ("saves",)),
    ("eng", "Engaj. %", ("eng", "engagement")),
    ("media", "Assistido médio (s)", ("avg. watch", "average watch")),
    ("tempo", "Assistido total (min)", ("watch time",)),
]
SOMA = ("views", "alcance", "curtidas", "comentarios", "compart", "salvos", "tempo")
HIST = ("views", "curtidas", "comentarios", "compart", "salvos")  # o que vai para o historico diario
# Redes cujos numeros vem direto da fonte no lugar da Buffer. Instagram e TikTok ficam com a Buffer
# (1x por dia), que traz views; para voltar a usar a API deles, acrescente "instagram"/"tiktok" aqui.
AO_VIVO = ("youtube",)
# Redes medidas 1x por dia pela Buffer (~3h23 da manha, Brasilia). Essa medicao fecha o DIA ANTERIOR.
REDES_BUFFER = ("instagram", "tiktok")


def norm(metricas):
    out = {}
    for nome, valor in (metricas or {}).items():
        n = nome.lower()
        for chave, _, pref in COLUNAS:
            if chave not in out and n.startswith(pref):
                out[chave] = valor
                break
    return out


def _por_horario(post, dados, proj):
    """Sem link do post na Buffer: acha o post da mesma conta publicado ate 20 min depois."""
    from datetime import datetime
    quando = post.get("sentAt") or post.get("dueAt")
    if not (quando and proj):
        return None
    try:
        t = datetime.fromisoformat(quando.replace("Z", "+00:00"))
    except ValueError:
        return None
    melhor = None
    for d in (dados or {}).values():
        if d.get("_p") != proj or not d.get("_q"):
            continue
        try:
            dif = (datetime.fromisoformat(d["_q"].replace("Z", "+00:00").replace("+0000", "+00:00")) - t).total_seconds()
        except ValueError:
            continue
        if -120 <= dif <= 1200 and (melhor is None or abs(dif) < melhor[0]):
            melhor = (abs(dif), d)
    return melhor[1] if melhor else None


def do_post(post, yt_dados, ig_dados=None, proj=None, tt_dados=None):
    """Metricas normalizadas do post; no YouTube e no Instagram, os numeros ao vivo substituem os
    da Buffer (que atualiza ~1x por dia). Devolve (metricas, ao_vivo)."""
    m = norm(post.get("metricas"))
    vivo = None
    if post.get("rede") == "youtube":
        vivo = (yt_dados or {}).get(fontes.youtube_id(post.get("link")) or "")
    elif post.get("rede") == "instagram" and post.get("status") == "sent":
        cod = fontes.ig_codigo(post.get("link"))
        vivo = (ig_dados or {}).get(cod) if cod else _por_horario(post, ig_dados, proj)
    elif post.get("rede") == "tiktok" and post.get("status") == "sent":
        vid = fontes.tiktok_id(post.get("link"))
        vivo = (tt_dados or {}).get(vid) if vid else _por_horario(post, tt_dados, proj)
    if vivo and post.get("rede") in AO_VIVO:
        m.update({k: v for k, v in vivo.items() if not k.startswith("_")})
        return m, True
    return m, False
