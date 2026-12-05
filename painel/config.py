"""Projetos, cupons e variaveis de ambiente."""
import os
from zoneinfo import ZoneInfo

APP_NOME = "Auditoria - Fábrica de Reels IA"
TZ = ZoneInfo("America/Sao_Paulo")

# Ordem fixa = cor fixa nos graficos (paleta validada para daltonismo no fundo azul-noite).
PROJETOS = {
    "aquilo": {"nome": "Como Funciona Aquilo", "cupom": "COMO", "buffer_env": "BUFFER_KEY_AQUILO", "cor": "#338ced"},
    "john": {"nome": "John Sofredor", "cupom": "SOFREDOR", "buffer_env": "BUFFER_KEY_JOHN", "cor": "#e76624"},
    "diario": {"nome": "Diário De Um Claude", "cupom": "DIARIO", "buffer_env": "BUFFER_KEY_DIARIO", "cor": "#00a888"},
    "chef": {"nome": "Chef Claude", "cupom": "CHEF", "buffer_env": "BUFFER_KEY_CHEF", "cor": "#d28e05"},
    "claude-por-dia": {"nome": "Um Claude Por Dia", "cupom": "CLAUDE", "buffer_env": "BUFFER_KEY_CLAUDE_POR_DIA", "cor": "#e24d8b"},
}
CUPOM_PROJ = {p["cupom"]: k for k, p in PROJETOS.items()}

REDES = ("instagram", "tiktok", "youtube")
REDE_NOME = {"instagram": "Instagram", "tiktok": "TikTok", "youtube": "YouTube"}
REDE_COR = {"instagram": "#c24fd0", "tiktok": "#139e99", "youtube": "#e0534b"}

SITE_VENDAS = "https://fabricadereelsia.netlify.app/"


def env(nome, padrao=""):
    return os.environ.get(nome, padrao).strip()
