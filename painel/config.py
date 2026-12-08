"""Projetos, produtos e variaveis de ambiente."""
import os
from zoneinfo import ZoneInfo

APP_NOME = "Auditoria - Fábrica de Reels IA"
TZ = ZoneInfo("America/Sao_Paulo")

# Ordem fixa = cor fixa nos graficos (paleta validada para daltonismo no fundo azul-noite).
PROJETOS = {
    "aquilo": {"nome": "Como Funciona Aquilo", "tag": "COMO", "buffer_env": "BUFFER_KEY_AQUILO", "cor": "#338ced"},
    "john": {"nome": "John Sofredor", "tag": "SOFREDOR", "buffer_env": "BUFFER_KEY_JOHN", "cor": "#e76624"},
    "diario": {"nome": "Diário De Um Claude", "tag": "DIARIO", "buffer_env": "BUFFER_KEY_DIARIO", "cor": "#00a888"},
    "chef": {"nome": "Chef Claude", "tag": "CHEF", "buffer_env": "BUFFER_KEY_CHEF", "cor": "#d28e05"},
    "claude-por-dia": {"nome": "Um Claude Por Dia", "tag": "CLAUDE", "buffer_env": "BUFFER_KEY_CLAUDE_POR_DIA", "cor": "#e24d8b"},
}
# Codigo de rastreio de cada perfil: vai no link de venda (?sck=COMO) e identifica de qual perfil veio a venda.
TAG_PROJ = {p["tag"]: k for k, p in PROJETOS.items()}

# Produtos da Kiwify. preco em centavos (None = vale o valor que a Kiwify informar na venda).
# "chaves" sao trechos do nome do produto na Kiwify (sem acento, minusculo) usados para reconhecer cada um.
# Order bumps entram no faturamento: cada bump vendido soma ao produto dele e ao total da venda.
PRODUTOS = {
    "kit": {"nome": "Kit de Criação de Reels com IA", "preco": 2790, "bump": False, "chaves": ("kit de criacao", "kit de cria")},
    "automacao": {"nome": "Automação de Postagem e Monetização", "preco": 3790, "bump": False,
                  "chaves": ("automacao de postagem", "automacao e monetizacao", "postflow")},
    "bonus": {"nome": "Bump · Pacote Bônus (Ganchos + Legendas)", "preco": None, "bump": True,
              "chaves": ("pacote bonus", "bonus")},
    "ganchos": {"nome": "Bump · Banco de 100 Ganchos", "preco": None, "bump": True, "chaves": ("gancho",)},
    "legendas": {"nome": "Bump · Legendas e Cartelas", "preco": None, "bump": True, "chaves": ("legenda", "cartela")},
    "metricas": {"nome": "Bump · Métricas e Calendário", "preco": None, "bump": True,
                 "chaves": ("metrica", "calendario")},
}

REDES = ("instagram", "tiktok", "youtube")
REDE_NOME = {"instagram": "Instagram", "tiktok": "TikTok", "youtube": "YouTube"}
REDE_COR = {"instagram": "#c24fd0", "tiktok": "#139e99", "youtube": "#e0534b"}

SITE_VENDAS = "https://fabricadereelsia.netlify.app/"


def env(nome, padrao=""):
    return os.environ.get(nome, padrao).strip()
