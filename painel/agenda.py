"""Agendamento de videos pelo proprio Auditoria (sem Buffer).

Cada agendamento tem um video (no Vercel Blob), um horario e varios alvos: perfil + formato
(Reels, Story, TikTok, YouTube Shorts). `processar()` roda a cada ciclo do app (cron e painel aberto)
e anda uma etapa de cada alvo:

- YouTube: o envio comeca na hora em que voce agenda; o proprio YouTube publica no horario marcado.
- Instagram: na hora, cria o container pela URL do video, espera o processamento e publica.
- TikTok: na hora, envia o arquivo em pedacos e acompanha ate publicar.
"""
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone

from . import redes, store
from .config import PROJETOS, REDE_NOME

log = logging.getLogger("auditoria")

FORMATOS = {
    "ig_reels": {"rede": "instagram", "nome": "Instagram Reels", "tipo": "reel"},
    "ig_story": {"rede": "instagram", "nome": "Instagram Story", "tipo": "story"},
    "tiktok": {"rede": "tiktok", "nome": "TikTok", "tipo": "video"},
    "yt_short": {"rede": "youtube", "nome": "YouTube Shorts", "tipo": "short"},
}
FINAIS = {"publicado", "erro", "cancelado"}
MAX_TENTATIVAS = 4
YT_ANTECEDENCIA = timedelta(minutes=20)   # menos que isso: o YouTube publica na hora em vez de agendar
ORCAMENTO_S = 40                          # o Vercel corta a funcao em 60 s
APAGAR_VIDEO_APOS = timedelta(days=2)


def agora():
    return datetime.now(timezone.utc)


def _iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def todos():
    return store.get("agenda", {}) or {}


def _salvar(jobs):
    # guarda os 150 mais recentes
    if len(jobs) > 150:
        for jid in sorted(jobs, key=lambda k: jobs[k].get("criado_em") or "")[:-150]:
            jobs.pop(jid, None)
    store.put("agenda", jobs)


def _gravar(jobs):
    """Salva o que o processamento mudou sem perder o que foi criado ou cancelado na tela enquanto isso."""
    atual = todos()
    for jid, j in atual.items():
        if jid not in jobs:
            jobs[jid] = j          # criado durante o processamento
            continue
        for a_novo, a_tela in zip(jobs[jid]["alvos"], j["alvos"]):
            if a_tela["status"] == "cancelado" and a_novo["status"] != "publicado":
                a_novo.update(status="cancelado", feito_em=a_tela.get("feito_em"))
        if j.get("quando") != jobs[jid].get("quando") and not any(
                a["status"] in ("enviando", "no_youtube") for a in jobs[jid]["alvos"]):
            jobs[jid]["quando"] = j["quando"]   # "publicar agora" feito na tela
    for jid in list(jobs):
        if jid not in atual and jobs[jid].get("_apagado"):
            jobs.pop(jid)
    _salvar(jobs)


def criar(por, video, quando, titulo, legenda, alvos):
    """video = {url, nome, tamanho}; quando = datetime UTC; alvos = [(proj, formato)]."""
    if not alvos:
        raise ValueError("escolha pelo menos um perfil e um formato.")
    if not (video.get("url") or "").startswith("https://"):
        raise ValueError("o vídeo não foi enviado.")
    for proj, fmt in alvos:
        if proj not in PROJETOS or fmt not in FORMATOS:
            raise ValueError("perfil ou formato inválido.")
        if not redes.ligado(FORMATOS[fmt]["rede"], proj):
            raise ValueError(f"{PROJETOS[proj]['nome']} não tem {REDE_NOME[FORMATOS[fmt]['rede']]} conectado.")
    jid = agora().strftime("%Y%m%d%H%M%S") + secrets.token_hex(3)
    job = {"id": jid, "criado_em": agora().isoformat(), "por": por, "video": video, "quando": quando.isoformat(),
           "titulo": (titulo or "").strip()[:150], "legenda": (legenda or "").strip()[:2200],
           "alvos": [{"proj": p, "formato": f, "status": "agendado", "etapa": None, "dados": {}, "tentativas": 0,
                      "erro": None, "link": None} for p, f in alvos]}
    jobs = todos()
    jobs[jid] = job
    _salvar(jobs)
    return job


