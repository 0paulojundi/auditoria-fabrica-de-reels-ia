"""Projetos, produtos e variaveis de ambiente."""
import os
from zoneinfo import ZoneInfo

APP_NOME = "Auditoria - Fábrica de Reels IA"
TZ = ZoneInfo("America/Sao_Paulo")

# Ordem fixa = cor fixa nos graficos (paleta validada para daltonismo no fundo azul-noite).
PROJETOS = {
    "aquilo": {"nome": "Como Funciona Aquilo", "tag": "COMO", "site": "https://como-funciona-aquilo.vercel.app/", "buffer_env": "BUFFER_KEY_AQUILO", "cor": "#338ced"},
    "john": {"nome": "John Sofredor", "tag": "SOFREDOR", "site": "https://john-sofredor.vercel.app/", "buffer_env": "BUFFER_KEY_JOHN", "cor": "#e76624"},
    "diario": {"nome": "Diário De Um Claude", "tag": "DIARIO", "site": "https://diario-de-um-claude.vercel.app/", "buffer_env": "BUFFER_KEY_DIARIO", "cor": "#00a888"},
    "chef": {"nome": "Chef Claude", "tag": "CHEF", "site": "https://chef-claude.vercel.app/", "buffer_env": "BUFFER_KEY_CHEF", "cor": "#d28e05"},
    "claude-por-dia": {"nome": "Um Claude Por Dia", "tag": "CLAUDE", "site": "https://um-claude-por-dia.vercel.app/", "buffer_env": "BUFFER_KEY_CLAUDE_POR_DIA", "cor": "#e24d8b"},
}
# @ de cada perfil nas redes (usado para ligar a conta certa ao perfil ao conectar pela Meta e pelo TikTok).
ARROBAS = {"aquilo": ("comofuncionaaquilo",), "john": ("johnsofredor", "john_sofredor"),
           "diario": ("diariodeumclaude",), "chef": ("chef.claude.code", "chefclaudecode"),
           "claude-por-dia": ("umclaudepordia",)}
# Codigo de rastreio de cada perfil: vai no link de venda (?sck=COMO) e identifica de qual perfil veio a venda.
TAG_PROJ = {p["tag"]: k for k, p in PROJETOS.items()}

# Produtos da Kiwify (precos conferidos no painel). Kit e Automacao existem uma vez por perfil, com o perfil
# entre parenteses no nome (ex.: 'Kit de Criacao de Reels com IA (John Sofredor)'); sem parenteses e o do Um Claude
# Por Dia. Os bumps existem avulsos (1 e 2) e juntos (1 + 2). preco em centavos.
# "chaves" sao trechos do nome do produto na Kiwify (sem acento, minusculo) usados para reconhecer cada um.
# Order bumps entram no faturamento: cada bump vendido soma ao produto dele e ao total da venda.
PRODUTOS = {
    "kit": {"nome": "Kit de Criação de Reels com IA", "preco": 2790, "bump": False, "chaves": ("kit de criacao", "kit de cria")},
    "automacao": {"nome": "Automação de Postagem e Monetização", "preco": 3790, "bump": False,
                  "chaves": ("automacao de postagem", "automacao e monetizacao", "postflow")},
    "bump12": {"nome": "Bump · Ganchos + Legendas e Cartelas", "preco": 1490, "bump": True,
               "chaves": ("bump 1 + 2", "ganchos + legendas", "pacote bonus")},
    "bump3": {"nome": "Bump · Planilha de Métricas e Calendário", "preco": 1490, "bump": True,
              "chaves": ("bump 3", "planilha de metricas", "metricas e calendario")},
    "bump1": {"nome": "Bump 1 · Banco de 100 Ganchos", "preco": 890, "bump": True,
              "chaves": ("bump 1", "banco de 100 ganchos")},
    "bump2": {"nome": "Bump 2 · Legendas e Cartelas", "preco": 1290, "bump": True,
              "chaves": ("bump 2", "legendas e cartelas")},
}

REDES = ("instagram", "tiktok", "youtube")
REDE_NOME = {"instagram": "Instagram", "tiktok": "TikTok", "youtube": "YouTube"}
REDE_COR = {"instagram": "#c24fd0", "tiktok": "#139e99", "youtube": "#e0534b"}

# Trecho do nome do produto na Kiwify (sem acento, minusculo) que identifica o perfil.
NOME_PROJ = {"diario de um claude": "diario", "john sofredor": "john", "como funciona aquilo": "aquilo",
             "chef claude": "chef", "um claude por dia": "claude-por-dia"}

# Kit e Automacao sem perfil no nome (os originais da Kiwify) sao do Um Claude Por Dia.
PERFIL_SEM_NOME = "claude-por-dia"

# Sites de vendas dos perfis (Vercel): ver "site" em PROJETOS. Este e o do Um Claude Por Dia.
SITE_VENDAS = PROJETOS["claude-por-dia"]["site"]


def env(nome, padrao=""):
    return os.environ.get(nome, padrao).strip()
