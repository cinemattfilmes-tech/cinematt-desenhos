"""Configuração do robô CINEMATT DESENHOS. No Render vem das variáveis de ambiente; no PC, do .env da pasta
"organizador animes" (que nunca sobe pro GitHub). Cópia própria do robô dos animes (fase1), sem dividir sessão."""
import os
from pathlib import Path


def _ler_env():
    valores = {}
    aqui = Path(__file__).resolve().parent
    for arq in (aqui.parent.parent / ".env", aqui.parent / ".env", aqui / ".env"):
        if arq.exists():
            for linha in arq.read_text(encoding="utf-8").splitlines():
                linha = linha.strip()
                if linha and not linha.startswith("#") and "=" in linha:
                    k, v = linha.split("=", 1)
                    valores.setdefault(k.strip(), v.strip())
    return valores


_ENV = _ler_env()


def get(nome, padrao=None):
    return os.environ.get(nome) or _ENV.get(nome) or padrao


API_ID = int(get("API_ID", "0"))
API_HASH = get("API_HASH")
# leitura (matt): enxerga as fontes. NUNCA a TG_SESSION_LEITURA (é do robô dos animes no Render).
SESSAO_LEITURA = get("TG_SESSION_LEITURA_DESENHOS") or get("TG_SESSION_LEITURA_PC")
SESSAO_CRIADORA = get("TG_SESSION_DESENHOS")        # conta nova só dos desenhos: cria canais e posta
BOT_TOKEN = get("PAINEL_DESENHOS_BOT_TOKEN")        # bot de panorama dos desenhos (opcional)
DONO_IDS = {int(x) for x in (get("PAINEL_DONO_IDS", "5962720903,8441312863,9112448206")).split(",") if x.strip()}
TMDB_API_KEY = get("TMDB_API_KEY")
SUPABASE_URL = get("SUPABASE_URL", "https://rofaodvlkyrdjqpbbyzu.supabase.co")
SUPABASE_KEY = get("SUPABASE_SECRET_KEY")           # chave secreta do projeto cinematt-animes (tabelas d_*)
CANAL_VITRINE_ID = int(get("CINEMATT_DESENHOS_ID", "5723747839"))  # id sem o -100 (PeerChannel)   # 🌈 CINEMATT Desenhos (posts com ▶️ ASSISTIR)
MODO_VIDEO = get("MODO_VIDEO", "passagem")          # 'passagem' (leitura → canal de passagem → criadora) ou 'direto'
LIMITE_CANAIS = int(get("LIMITE_CANAIS", "500"))    # conta sem Premium: 500 canais
LIMITE_PCT = float(get("LIMITE_PCT", "0.99"))


def cliente(qual):
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    sessao = {"leitura": SESSAO_LEITURA, "criadora": SESSAO_CRIADORA}.get(qual)
    if not sessao:
        raise SystemExit(f"Falta a sessão '{qual}' (TG_SESSION_LEITURA_DESENHOS / TG_SESSION_DESENHOS)")
    c = TelegramClient(StringSession(sessao), API_ID, API_HASH)
    c.flood_sleep_threshold = 60
    return c


INSTANCIA = None     # id desta instância (app.py); só a "instancia_ativa" do Supabase publica


def sou_ativo():
    import supa
    return INSTANCIA is None or supa.config_get("instancia_ativa") == INSTANCIA