def cancelar(jid, indice=None):
    jobs = todos()
    job = jobs.get(jid)
    if not job:
        return 0
    n = 0
    for i, a in enumerate(job["alvos"]):
        if (indice is not None and i != indice) or a["status"] in FINAIS:
            continue
        if a["formato"] == "yt_short" and (a.get("dados") or {}).get("video_id"):
            try:
                redes.yt_apagar(a["proj"], a["dados"]["video_id"])
            except Exception as e:
                a["erro"] = f"Cancelado aqui, mas não consegui apagar no YouTube: {e}"[:300]
        a["status"] = "cancelado"
        a["feito_em"] = agora().isoformat()
        n += 1
    _salvar(jobs)
    return n


def tentar_de_novo(jid, indice):
    jobs = todos()
    a = (jobs.get(jid) or {}).get("alvos", [])[indice] if jid in jobs else None
    if a and a["status"] == "erro":
        a.update(status="agendado", etapa=None, dados={}, tentativas=0, erro=None)
        _salvar(jobs)
        return True
    return False


def publicar_agora(jid):
    jobs = todos()
    job = jobs.get(jid)
    if job and _iso(job["quando"]) > agora():
        job["quando"] = agora().isoformat()
        _salvar(jobs)
        return True
    return False


# ------------------------------------------------------------------ etapas
def _passo_youtube(job, a, fim_em):
    d = a["dados"]
    quando = _iso(job["quando"])
    v = job["video"]
    if a["etapa"] in (None, "abrir"):
        tamanho = v.get("tamanho") or redes.blob_tamanho(v["url"])
        v["tamanho"] = tamanho
        publicar_em = quando if quando - agora() > YT_ANTECEDENCIA else None
        d.update(sessao=redes.yt_iniciar(a["proj"], job["titulo"] or job["legenda"][:90], job["legenda"], tamanho,
                                         publicar_em),
                 offset=0, programado=bool(publicar_em))
        a.update(etapa="enviar", status="enviando")
    if a["etapa"] == "enviar":
        while time.monotonic() < fim_em:
            try:
                d["offset"], vid = redes.yt_enviar_parte(a["proj"], d["sessao"], v["url"], d["offset"], v["tamanho"])
            except redes.PublicarErro as e:
                if "expirou" in str(e):
                    a.update(etapa="abrir", dados={})
                raise
            if vid:
                d["video_id"] = vid
                a["link"] = f"https://youtube.com/shorts/{vid}"
                a["etapa"] = "agendado_yt" if d.get("programado") else "feito"
                break
    if a["etapa"] == "agendado_yt":
        a["status"] = "no_youtube"   # enviado; o YouTube publica sozinho no horario
        if agora() >= quando:
            a["etapa"] = "feito"
    if a["etapa"] == "feito":
        _concluir(job, a, "youtube", d.get("video_id"))


def _passo_instagram(job, a, fim_em):
    d = a["dados"]
    if a["etapa"] is None:
        d["container"] = redes.ig_criar_container(a["proj"], a["formato"], job["video"]["url"], job["legenda"])
        d["criado"] = agora().isoformat()
        a.update(etapa="processando", status="enviando")
    if a["etapa"] == "processando":
        cod, info = redes.ig_status_container(a["proj"], d["container"])
        if cod in ("ERROR", "EXPIRED"):
            a.update(etapa=None, dados={})
            raise redes.PublicarErro(f"O Instagram recusou o vídeo ({cod}): {info or 'confira formato 9:16, MP4/H.264, até 90 s no Reels e 60 s no Story'}")
        if cod != "FINISHED":
            if agora() - _iso(d["criado"]) > timedelta(minutes=30):
                a.update(etapa=None, dados={})
                raise redes.PublicarErro("O Instagram não terminou de processar em 30 min.")
            raise redes.Pendente("processando no Instagram")
        mid, link = redes.ig_publicar(a["proj"], d["container"])
        d["media_id"] = mid
        a["link"] = link
        a["etapa"] = "feito"
    if a["etapa"] == "feito":
        _concluir(job, a, "instagram", d.get("media_id"))


