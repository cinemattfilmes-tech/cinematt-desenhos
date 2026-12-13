"""Bot de panorama dos desenhos (token PAINEL_DESENHOS_BOT_TOKEN): avisos na hora e comandos /status, /pausar, /retomar, /fila, /revisao, /erros,
/mensagemfinal (guarda a mensagem de finalização dos canais), /vermensagemfinal, /apagarmensagemfinal.
Só responde aos donos (PAINEL_DONO_IDS). Para receber avisos, o dono precisa mandar /start ao bot uma vez."""
from telethon import Button, TelegramClient, events
from telethon.sessions import StringSession

import json

import cfg
import supa


class Painel:
    def __init__(self):
        self.bot = TelegramClient(StringSession(), cfg.API_ID, cfg.API_HASH) if cfg.BOT_TOKEN else None

    async def iniciar(self):
        if not self.bot:
            return
        await self.bot.start(bot_token=cfg.BOT_TOKEN)
        b = self.bot
        eu = await b.get_me()
        print(f"[painel] bot @{eu.username} ligado; donos: {sorted(cfg.DONO_IDS)}", flush=True)

        def dono(ev):
            return ev.sender_id in cfg.DONO_IDS

        esperando_final = set()

        async def responder(ev, texto, **kw):
            return await ev.respond(texto, silent=True, **kw)

        @b.on(events.NewMessage(pattern=r"^/mensagemfinal"))
        async def final_pedir(ev):
            if dono(ev):
                esperando_final.add(ev.sender_id)
                await responder(ev, "✍️ Manda agora a mensagem de finalização, do jeito que deve sair (quebras de linha, "
                               "negrito, emojis Premium). Ela vai no fim de cada canal concluído. /cancelar para desistir.")

        @b.on(events.NewMessage(pattern=r"^/cancelar"))
        async def final_cancelar(ev):
            if dono(ev) and ev.sender_id in esperando_final:
                esperando_final.discard(ev.sender_id)
                await responder(ev, "Ok, nada mudou.")

        @b.on(events.NewMessage(func=lambda e: e.sender_id in esperando_final and not (e.raw_text or "").startswith("/")))
        async def final_guardar(ev):
            esperando_final.discard(ev.sender_id)
            ents = [[type(x).__name__, {k: v for k, v in x.to_dict().items() if k != "_"}] for x in (ev.message.entities or [])]
            supa.config_set("mensagem_final", json.dumps({"texto": ev.message.message or "", "entidades": ents},
                                                         ensure_ascii=False))
            await responder(ev, "✅ Mensagem de finalização guardada. Vai no fim de cada canal concluído daqui pra frente "
                           "(e nos que já estão completos). /vermensagemfinal para ver.")

        @b.on(events.NewMessage(pattern=r"^/vermensagemfinal"))
        async def final_ver(ev):
            if not dono(ev):
                return
            m = mensagem_final()
            if not m:
                await responder(ev, "Nenhuma mensagem de finalização guardada. Use /mensagemfinal.")
                return
            await responder(ev, "Assim (emoji Premium aparece como o emoji comum aqui no bot; no canal sai o Premium):")
            await b.send_message(ev.chat_id, m[0], formatting_entities=m[1], silent=True)

        @b.on(events.NewMessage(pattern=r"^/apagarmensagemfinal"))
        async def final_apagar(ev):
            if dono(ev):
                supa.config_set("mensagem_final", "")
                await responder(ev, "🗑 Mensagem de finalização desligada.")

        @b.on(events.NewMessage(pattern=r"^/start"))
        async def start(ev):
            if not dono(ev):
                supa.evento("aviso", f"/start de quem não é dono: id {ev.sender_id}")
                print(f"[painel] /start de quem não é dono: id {ev.sender_id}", flush=True)
                await responder(ev, f"Este bot é só dos donos do CINEMATT Desenhos. Seu ID: {ev.sender_id}")
                return
            supa.config_set(f"chat_dono_{ev.sender_id}", ev.chat_id)
            await responder(ev, "👋 Organizador CINEMATT DESENHOS. Vou te avisar aqui.\n/status · /fila · /revisao · /erros · /pausar · /retomar\n"
                           "/mensagemfinal · /vermensagemfinal · /apagarmensagemfinal")

        @b.on(events.NewMessage(pattern=r"^/status"))
        async def status(ev):
            if dono(ev):
                await responder(ev, self.texto_status())

        @b.on(events.NewMessage(pattern=r"^/pausar"))
        async def pausar(ev):
            if dono(ev):
                supa.config_set("pausado", "sim")
                await responder(ev, "⏸ Pausado. O episódio em andamento termina e nada novo começa. /retomar para voltar.")

        @b.on(events.NewMessage(pattern=r"^/retomar"))
        async def retomar(ev):
            if dono(ev):
                supa.config_set("pausado", "não")
                await responder(ev, "▶️ Retomado.")

        @b.on(events.NewMessage(pattern=r"^/fila"))
        async def fila(ev):
            if not dono(ev):
                return
            prox = supa.select("fila", "estado=in.(esperando,fazendo)", ordem="estado.asc,prioridade.desc", limite=10)
            nomes = {(a["tmdb_tipo"], a["tmdb_id"]): a["nome"] for a in supa.select(
                "anime", "tmdb_id=in.(" + ",".join(str(p["tmdb_id"]) for p in prox) + ")")} if prox else {}
            linhas = [f"{'▶️' if p['estado'] == 'fazendo' else '•'} {nomes.get((p['tmdb_tipo'], p['tmdb_id']), p['tmdb_id'])}"
                      for p in prox]
            await responder(ev, "📋 Próximos:\n" + ("\n".join(linhas) or "fila vazia"))

        @b.on(events.NewMessage(pattern=r"^/erros"))
        async def erros(ev):
            if not dono(ev):
                return
            ers = supa.select("fila", "estado=eq.erro", ordem="atualizado_em.desc", limite=15)
            await responder(ev, "⚠️ Com erro (3 tentativas):\n" + ("\n".join(f"• {e['tmdb_tipo']} {e['tmdb_id']}: {e['erro'][:120]}"
                                                                  for e in ers) or "nenhum"))

        @b.on(events.NewMessage(pattern=r"^/revisao"))
        async def revisao(ev):
            if dono(ev):
                await responder(ev, "📝 Na Fase 1 só os casos simples são publicados. A lista de revisão da Fase 0 "
                               "(desenhos que não fecharam) fica guardada; nada dela vai para o canal.")

    def texto_status(self):
        cont = {}
        for estado in ("esperando", "fazendo", "feito", "erro"):
            cont[estado] = supa.contar("fila", f"estado=eq.{estado}")
        ritmo = {r["acao"]: r for r in supa.select("ritmo")}
        ev = supa.select("evento", ordem="id.desc", limite=5)
        envios = supa.select("envio", ordem="enviado_em.desc", limite=1)
        linhas = [
            "⏸ PAUSADO" if supa.config_get("pausado", "sim") == "sim" else "▶️ RODANDO",
            f"Fila: {cont['esperando']} esperando · {cont['fazendo']} fazendo · {cont['feito']} feitos · {cont['erro']} com erro",
            f"Canais na conta: {supa.config_get('canais_conta', '?')}/{cfg.LIMITE_CANAIS}",
            "Ritmo: " + " · ".join(f"{a} {float(r['intervalo_s']):.0f}s" for a, r in ritmo.items()),
        ]
        ult = [r for r in ritmo.values() if r.get("ultimo_flood_em")]
        if ult:
            u = max(ult, key=lambda r: r["ultimo_flood_em"])
            linhas.append(f"Último FloodWait: {u['ultimo_flood_s']}s em '{u['acao']}' ({u['ultimo_flood_em'][:16]})")
        if envios:
            linhas.append(f"Último envio: {envios[0]['enviado_em'][:16]} UTC")
        if ev:
            linhas.append("\nÚltimos eventos:\n" + "\n".join(f"{e['texto'][:110]}" for e in ev))
        return "\n".join(linhas)

    async def avisar(self, texto, liberar=None):
        supa.evento("aviso", texto)
        if not self.bot:
            return
        for uid in cfg.DONO_IDS:
            chat = supa.config_get(f"chat_dono_{uid}")
            if chat:
                try:
                    await self.bot.send_message(int(chat), texto, silent=True)
                except Exception:
                    pass


def mensagem_final():
    """(texto, entidades) da mensagem de finalização guardada pelo /mensagemfinal, ou None."""
    from telethon.tl import types
    bruto = supa.config_get("mensagem_final")
    if not bruto:
        return None
    m = json.loads(bruto)
    ents = []
    for nome, campos in m.get("entidades", []):
        cls = getattr(types, nome, None)
        if cls:
            ents.append(cls(**campos))
    return m["texto"], ents
