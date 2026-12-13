"""Preparação de uma vez só (no PC).

  python robo/montar.py --checar        só lê: quem é cada sessão, bot, Supabase, CINEMATT Desenhos
  python robo/montar.py --passagem      cria o canal de passagem (dono: criadora; leitura como admin)  [ESCREVE]
  python robo/montar.py --um TIPO ID    publica 1 título agora, mesmo pausado (teste)                   [ESCREVE]
"""
import asyncio
import sys

import cfg
import supa
from publicador import Publicador, montar_passagem


async def avisar(t, **_):
    print("AVISO:", t, flush=True)


async def main(args):
    modo = args[0] if args else "--checar"
    cri = cfg.cliente("criadora")
    await cri.start()
    lei = None
    if cfg.MODO_VIDEO == "passagem" or modo == "--passagem":
        lei = cfg.cliente("leitura")
        await lei.start()
    if modo == "--checar":
        eu = await cri.get_me()
        print("Criadora:", eu.first_name, f"@{eu.username}", eu.id, "Premium:", bool(eu.premium))
        if lei:
            e2 = await lei.get_me()
            print("Leitura:", e2.first_name, f"@{e2.username}", e2.id)
        try:
            print("Supabase: fila com", supa.contar("fila"), "itens · pausado =", supa.config_get("pausado"))
        except BaseException as e:
            print("Supabase: ainda sem acesso ->", e)
        print("CINEMATT Desenhos id:", cfg.CANAL_VITRINE_ID)
        async for d in cri.iter_dialogs():
            if d.is_channel and "DESENHOS" in (d.name or "").upper() and "CINEMATT" in (d.name or "").upper():
                print("   achei:", d.name, d.entity.id)
    elif modo == "--passagem":
        pid = supa.config_get("passagem_id")
        print("Já existe:", pid) if pid else print("Canal de passagem criado:", await montar_passagem(cri, lei))
    elif modo == "--um":
        pub = Publicador(cri, lei, avisar)
        await pub.preparar()
        item = {"tmdb_tipo": args[1], "tmdb_id": int(args[2])}
        canal, n, post = await pub.publicar(item)
        supa.update("fila", f"tmdb_tipo=eq.{args[1]}&tmdb_id=eq.{args[2]}", {"estado": "feito"})
        print("Feito:", canal["titulo"], n, "vídeos; post:", post)
    await cri.disconnect()
    if lei:
        await lei.disconnect()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