def _passo_tiktok(job, a, fim_em):
    d = a["dados"]
    v = job["video"]
    if a["etapa"] is None:
        v["tamanho"] = v.get("tamanho") or redes.blob_tamanho(v["url"])
        texto = (job["legenda"] or job["titulo"])
        d.update(redes.tt_iniciar(a["proj"], texto, v["tamanho"]), parte=0, aberto=agora().isoformat())
        a.update(etapa="enviar", status="enviando")
    if a["etapa"] == "enviar":
        if agora() - _iso(d["aberto"]) > timedelta(minutes=55):   # o link de envio vale 1 h
            a.update(etapa=None, dados={})
            raise redes.PublicarErro("O envio ao TikTok passou de 1 h; recomeça do zero.")
        while d["parte"] < d["total"] and time.monotonic() < fim_em:
            redes.tt_enviar_parte(d["upload_url"], v["url"], d["parte"], d["pedaco"], d["total"], v["tamanho"])
            d["parte"] += 1
        if d["parte"] >= d["total"]:
            a["etapa"] = "processando"
            d["enviado"] = agora().isoformat()
    if a["etapa"] == "processando":
        st, post_id, motivo = redes.tt_status(a["proj"], d["publish_id"])
        if st == "FAILED":
            a.update(etapa=None, dados={})
            raise redes.PublicarErro(f"O TikTok recusou o vídeo: {motivo or 'sem motivo informado'}")
        if st != "PUBLISH_COMPLETE":
            if agora() - _iso(d["enviado"]) > timedelta(minutes=60):
                raise redes.PublicarErro(f"O TikTok não concluiu em 1 h (status {st}).")
            raise redes.Pendente(f"TikTok: {st}")
        d["post_id"] = post_id
        if post_id:
            a["link"] = f"https://www.tiktok.com/video/{post_id}"
        if d.get("privacidade") and d["privacidade"] != "PUBLIC_TO_EVERYONE":
            a["aviso"] = (f"Publicado como {d['privacidade']}: o app do TikTok ainda não foi aprovado na auditoria, "
                          "então o vídeo fica privado até a aprovação.")
        a["etapa"] = "feito"
    if a["etapa"] == "feito":
        _concluir(job, a, "tiktok", d.get("post_id") or d.get("publish_id"))


PASSOS = {"youtube": _passo_youtube, "instagram": _passo_instagram, "tiktok": _passo_tiktok}


def _concluir(job, a, rede, item_id):
    if a["status"] == "publicado":
        return
    a.update(status="publicado", erro=None, feito_em=agora().isoformat())
    if item_id:
        ids = store.get("agenda_ids", {}) or {}
        ids[f"{rede}:{item_id}"] = {"titulo": job["titulo"] or None, "job": job["id"]}
        if len(ids) > 2000:
            ids = dict(list(ids.items())[-2000:])
        store.put("agenda_ids", ids)
    try:
        from .sync import novo_evento
        nome = PROJETOS[a["proj"]]["nome"]
        novo_evento("publicado", a["proj"], f"{nome}: publicado no {FORMATOS[a['formato']]['nome']}",
                    job["titulo"] or (job["legenda"] or "")[:120], a.get("link"))
    except Exception:
        log.exception("aviso de publicacao falhou")


def _avisar_erro(job, a):
    try:
        from .sync import novo_evento
        nome = PROJETOS[a["proj"]]["nome"]
        novo_evento("erro", a["proj"], f"{nome}: erro ao publicar no {FORMATOS[a['formato']]['nome']}",
                    (a.get("erro") or "")[:200])
    except Exception:
        log.exception("aviso de erro falhou")


