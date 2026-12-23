"""Serviço do Render (mesmo molde do botposts): Flask com /health para o UptimeRobot + publicador + bot de panorama.
Começa sempre respeitando o 'pausado' do Supabase (vem 'sim' de fábrica): nada é publicado até o /retomar."""
import asyncio
import os
import threading
import time

from flask import Flask

import cfg
import supa
from painel import Painel
from publicador import Publicador

web = Flask(__name__)
estado = {"inicio": time.time(), "vivo": None, "erro": None}


@web.get("/")
def raiz():
    return "organizador CINEMATT DESENHOS"


@web.get("/health")
def health():
    vivo = estado["vivo"]
    ok = (vivo is not None and time.time() - vivo < 300) or time.time() - estado["inicio"] < 240
    return ({"ok": ok, "erro": estado["erro"]}, 200 if ok else 503)


def servidor_web():
    web.run(host="0.0.0.0", port=int(os.environ.get("PORT", "10000")))


async def batimento():
    while True:
        estado["vivo"] = time.time()
        await asyncio.sleep(30)


def acordado():
    """Plano grátis do Render dorme após 15 min sem visita: o próprio serviço se visita a cada 10 min
    (o dos animes usa o UptimeRobot; aqui não depende de nada de fora)."""
    import requests
    url = os.environ.get("RENDER_EXTERNAL_URL")
    while url:
        time.sleep(600)
        try:
            requests.get(url + "/health", timeout=30)
        except Exception:
            pass


async def principal():
    # Numa atualização o Render liga a versão nova antes de desligar a antiga. Espera a antiga sair antes de
    # conectar no Telegram: as mesmas sessões em dois lugares ao mesmo tempo podem derrubar o login.
    await asyncio.sleep(int(os.environ.get("ESPERA_INICIO", "45")))
    # trava "um robô só": esta instância vira a ativa; a antiga vê isso no laço e para de publicar (Zootopia saiu
    # com o post 2 vezes quando as duas versões rodaram juntas numa atualização, 13/12)
    import uuid
    cfg.INSTANCIA = f"{os.environ.get('RENDER_INSTANCE_ID', 'pc')}-{uuid.uuid4().hex[:6]}"
    supa.config_set("instancia_ativa", cfg.INSTANCIA)
    painel = Painel()
    await painel.iniciar()                            # sem bot: os avisos ficam só no Supabase (d_evento)
    criadora = cfg.cliente("criadora")
    await criadora.start()
    leitura = None
    if cfg.MODO_VIDEO == "passagem":
        leitura = cfg.cliente("leitura")
        await leitura.start()
    pub = Publicador(criadora, leitura, painel.avisar)
    asyncio.create_task(batimento())
    await painel.avisar("🔌 Organizador ligado. " + ("⏸ Está PAUSADO: /retomar para publicar."
                                                      if supa.config_get("pausado", "sim") == "sim" else "▶️ Rodando."))
    while True:
        try:
            await pub.rodar()
        except Exception as e:                      # erro inesperado: avisa, pausa e espera o /retomar
            estado["erro"] = f"{e.__class__.__name__}: {e}"
            # queda de internet/Supabase é passageira: espera e continua (em 22/12 um SSLError deixou o robô pausado
            # a noite toda). OSError cobre os erros do requests, de conexão e de tempo-limite.
            if isinstance(e, (OSError, asyncio.TimeoutError)) or "Supabase fora do ar" in str(e):
                print(f"Conexão caiu ({estado['erro'][:200]}); tento de novo em 2 min", flush=True)
                await asyncio.sleep(120)
                continue
            supa.config_set("pausado", "sim")
            await painel.avisar(f"🛑 Erro inesperado no publicador: {estado['erro']}. Pausei; /retomar quando quiser.")
            await asyncio.sleep(60)


if __name__ == "__main__":
    threading.Thread(target=servidor_web, daemon=True).start()
    threading.Thread(target=acordado, daemon=True).start()
    asyncio.run(principal())