def _na_hora(job, a):
    rede = FORMATOS[a["formato"]]["rede"]
    if rede == "youtube":
        return True   # envia ja; o YouTube publica no horario
    return agora() >= _iso(job["quando"])


def processar(orcamento=ORCAMENTO_S):
    """Anda uma etapa de cada alvo pendente. Devolve quantos alvos mudaram."""
    jobs = todos()
    pendentes = [(j, a) for j in jobs.values() for a in j["alvos"] if a["status"] not in FINAIS]
    if not pendentes and not _limpar_videos(jobs, so_checar=True):
        return 0
    if not store.trava("agenda", orcamento + 15):
        return 0
    mudou = 0
    fim_em = time.monotonic() + orcamento
    try:
        jobs = todos()   # le de novo com a trava
        for job in sorted(jobs.values(), key=lambda j: j["quando"]):
            for a in job["alvos"]:
                if a["status"] in FINAIS or time.monotonic() >= fim_em:
                    continue
                if a.get("espera_ate") and agora() < _iso(a["espera_ate"]):
                    continue
                if not _na_hora(job, a):
                    continue
                antes = (a["status"], a["etapa"])
                try:
                    PASSOS[FORMATOS[a["formato"]]["rede"]](job, a, fim_em)
                    a.pop("espera_ate", None)
                except redes.Pendente as e:
                    a["nota"] = str(e)[:200]
                    a["espera_ate"] = (agora() + timedelta(seconds=30)).isoformat()
                except Exception as e:
                    a["tentativas"] = a.get("tentativas", 0) + 1
                    a["erro"] = (str(e) or type(e).__name__)[:300]
                    log.warning("agenda %s %s: %s", a["proj"], a["formato"], e)
                    if a["tentativas"] >= MAX_TENTATIVAS or isinstance(e, redes.TokenIG):
                        a.update(status="erro", feito_em=agora().isoformat())
                        _avisar_erro(job, a)
                    else:
                        a["espera_ate"] = (agora() + timedelta(minutes=2 * a["tentativas"])).isoformat()
                if (a["status"], a["etapa"]) != antes:
                    mudou += 1
                _gravar(jobs)   # salva a cada passo (o envio pode ser cortado no meio)
        _limpar_videos(jobs)
        _gravar(jobs)
    finally:
        store.soltar("agenda")
    return mudou


def _limpar_videos(jobs, so_checar=False):
    """Apaga do Blob o video de agendamentos terminados ha mais de 2 dias (libera espaco)."""
    velhos = []
    for j in jobs.values():
        v = j.get("video") or {}
        if v.get("apagado") or not v.get("url"):
            continue
        if all(a["status"] in FINAIS for a in j["alvos"]):
            ult = max((_iso(a.get("feito_em")) for a in j["alvos"] if a.get("feito_em")), default=None) \
                or _iso(j["criado_em"])
            if agora() - ult > APAGAR_VIDEO_APOS:
                velhos.append(j)
    if so_checar or not velhos:
        return bool(velhos)
    try:
        redes.blob_apagar([j["video"]["url"] for j in velhos])
        for j in velhos:
            j["video"]["apagado"] = True
    except Exception:
        log.exception("apagar videos do blob falhou")
    return True


def pendentes_do_perfil(proj):
    """Alvos ainda nao publicados, no formato de post do app (status scheduled), para as listas."""
    out = {}
    for j in todos().values():
        for i, a in enumerate(j["alvos"]):
            if a["proj"] != proj or a["status"] in FINAIS or a["status"] == "no_youtube":
                continue
            f = FORMATOS[a["formato"]]
            out[f"ag:{j['id']}:{i}"] = {"rede": f["rede"], "status": "scheduled", "dueAt": j["quando"], "sentAt": None,
                                        "link": None, "titulo": j["titulo"] or (j["legenda"] or "(sem título)")[:140],
                                        "tipo": f["tipo"], "metricas": {}, "fonte": "agenda", "avisado": True}
    return out
