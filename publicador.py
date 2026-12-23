"""Publicador dos DESENHOS (cópia do dos animes): pega o próximo título da fila e monta o canal (canal → foto → post →
episódios → post no 🌈 CINEMATT Desenhos). Tudo que é feito é gravado no Supabase na hora, então um reinício continua de onde parou.

Contas:
  criadora (conta nova dos desenhos): cria canais, envia episódios, posta no 🌈 CINEMATT Desenhos.
  leitura (matt): só no modo 'passagem' — copia o episódio do grupo-fonte para o canal de passagem.
"""
import asyncio
import re
import io
import random
import time
from pathlib import Path

import requests
from telethon import errors, utils
from telethon.tl.functions.channels import CreateChannelRequest, DeleteChannelRequest, EditAdminRequest, EditPhotoRequest, GetFullChannelRequest
from telethon.tl.functions.messages import (EditMessageRequest, ExportChatInviteRequest, GetDialogFiltersRequest, SendMediaRequest,
                                            UpdateDialogFilterRequest, UploadMediaRequest)
from telethon.tl.types import (ChatAdminRights, DialogFilter, InputChatUploadedPhoto, InputDocument, InputMediaDocument,
                               InputMediaUploadedPhoto, InputPeerChannel, InputPeerSelf, InputPhoto, MessageMediaPhoto, PeerChannel)

import cfg
import legendas as L
import supa

PISO = {"criar_canal": 300, "enviar": 3, "post": 20}        # segurança fixa (PDF): nunca abaixo disso
CAPA = Path(__file__).resolve().parent / "capa.jpg"


class Parar(Exception):
    """Para o publicador inteiro (FloodWait > 2 h, PEER_FLOOD, bloqueio de criação, conta cheia...)."""


def agora():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Ritmo:
    """Intervalo mínimo por ação; encolhe 10% a cada hora sem FloodWait e dobra quando aparece um."""

    def __init__(self):
        self.ultimo = {}
        self.carregar()

    def carregar(self):
        self.int = {r["acao"]: float(r["intervalo_s"]) for r in supa.select("ritmo")}
        self.sem_flood_desde = time.time()

    async def esperar(self, acao):
        intervalo = self.int.get(acao, 10)
        falta = self.ultimo.get(acao, 0) + intervalo * random.uniform(1.0, 1.3) - time.time()
        if falta > 0:
            await asyncio.sleep(falta)
        self.ultimo[acao] = time.time()
        if time.time() - self.sem_flood_desde > 3600:        # 1 h sem aviso: acelera 10%
            for a in self.int:
                self.int[a] = max(PISO.get(a, 3), self.int[a] * 0.9)
                supa.update("ritmo", f"acao=eq.{a}", {"intervalo_s": self.int[a], "atualizado_em": agora()})
            self.sem_flood_desde = time.time()

    async def flood(self, acao, segundos, aviso):
        self.sem_flood_desde = time.time()
        supa.update("ritmo", f"acao=eq.{acao}", {"ultimo_flood_s": segundos, "ultimo_flood_em": agora()})
        if segundos > 7200:
            raise Parar(f"FloodWait de {segundos // 60} min em '{acao}'")
        self.int[acao] = self.int.get(acao, 10) * 2
        supa.update("ritmo", f"acao=eq.{acao}", {"intervalo_s": self.int[acao], "atualizado_em": agora()})
        if segundos > 300:
            await aviso(f"⏳ FloodWait de {segundos // 60} min em '{acao}'. Esperando e reduzindo o ritmo dessa ação.")
        await asyncio.sleep(segundos + 5)


class Publicador:
    def __init__(self, criadora, leitura, aviso):
        self.cri, self.lei, self.aviso = criadora, leitura, aviso
        self.ritmo = Ritmo()
        self.envios_seguidos = 0
        self.capa = None
        self.passagem = None
        self.dest = None

    # ------------------------------------------------------------------ chamadas com FloodWait tratado
    async def chamar(self, acao, coro_fn):
        for tentativa in range(3):
            await self.ritmo.esperar(acao)
            try:
                return await coro_fn()
            except errors.FloodWaitError as e:
                await self.ritmo.flood(acao, e.seconds, self.aviso)
            except (errors.PeerFloodError, errors.ChannelsTooMuchError, errors.UserRestrictedError) as e:
                raise Parar(f"{e.__class__.__name__}: o Telegram limitou a conta")
            except (errors.ServerError, ConnectionError, asyncio.TimeoutError):
                await asyncio.sleep(10 * (tentativa + 1))       # erro técnico: tenta 3 vezes com espera crescente
        raise RuntimeError(f"'{acao}' falhou 3 vezes")

    # ------------------------------------------------------------------ capa e canal de passagem
    async def preparar(self):
        salvo = supa.config_get("capa_foto")
        if salvo:
            i, h, ref = salvo.split(":")
            self.capa = InputPhoto(id=int(i), access_hash=int(h), file_reference=bytes.fromhex(ref))
        else:
            await self.subir_capa()
        if cfg.MODO_VIDEO == "passagem":
            pid = supa.config_get("passagem_id")
            if not pid:
                raise Parar("Falta o canal de passagem (rode: python fase1/montar.py --passagem)")
            await self.cri.get_dialogs(limit=100)
            await self.lei.get_dialogs(limit=None)       # conhece todos os chats (fontes achadas pela busca global)
            self.passagem = int(pid)
            try:                                          # sobra de envio interrompido (reinício): limpa
                sobras = [m.id async for m in self.cri.iter_messages(PeerChannel(self.passagem), limit=50) if m.id != 1]
                if sobras:
                    await self.cri.delete_messages(PeerChannel(self.passagem), sobras)
            except Exception as x:
                supa.evento("aviso", f"passagem: não consegui limpar sobras ({type(x).__name__}: {x})")

    async def subir_capa(self):
        if not CAPA.exists():
            from PIL import Image
            Image.new("RGB", (1280, 720), (0, 0, 0)).save(CAPA, quality=90)
        up = await self.cri.upload_file(str(CAPA))
        m = await self.cri(UploadMediaRequest(peer=InputPeerSelf(), media=InputMediaUploadedPhoto(file=up)))
        assert isinstance(m, MessageMediaPhoto)
        p = m.photo
        self.capa = InputPhoto(id=p.id, access_hash=p.access_hash, file_reference=p.file_reference)
        supa.config_set("capa_foto", f"{p.id}:{p.access_hash}:{p.file_reference.hex()}")

    # ------------------------------------------------------------------ um anime
    async def publicar(self, item):
        tipo, tid = item["tmdb_tipo"], item["tmdb_id"]
        filtro = f"tmdb_tipo=eq.{tipo}&tmdb_id=eq.{tid}"
        d = L.detalhes(tipo, tid)
        eps = supa.select("episodio_plano", filtro)
        if not eps:
            raise RuntimeError("sem episódios no plano")
        trilhas = sorted({e["audio"] for e in eps})
        ordem = self.ordem_envio(eps)
        canal = (supa.select("canal", filtro) or [None])[0]
        ja_existia = bool(canal and canal.get("canal_id"))
        if ja_existia and canal.get("semanal") and canal.get("estado") == "completo":
            # anime em lançamento já publicado: dali pra frente quem cuida é o matt (regra dele) — não mexe mais
            self.criou_canal = False
            return canal, 0, canal.get("post_vitrine_id")
        self.criou_canal = not ja_existia
        if not ja_existia:
            canal = await self.criar_canal(d, trilhas, tipo, tid)
        ent = InputPeerChannel(int(canal["canal_id"]), int(canal["canal_hash"]))
        if d.get("lancando") and not canal.get("semanal"):
            await self.pasta_semanais(ent, canal)
        feitos = {(e["temporada"], e["audio"], e["episodio"]) for e in supa.select("envio", filtro)}
        audios_antes = {a for _, a, _ in feitos}
        chave_ref = f"refazer_audios_{tipo}_{tid}"
        antes_ref = supa.config_get(chave_ref)
        if antes_ref:                                   # canal refeito em ordem: compara com o áudio de antes
            audios_antes = set(antes_ref.split(","))
        nomes = {}
        mandou = 0
        conferir = []                                   # áudio deduzido "dublado" (nada escrito na fonte)
        for e in ordem:
            chave = (e["temporada"], e["audio"], e["episodio"])
            if chave in feitos:
                continue
            if not cfg.sou_ativo():
                raise Parar("outra instância do robô assumiu (atualização do Render)")
            if tipo == "tv" and e["temporada"] not in nomes:
                nomes[e["temporada"]] = L.nomes_episodios(tid, e["temporada"])
            leg = L.legenda_episodio(d, e["temporada"], e["episodio"], e["audio"],
                                     nomes.get(e["temporada"], {}).get(e["episodio"]))
            msg_id = await self.enviar_episodio(e, ent, leg)
            supa.upsert("envio", {"tmdb_tipo": tipo, "tmdb_id": tid, "temporada": e["temporada"], "audio": e["audio"],
                                  "episodio": e["episodio"], "canal_id": canal["canal_id"], "msg_destino": msg_id,
                                  "doc_id": e["doc_id"], "legenda": leg,
                                  "audio_conferir": bool(e.get("audio_conferir"))},
                        "tmdb_tipo,tmdb_id,temporada,audio,episodio")
            if e.get("audio_conferir"):
                conferir.append((e, msg_id))
            self.envios_seguidos += 1
            mandou += 1
            if self.envios_seguidos % 50 == 0:
                await asyncio.sleep(random.uniform(120, 300))      # pausa de 2–5 min a cada 50 envios (PDF)
        if not d.get("lancando") and self.concluido(d, tipo, eps):  # finalização só com o anime inteiro
            await self.mandar_final(ent, canal)
        if conferir:
            await self.avisar_conferir(canal, tipo, conferir)
        post_id = canal.get("post_vitrine_id")
        if ja_existia and ((audios_antes and audios_antes != set(trilhas)) or (tipo == "colecao" and mandou)):
            await self.atualizar_posts(d, trilhas, ent, canal)     # chegou dublado/legendado novo: corrige o 🎶
        if not post_id and cfg.CANAL_VITRINE_ID:
            post_id = await self.postar_vitrine(ent)
        supa.update("canal", filtro, {"estado": "completo", "post_vitrine_id": post_id, "atualizado_em": agora()})
        if antes_ref:
            supa.config_set(chave_ref, "")
        return canal, len(ordem), post_id

    @staticmethod
    def ordem_envio(eps):
        """Dublado e legendado completos → alternados por episódio, dublado primeiro; senão a trilha que houver."""
        por = {}
        for e in eps:
            por.setdefault((e["temporada"], e["episodio"]), {})[e["audio"]] = e
        saida = []
        for k in sorted(por):
            for audio in ("dublado", "legendado"):
                if audio in por[k]:
                    saida.append(por[k][audio])
        return saida

    async def criar_canal(self, d, trilhas, tipo, tid):
        titulo = L.nome_canal(d)
        r = await self.chamar("criar_canal", lambda: self.cri(CreateChannelRequest(title=titulo, about="", broadcast=True)))
        ch = r.chats[0]
        linha = {"tmdb_tipo": tipo, "tmdb_id": tid, "canal_id": ch.id, "canal_hash": ch.access_hash, "titulo": titulo,
                 "estado": "enviando", "atualizado_em": agora()}
        supa.upsert("canal", linha, "tmdb_tipo,tmdb_id")         # grava JÁ: reinício não cria canal repetido
        img = requests.get(d["imagem"], timeout=60).content if d.get("imagem") else None
        if img:
            try:
                up = await self.cri.upload_file(io.BytesIO(img), file_name="cinematt.jpg")
                await self.chamar("post", lambda: self.cri(EditPhotoRequest(channel=ch, photo=InputChatUploadedPhoto(up))))
            except Exception as e:
                supa.evento("aviso", f"foto do canal {titulo}: {e}")
        texto, ents = L.post_do_canal(d, L.audio_do_post(trilhas))
        if img:
            up2 = await self.cri.upload_file(io.BytesIO(img), file_name="post.jpg")
            await self.chamar("post", lambda: self.cri.send_file(ch, up2, caption=texto, formatting_entities=ents, silent=True))
        else:
            await self.chamar("post", lambda: self.cri.send_message(ch, texto, formatting_entities=ents, silent=True))
        return linha

    async def pegar_fonte(self, cli, e):
        """Mensagem de origem. Canal achado pela busca global e que a conta não segue: abre pelo @username
        (fonte = "busca: @canal | Nome")."""
        try:
            return await cli.get_messages(int(e["chat_id"]), ids=int(e["msg_id"]))
        except ValueError:
            m = re.search(r"@(\w{4,})", e.get("fonte") or "")
            if not m:
                raise
            return await cli.get_messages(await cli.get_entity(m.group(1)), ids=int(e["msg_id"]))

    async def enviar_episodio(self, e, ent, legenda):
        """Cópia sem autor + capa preta + legenda, num envio só. Confere o arquivo (doc_id) em cada etapa."""
        # já chegou e o registro se perdeu (reinício, ou o Telegram respondeu tarde e o envio foi repetido):
        # se a última mensagem do canal já é este arquivo, não manda de novo
        ultima = (await self.cri.get_messages(ent, limit=1) or [None])[0]
        if ultima and ultima.document and ultima.document.id == int(e["doc_id"]):
            return ultima.id
        if cfg.MODO_VIDEO == "passagem":
            fonte = await self.pegar_fonte(self.lei, e)
            if not fonte or not fonte.document or fonte.document.id != int(e["doc_id"]):
                raise RuntimeError(f"arquivo da fonte mudou ou sumiu (msg {e['msg_id']})")
            dd = fonte.document
            ida = await self.chamar("enviar", lambda: self.lei(SendMediaRequest(
                peer=PeerChannel(self.passagem), message="", silent=True,
                media=InputMediaDocument(id=InputDocument(dd.id, dd.access_hash, dd.file_reference)))))
            pid = next(u.message.id for u in ida.updates if getattr(u, "message", None) and hasattr(u.message, "id"))
            meio = await self.cri.get_messages(PeerChannel(self.passagem), ids=pid)
            if not meio or not meio.document or meio.document.id != int(e["doc_id"]):
                raise RuntimeError("o arquivo no canal de passagem não confere")
            doc = meio.document
        else:
            meio = None
            fonte = await self.pegar_fonte(self.cri, e)
            if not fonte or not fonte.document or fonte.document.id != int(e["doc_id"]):
                raise RuntimeError(f"arquivo da fonte mudou ou sumiu (msg {e['msg_id']})")
            doc = fonte.document

        tentou = []
        async def mandar():
            if tentou:                                           # nova tentativa: a anterior pode ter chegado
                ultima = (await self.cri.get_messages(ent, limit=1) or [None])[0]
                if ultima and ultima.document and ultima.document.id == doc.id:
                    return ultima
            tentou.append(1)
            return await self.cri(SendMediaRequest(peer=ent, message=legenda, silent=True, media=InputMediaDocument(
                id=InputDocument(doc.id, doc.access_hash, doc.file_reference), video_cover=self.capa)))
        try:
            r = await self.chamar("enviar", mandar)
        except errors.RPCError as x:
            # referência vencida: da capa (FILE_REFERENCE_COVER_EXPIRED — o Telethon não tem classe própria para
            # esse, vinha como BadRequestError e o título ia para "erro" depois de 3 tentativas, 15/12) ou do vídeo
            if "FILE_REFERENCE" not in str(x):
                raise
            await self.subir_capa()                               # capa nova, referência nova
            novo = await self.cri.get_messages(PeerChannel(self.passagem), ids=meio.id) if meio \
                else await self.pegar_fonte(self.cri, e)
            if novo and novo.document and novo.document.id == doc.id:
                doc = novo.document                               # vídeo com referência fresca também
            r = await self.chamar("enviar", mandar)
        msg = r if hasattr(r, "media") and not hasattr(r, "updates") else \
            next(u.message for u in r.updates if getattr(u, "message", None) and hasattr(u.message, "id"))
        if not msg.media or getattr(msg.media, "document", None) is None or msg.media.document.id != int(e["doc_id"]):
            raise RuntimeError("o episódio enviado não confere com o planejado")
        if meio:
            await self.cri.delete_messages(PeerChannel(self.passagem), [meio.id])
        return msg.id

    async def corrigir_legendas(self):
        """Episódio já enviado com o título de outro episódio (a fonte segue outra ordem): reescreve a legenda sem o título."""
        marcados = {x["tmdb_id"] for x in supa.select("anime", "tmdb_tipo=eq.tv&status=neq.OK", colunas="tmdb_id")}
        por, feitas = {}, 0                       # no máximo 40 por hora (uma edição a cada ~24 s): não segura a fila
        for e in supa.select("envio", "tmdb_tipo=eq.tv", colunas="tmdb_id,temporada,audio,episodio,msg_destino,legenda"):
            if e["tmdb_id"] in marcados and e.get("legenda") and e.get("msg_destino"):
                por.setdefault(e["tmdb_id"], []).append(e)
        for tid, envs in por.items():
            c = next(iter(supa.select("canal", f"tmdb_tipo=eq.tv&tmdb_id=eq.{tid}&canal_id=not.is.null")), None)
            if not c or c.get("dono", "desenhos") != "desenhos" or c.get("semanal"):
                continue
            fonte, temps, ent, n = L.modo_fonte(tid), L.sem_titulo(tid), None, 0
            for e in envs:
                cab, _, resto = e["legenda"].partition("\n")
                certo = f"T{e['temporada']} - Episódio {e['episodio']}"
                if not (fonte or e["temporada"] in temps) or not cab.startswith(certo + ":"):
                    continue
                if feitas >= 40:
                    break
                feitas += 1
                ent = ent or InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"]))
                nova = f"{certo}\n{resto}"
                try:
                    await self.chamar("post", lambda: self.cri.edit_message(ent, int(e["msg_destino"]), nova))
                except errors.MessageNotModifiedError:
                    pass
                supa.update("envio", f"tmdb_tipo=eq.tv&tmdb_id=eq.{tid}&temporada=eq.{e['temporada']}&audio=eq.{e['audio']}"
                                     f"&episodio=eq.{e['episodio']}", {"legenda": nova})
                n += 1
            if n:
                await self.aviso(f"✏️ {c.get('titulo')}: tirei o título de {n} episódio(s), porque a fonte usa outra ordem.")

    async def pasta_semanais(self, ent, canal):
        """Desenho em lançamento: só marca como semanal (dali pra frente quem cuida é o matt, igual aos animes)."""
        supa.update("canal", f"canal_id=eq.{ent.channel_id}", {"semanal": True})

    async def reconciliar(self):
        """Episódio enviado que saiu do plano (ex.: ficou depois de um buraco) é apagado do canal.
        Travas: só canal ainda da CINEMATT, título com plano lido, e nunca apaga tudo de um canal."""
        plano = {(e["tmdb_tipo"], e["tmdb_id"], e["temporada"], e["audio"], e["episodio"])
                 for e in supa.select("episodio_plano", colunas="tmdb_tipo,tmdb_id,temporada,audio,episodio")}
        if not plano:
            return
        titulos_plano = {k[:2] for k in plano}
        por_titulo = {}
        for e in supa.select("envio", colunas="tmdb_tipo,tmdb_id,temporada,audio,episodio,canal_id,msg_destino"):
            por_titulo.setdefault((e["tmdb_tipo"], e["tmdb_id"]), []).append(e)
        canais = {(c["tmdb_tipo"], c["tmdb_id"]): c for c in supa.select("canal", "canal_id=not.is.null")}
        for k, envs in por_titulo.items():
            c = canais.get(k)
            if k not in titulos_plano or not c or c.get("dono", "desenhos") != "desenhos":
                continue
            fora = [e for e in envs if (e["tmdb_tipo"], e["tmdb_id"], e["temporada"], e["audio"], e["episodio"]) not in plano]
            if not fora or len(fora) >= len(envs):
                continue
            ent = InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"]))
            ids = [int(e["msg_destino"]) for e in fora if e.get("msg_destino")]
            for i in range(0, len(ids), 100):
                await self.cri.delete_messages(ent, ids[i:i + 100])
            for e in fora:
                supa.delete("envio", f"tmdb_tipo=eq.{e['tmdb_tipo']}&tmdb_id=eq.{e['tmdb_id']}&temporada=eq.{e['temporada']}"
                                     f"&audio=eq.{e['audio']}&episodio=eq.{e['episodio']}")
            await self.aviso(f"🧹 {c.get('titulo')}: apaguei {len(ids)} episódio(s) que ficavam depois de um buraco "
                             f"(ou saíram do plano). Ficaram {len(envs) - len(fora)}.")
            antes = {e["audio"] for e in envs}
            depois = {e["audio"] for e in envs if e not in fora}
            if depois and depois != antes:                 # um áudio inteiro saiu: corrige a linha de áudio dos posts
                try:
                    await self.atualizar_posts(L.detalhes(k[0], k[1]), sorted(depois), ent, c)
                except Exception as x:
                    await self.aviso(f"⚠️ {c.get('titulo')}: não consegui corrigir o post ({type(x).__name__}: {x})")

    @staticmethod
    def pode_criar():
        """Limite de títulos novos por dia de Brasília (config limite_dia; um dia específico pode ter o seu:
        limite_dia_AAAA-MM-DD; 0 = sem limite). O que falta do dia é espalhado pelas horas que sobram."""
        from datetime import datetime, timezone, timedelta
        brt = timezone(timedelta(hours=-3))
        agora_ = datetime.now(brt)
        inicio = agora_.replace(hour=0, minute=0, second=0, microsecond=0)
        def limite_de(dia):
            try:
                return int(float(supa.config_get(f"limite_dia_{dia:%Y-%m-%d}") or supa.config_get("limite_dia") or 0))
            except ValueError:
                return 0

        def utc(t):
            return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        try:                                # mini acervo (matt): os primeiros N canais saem o mais rápido possível
            inicial = int(float(supa.config_get("acervo_inicial") or 0))
        except ValueError:
            inicial = 0
        if inicial and supa.contar("canal", "canal_id=not.is.null") < inicial:
            return True
        limite = limite_de(agora_)
        if limite <= 0:
            return True
        ontem = inicio - timedelta(days=1)
        if limite_de(ontem) > 0:          # o que não saiu ontem passa para hoje (matt, 12/12) — só um dia
            feitos_ontem = len(supa.select("canal", f"criado_em=gte.{utc(ontem)}&criado_em=lt.{utc(inicio)}",
                                           colunas="criado_em"))
            limite += max(0, limite_de(ontem) - feitos_ontem)
        hoje = supa.select("canal", "criado_em=gt." + utc(inicio), colunas="criado_em")
        if len(hoje) >= limite:
            return False
        # matt (15/12): começar à meia-noite faz o dia acabar cedo demais. Canal novo só a partir das 8h
        # (config hora_inicio), a não ser que não caiba tudo até a meia-noite (~1 por hora): aí começa mais cedo.
        try:
            h_ini = int(float(supa.config_get("hora_inicio") or 8))
        except ValueError:
            h_ini = 8
        h_ini = max(0, min(23, h_ini, 24 - (limite - len(hoje))))
        if agora_.hour < h_ini:
            return False
        if hoje:
            ultimo = max(datetime.fromisoformat(r["criado_em"]) for r in hoje)
            sobra = (inicio + timedelta(days=1) - agora_).total_seconds()
            if (agora_ - ultimo).total_seconds() < 0.9 * sobra / (limite - len(hoje) + 1):
                return False
        return True

    async def refazer(self, pedido):
        """Canal já publicado que ganhou episódios no meio (temporada/áudio que faltava): apaga os episódios e a
        mensagem final e volta o título para a fila, para ir tudo de novo EM ORDEM. Canal, link e posts ficam.
        Só a pedido (config refazer_pedido = "tv:31910,tv:65930"; ok do matt em 12/12)."""
        for item in [x for x in str(pedido).split(",") if ":" in x]:
            tipo, tid = item.split(":")[0].strip(), int(item.split(":")[1])
            filtro = f"tmdb_tipo=eq.{tipo}&tmdb_id=eq.{tid}"
            c = (supa.select("canal", filtro) or [None])[0]
            if not c or not c.get("canal_id") or c.get("dono", "desenhos") != "desenhos" or c.get("semanal"):
                await self.aviso(f"⚠️ refazer {item}: pulei (sem canal, não é mais da CINEMATT ou é semanal)")
                continue
            if not supa.select("episodio_plano", filtro, limite=1):
                await self.aviso(f"⚠️ refazer {c.get('titulo')}: pulei (sem plano)")
                continue
            envs = supa.select("envio", filtro)
            ent = InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"]))
            ids = [int(e["msg_destino"]) for e in envs if e.get("msg_destino")]
            final = supa.config_get(f"final_{c['canal_id']}")
            if final:
                ids.append(int(final))
            for i in range(0, len(ids), 100):
                await self.chamar("post", lambda lote=ids[i:i + 100]: self.cri.delete_messages(ent, lote))
            supa.config_set(f"refazer_audios_{tipo}_{tid}", ",".join(sorted({e["audio"] for e in envs})))
            supa.config_set(f"final_{c['canal_id']}", "")
            supa.delete("envio", filtro)
            supa.update("canal", filtro, {"estado": "refazendo", "atualizado_em": agora()})
            supa.update("fila", filtro, {"estado": "esperando", "prioridade": 10 ** 9, "tentativas": 0, "erro": None,
                                         "atualizado_em": agora()})
            await self.aviso(f"🔁 {c.get('titulo')}: apaguei {len(ids)} mensagem(ns) para reenviar tudo em ordem.")

    async def substituir(self, pedido):
        """Troca o VÍDEO de uma mensagem já publicada pelo arquivo que está no plano, sem apagar nem reenviar (mesma
        mensagem, legenda e capa). Só a pedido (config substituir_pedido = "tv:604:3:dublado:13"; ok do matt em 23/12)."""
        for item in [x.strip() for x in str(pedido).split(",") if x.strip()]:
            try:
                tipo, tid, temp, audio, ep = item.split(":")
                filtro = f"tmdb_tipo=eq.{tipo}&tmdb_id=eq.{int(tid)}"
                chave = f"{filtro}&temporada=eq.{int(temp)}&audio=eq.{audio}&episodio=eq.{int(ep)}"
                c, env, e = (supa.select(t, f)[0] for t, f in (("canal", filtro), ("envio", chave), ("episodio_plano", chave)))
                if c.get("dono", "desenhos") != "desenhos" or c.get("semanal"):
                    raise RuntimeError("canal não é mais da CINEMATT ou é semanal")
                ent = InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"]))
                m = await self.cri.get_messages(ent, ids=int(env["msg_destino"]))
                novo = int(e["doc_id"])
                if not m or not m.document or m.document.id not in (int(env["doc_id"]), novo):
                    raise RuntimeError("a mensagem do canal não confere com o registro")
                if m.document.id != novo:
                    fonte = await self.pegar_fonte(self.lei, e)
                    if not fonte or not fonte.document or fonte.document.id != novo:
                        raise RuntimeError("arquivo da fonte mudou ou sumiu")
                    ida = await self.chamar("enviar", lambda: self.lei(SendMediaRequest(
                        peer=PeerChannel(self.passagem), message="", silent=True,
                        media=InputMediaDocument(id=utils.get_input_document(fonte.document)))))
                    pid = next(u.message.id for u in ida.updates if getattr(u, "message", None) and hasattr(u.message, "id"))
                    try:
                        meio = await self.cri.get_messages(PeerChannel(self.passagem), ids=pid)
                        if not meio or not meio.document or meio.document.id != novo:
                            raise RuntimeError("o arquivo no canal de passagem não confere")
                        capa = getattr(m.media, "video_cover", None)
                        await self.chamar("post", lambda: self.cri(EditMessageRequest(
                            peer=ent, id=m.id, message=m.message, entities=m.entities,
                            media=InputMediaDocument(id=utils.get_input_document(meio.document),
                                                     video_cover=utils.get_input_photo(capa) if capa else None))))
                    finally:
                        await self.cri.delete_messages(PeerChannel(self.passagem), [pid])
                    n = await self.cri.get_messages(ent, ids=m.id)
                    if not n or not n.document or n.document.id != novo or n.message != m.message:
                        raise RuntimeError("a mensagem não ficou como devia")
                supa.update("envio", chave, {"doc_id": novo})
                supa.evento("aviso", f"vídeo trocado: {item}")
                await self.aviso(f"🔄 {c.get('titulo')}: troquei o vídeo de {item} (https://t.me/c/{c['canal_id']}/{m.id})")
            except Exception as x:
                await self.aviso(f"⚠️ substituir {item}: não troquei ({type(x).__name__}: {x})")

    async def mudar_audio_legenda(self, pedido):
        """Só o texto "Dublado"/"Legendado" de uma mensagem já publicada (o vídeo e o registro do áudio não mudam, para o
        robô não achar que falta episódio). Config legenda_pedido = "tv:74204:7:dublado:6=legendado" (ok do matt em 23/12)."""
        for item in [x.strip() for x in str(pedido).split(",") if x.strip()]:
            try:
                qual, certo = item.split("=")
                tipo, tid, temp, audio, ep = qual.split(":")
                filtro = f"tmdb_tipo=eq.{tipo}&tmdb_id=eq.{int(tid)}"
                chave = f"{filtro}&temporada=eq.{int(temp)}&audio=eq.{audio}&episodio=eq.{int(ep)}"
                c, env = supa.select("canal", filtro)[0], supa.select("envio", chave)[0]
                if c.get("dono", "desenhos") != "desenhos" or c.get("semanal"):
                    raise RuntimeError("canal não é mais da CINEMATT ou é semanal")
                ent = InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"]))
                m = await self.cri.get_messages(ent, ids=int(env["msg_destino"]))
                if not m or not m.document or m.document.id != int(env["doc_id"]) or m.message != env["legenda"]:
                    raise RuntimeError("a mensagem do canal não confere com o registro")
                linha = {"dublado": "🇧🇷 Dublado", "legendado": f"{L.bandeira(L.detalhes(tipo, int(tid)))} Legendado"}[certo]
                nova = re.sub(r"\S+ (?:Dublado|Legendado)$", linha, m.message)
                if nova != m.message:
                    await self.chamar("post", lambda: self.cri.edit_message(ent, m.id, nova))
                    n = await self.cri.get_messages(ent, ids=m.id)
                    if n.message != nova or n.document.id != m.document.id:
                        raise RuntimeError("a mensagem não ficou como devia")
                    supa.update("envio", chave, {"legenda": nova})
                await self.aviso(f"✏️ {c.get('titulo')}: legenda de {qual} agora é {certo} (https://t.me/c/{c['canal_id']}/{m.id})")
            except Exception as x:
                await self.aviso(f"⚠️ legenda {item}: não mudei ({type(x).__name__}: {x})")

    async def apagar_canal(self, pedido):
        """Apaga de vez o canal de um título que não devia ter sido feito (ex.: anime na linha dos desenhos) e tira
        o título da fila. Só a pedido (config apagar_canal = "tv:105248"; ok do matt em 15/12 para o Cyberpunk).
        Travas: só canal da CINEMATT desenhos, que não é semanal e que não tem post na vitrine."""
        for item in [x for x in str(pedido).split(",") if ":" in x]:
            tipo, tid = item.split(":")[0].strip(), int(item.split(":")[1])
            filtro = f"tmdb_tipo=eq.{tipo}&tmdb_id=eq.{tid}"
            c = (supa.select("canal", filtro) or [None])[0]
            if not c or not c.get("canal_id") or c.get("dono", "desenhos") != "desenhos" or c.get("semanal") \
                    or c.get("post_vitrine_id"):
                await self.aviso(f"⚠️ apagar {item}: pulei (sem canal, não é da CINEMATT, semanal ou já tem post na vitrine)")
                continue
            ent = InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"]))
            await self.chamar("post", lambda: self.cri(DeleteChannelRequest(ent)))
            supa.config_set(f"final_{c['canal_id']}", "")
            supa.delete("envio", filtro)
            supa.delete("canal", filtro)
            supa.update("fila", filtro, {"estado": "pular", "erro": "canal apagado a pedido do matt",
                                         "atualizado_em": agora()})
            await self.aviso(f"🗑️ {c.get('titulo')}: canal apagado e título fora da fila.")

    @staticmethod
    def concluido(d, tipo, eps):
        """Filme e coleção: sempre. Série: algum áudio tem TODAS as temporadas do TMDB completas (sem buraco)."""
        if tipo != "tv":
            return True
        tem = {(e["temporada"], e["audio"], e["episodio"]) for e in eps}
        temps = d.get("eps_por_temp") or {}
        if L.modo_fonte(d["id"]):                    # numeração da fonte: o carregar já conferiu que está inteira
            return bool(eps)
        return bool(temps) and any(all((t, a, n) in tem for t, total in temps.items() for n in range(1, total + 1))
                                   for a in ("dublado", "legendado"))

    async def mandar_final(self, ent, canal):
        """Mensagem de finalização (do /mensagemfinal), separada, depois do último episódio. Se chegar episódio novo
        depois (ex.: dublado achado pela busca), a antiga é apagada e uma nova vai para o fim."""
        from painel import mensagem_final
        m = mensagem_final()
        if not m:
            return
        chave = f"final_{canal['canal_id']}"
        antiga = supa.config_get(chave)
        ultimo = (await self.cri.get_messages(ent, limit=1))[0].id
        if antiga and int(antiga) == ultimo:
            return                                              # já é a última mensagem do canal
        if antiga:
            try:
                await self.cri.delete_messages(ent, [int(antiga)])
            except Exception:
                pass
        r = await self.chamar("post", lambda: self.cri.send_message(ent, m[0], formatting_entities=m[1], link_preview=False, silent=True))
        supa.config_set(chave, r.id)

    async def avisar_conferir(self, canal, tipo, lista):
        """matt (13/12): 'pode usar dublado e o bot manda uma mensagem pra eu verificar; se for legendado eu edito'."""
        cid = str(canal["canal_id"])
        links = []
        for e, msg_id in lista[:15]:
            rot = (f"T{e['temporada']}E{e['episodio']}" if tipo == "tv" else "filme")
            links.append(f"• {rot}: https://t.me/c/{cid}/{msg_id}")
        mais = f"\n… e mais {len(lista) - 15}" if len(lista) > 15 else ""
        await self.aviso(f"🔎 {canal['titulo']}: {len(lista)} vídeo(s) foram como DUBLADO sem a fonte dizer o áudio "
                         f"(sem legenda na imagem). Confira; se algum for legendado, é só editar a legenda.\n"
                         + "\n".join(links) + mais)

    async def limpar_duplicados(self):
        """Posts repetidos (dois robôs ao mesmo tempo numa atualização): no canal, apaga cópias do 1º post antes do
        1º vídeo; no CINEMATT Desenhos, apaga cópias com o MESMO texto do post registrado (post_vitrine_id fica)."""
        apagados = 0
        canais = [c for c in supa.select("canal", "canal_id=not.is.null") if c.get("dono", "desenhos") == "desenhos"]
        for c in canais:
            ent = InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"]))
            vistos, rep = set(), []
            async for m in self.cri.iter_messages(ent, reverse=True, limit=12):
                if getattr(m, "action", None):
                    continue
                if m.media and getattr(m, "video", None):
                    break                                       # chegou no 1º vídeo
                k = (m.message or "").strip()
                if k in vistos:
                    rep.append(m.id)
                vistos.add(k)
            if rep:
                await self.chamar("post", lambda r=rep: self.cri.delete_messages(ent, r))
                apagados += len(rep)
                supa.evento("ok", f"🧹 {c['titulo']}: apaguei {len(rep)} post(s) repetido(s) no canal")
        if cfg.CANAL_VITRINE_ID:
            destino = await self.cri.get_entity(PeerChannel(cfg.CANAL_VITRINE_ID))
            certos = {int(c["post_vitrine_id"]) for c in canais if c.get("post_vitrine_id")}
            textos = {}
            async for m in self.cri.iter_messages(destino, limit=300):
                if m.id in certos:
                    textos[(m.message or "").strip()] = m.id
            rep = []
            async for m in self.cri.iter_messages(destino, limit=300):
                k = (m.message or "").strip()
                if k and m.id not in certos and k in textos:
                    rep.append(m.id)
            if rep:
                await self.chamar("post", lambda: self.cri.delete_messages(destino, rep))
                apagados += len(rep)
                supa.evento("ok", f"🧹 CINEMATT Desenhos: apaguei {len(rep)} post(s) repetido(s)")
        await self.aviso(f"🧹 Limpeza de posts repetidos: {apagados} apagado(s).")

    async def reeditar_posts(self):
        """Pedido do matt (13/12, conta virou Premium): reescreve o 1º post de cada canal e o post no CINEMATT
        Desenhos para os emojis Premium aparecerem. Dispara com config reeditar_posts = "sim"."""
        n = 0
        for c in supa.select("canal", "canal_id=not.is.null"):
            if c.get("dono", "desenhos") != "desenhos":
                continue
            filtro = f"tmdb_tipo=eq.{c['tmdb_tipo']}&tmdb_id=eq.{c['tmdb_id']}"
            trilhas = sorted({e["audio"] for e in supa.select("envio", filtro, colunas="audio")})
            if not trilhas:
                continue
            try:
                d = L.detalhes(c["tmdb_tipo"], c["tmdb_id"])
                await self.atualizar_posts(d, trilhas, InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"])), c)
                n += 1
            except Exception as e:
                if "not modified" not in str(e).lower():
                    await self.aviso(f"⚠️ reeditar {c.get('titulo')}: {type(e).__name__}: {e}")
        await self.aviso(f"✏️ Reeditei os posts de {n} canal(is) (emojis Premium).")

    async def finais_pendentes(self):
        """Mensagem final cadastrada depois: manda nos canais já concluídos que ainda não têm (pedido do matt)."""
        from painel import mensagem_final
        if not mensagem_final():
            return
        for c in supa.select("canal", "canal_id=not.is.null&estado=eq.completo"):
            if c.get("dono", "desenhos") != "desenhos" or c.get("semanal") or supa.config_get(f"final_{c['canal_id']}"):
                continue
            filtro = f"tmdb_tipo=eq.{c['tmdb_tipo']}&tmdb_id=eq.{c['tmdb_id']}"
            try:
                d = L.detalhes(c["tmdb_tipo"], c["tmdb_id"])
                eps = supa.select("envio", filtro)
                if eps and not d.get("lancando") and self.concluido(d, c["tmdb_tipo"], eps):
                    await self.mandar_final(InputPeerChannel(int(c["canal_id"]), int(c["canal_hash"])), c)
                    supa.evento("ok", f"🏁 {c['titulo']}: mensagem final enviada")
            except Exception as e:
                await self.aviso(f"⚠️ mensagem final em {c.get('titulo')}: {type(e).__name__}: {e}")

    async def primeiro_post(self, ent):
        async for m in self.cri.iter_messages(ent, reverse=True, limit=5):
            if not getattr(m, "action", None) and (m.message or m.media):
                return m
        return None

    async def atualizar_posts(self, d, trilhas, ent, canal):
        """Reescreve a linha de áudio do 1º post do canal (e do post no CINEMATT Desenhos, se já houver)."""
        texto, ents = L.post_do_canal(d, L.audio_do_post(trilhas))
        m = await self.primeiro_post(ent)
        if m:
            try:
                await self.chamar("post", lambda: self.cri.edit_message(ent, m.id, texto, formatting_entities=ents))
            except errors.MessageNotModifiedError:
                pass                                            # já estava certo
        if canal.get("post_vitrine_id") and canal.get("convite") and cfg.CANAL_VITRINE_ID:
            t2, e2 = L.com_assistir(texto, ents, canal["convite"])
            destino = await self.cri.get_entity(PeerChannel(cfg.CANAL_VITRINE_ID))
            try:
                await self.chamar("post", lambda: self.cri.edit_message(destino, int(canal["post_vitrine_id"]), t2,
                                                                          formatting_entities=e2))
            except errors.MessageNotModifiedError:
                pass
        supa.evento("ok", f"✏️ {canal['titulo']}: post atualizado para {L.audio_do_post(trilhas)}")

    async def postar_vitrine(self, ent):
        """Post no 🌈 CINEMATT Desenhos: o 1º post do canal + '▶️ ASSISTIR' com o convite privado. COM notificação (os
        membros devem receber); todo o resto do organizador é silencioso."""
        full = await self.cri(GetFullChannelRequest(ent))
        link = getattr(getattr(full.full_chat, "exported_invite", None), "link", None)
        if not link:
            inv = await self.chamar("post", lambda: self.cri(ExportChatInviteRequest(peer=ent, title="CINEMATT")))
            link = inv.link
        supa.update("canal", f"canal_id=eq.{ent.channel_id}", {"convite": link})
        primeiro = await self.primeiro_post(ent)
        if not primeiro:
            raise RuntimeError("não achei o 1º post do canal")
        texto, ents = L.com_assistir(primeiro.message or "", primeiro.entities, link)
        destino = await self.cri.get_entity(PeerChannel(cfg.CANAL_VITRINE_ID))
        if primeiro.media:
            m = await self.chamar("post", lambda: self.cri.send_file(destino, primeiro.media, caption=texto, formatting_entities=ents))
        else:
            m = await self.chamar("post", lambda: self.cri.send_message(destino, texto, formatting_entities=ents))
        return m.id

    # ------------------------------------------------------------------ laço principal
    async def contar_canais(self):
        n = 0
        async for dlg in self.cri.iter_dialogs():
            if dlg.is_channel:
                n += 1
        return n

    async def rodar(self):
        await self.preparar()
        canais = await self.contar_canais()
        supa.config_set("canais_conta", canais)
        ultima_contagem, avisou_cheio = time.time(), False
        ultima_reconc = ultima_final = 0
        while True:
            if not cfg.sou_ativo():
                print("[robô] outra instância assumiu: parando esta", flush=True)
                for cli in (self.cri, self.lei):
                    if cli:
                        await cli.disconnect()                   # solta a sessão para a nova usar sozinha
                await asyncio.sleep(10 ** 6)                     # fica parada até o Render desligar
                continue
            if time.time() - ultima_reconc > 3600:
                ultima_reconc = time.time()
                try:
                    await self.reconciliar()
                    await self.corrigir_legendas()
                except Exception as e:
                    await self.aviso(f"⚠️ reconciliar falhou: {type(e).__name__}: {e}")
            if supa.config_get("limpar_duplicados") == "sim":
                supa.config_set("limpar_duplicados", "")
                try:
                    await self.limpar_duplicados()
                except Exception as e:
                    await self.aviso(f"⚠️ limpeza de repetidos falhou: {type(e).__name__}: {e}")
            if supa.config_get("reeditar_posts") == "sim":
                supa.config_set("reeditar_posts", "")
                try:
                    await self.reeditar_posts()
                except Exception as e:
                    await self.aviso(f"⚠️ reeditar posts falhou: {type(e).__name__}: {e}")
            if time.time() - ultima_final > 300:
                ultima_final = time.time()
                try:
                    await self.finais_pendentes()
                except Exception as e:
                    await self.aviso(f"⚠️ mensagens finais falharam: {type(e).__name__}: {e}")
            apg = supa.config_get("apagar_canal")
            if apg:
                supa.config_set("apagar_canal", "")
                try:
                    await self.apagar_canal(apg)
                except Exception as e:
                    await self.aviso(f"⚠️ apagar canal falhou: {type(e).__name__}: {e}")
            sub = supa.config_get("substituir_pedido")
            if sub:
                supa.config_set("substituir_pedido", "")
                await self.substituir(sub)
            leg = supa.config_get("legenda_pedido")
            if leg:
                supa.config_set("legenda_pedido", "")
                await self.mudar_audio_legenda(leg)
            if supa.config_get("pausado", "sim") == "sim":
                await asyncio.sleep(30)
                continue
            ref = supa.config_get("refazer_pedido")
            if ref:
                supa.config_set("refazer_pedido", "")
                try:
                    await self.refazer(ref)
                except Exception as e:
                    await self.aviso(f"⚠️ refazer falhou: {type(e).__name__}: {e}")
                continue
            prox = supa.select("fila", "estado=in.(esperando,fazendo)", ordem="estado.desc,prioridade.desc", limite=1)
            if canais >= cfg.LIMITE_CANAIS * cfg.LIMITE_PCT:
                # Conta quase cheia: para só a CRIAÇÃO. Envio em canal que já existe continua (PDF).
                if time.time() - ultima_contagem > 600:              # recontagem: pode ter liberado canais
                    canais = await self.contar_canais()
                    supa.config_set("canais_conta", canais)
                    ultima_contagem = time.time()
                if canais >= cfg.LIMITE_CANAIS * cfg.LIMITE_PCT:
                    com_canal = {(c["tmdb_tipo"], c["tmdb_id"]) for c in supa.select("canal", "canal_id=not.is.null",
                                                                                  colunas="tmdb_tipo,tmdb_id")}
                    prox = [f for f in supa.select("fila", "estado=in.(esperando,fazendo)", ordem="estado.desc,prioridade.desc",
                                                   limite=2000) if (f["tmdb_tipo"], f["tmdb_id"]) in com_canal][:1]
                    if not prox:
                        if not avisou_cheio:
                            await self.aviso(f"⚠️ Conta dos desenhos com {canais}/{cfg.LIMITE_CANAIS} canais. Parei de CRIAR "
                                             "canais; envios em canais já criados continuam (confiro a cada 10 min).")
                            avisou_cheio = True
                        await asyncio.sleep(600)
                        continue
                else:
                    avisou_cheio = False
                    await self.aviso(f"✅ Conta com {canais}/{cfg.LIMITE_CANAIS} canais. Voltei a criar canais.")
                    prox = supa.select("fila", "estado=in.(esperando,fazendo)", ordem="estado.desc,prioridade.desc", limite=1)
            if prox and not self.pode_criar():
                # limite por dia (matt, 12/12): canal NOVO só a cada 24h/limite; canal que já existe segue normal
                com_canal = {(c["tmdb_tipo"], c["tmdb_id"]) for c in supa.select("canal", "canal_id=not.is.null",
                                                                              colunas="tmdb_tipo,tmdb_id")}
                if (prox[0]["tmdb_tipo"], prox[0]["tmdb_id"]) not in com_canal:
                    prox = [f for f in supa.select("fila", "estado=in.(esperando,fazendo)", ordem="estado.desc,prioridade.desc",
                                                   limite=2000) if (f["tmdb_tipo"], f["tmdb_id"]) in com_canal][:1]
                    if not prox:
                        await asyncio.sleep(120)
                        continue
            if not prox:
                await asyncio.sleep(300)
                continue
            item = prox[0]
            supa.update("fila", f"id=eq.{item['id']}", {"estado": "fazendo", "atualizado_em": agora()})
            try:
                canal, n, post = await self.publicar(item)
                supa.update("fila", f"id=eq.{item['id']}", {"estado": "feito", "erro": None, "atualizado_em": agora()})
                if self.criou_canal:
                    canais += 1
                    supa.config_set("canais_conta", canais)
                supa.evento("ok", f"✅ {canal['titulo']} — {n} vídeo(s)" + (" · post no CINEMATT Desenhos" if post else ""))
            except Parar as e:
                supa.config_set("pausado", "sim")
                supa.update("fila", f"id=eq.{item['id']}", {"estado": "esperando", "erro": str(e), "atualizado_em": agora()})
                await self.aviso(f"🛑 Parei tudo: {e}. Volto só com /retomar.")
            except Exception as e:
                t = (item.get("tentativas") or 0) + 1
                supa.update("fila", f"id=eq.{item['id']}", {"estado": "erro" if t >= 3 else "esperando",
                                                           "erro": f"{e.__class__.__name__}: {e}"[:500], "tentativas": t,
                                                           "atualizado_em": agora()})
                await self.aviso(f"⚠️ Erro em {item['tmdb_tipo']} {item['tmdb_id']} (tentativa {t}/3): {e}")
                await asyncio.sleep(60)


async def montar_passagem(criadora, leitura):
    """Cria o canal privado de passagem (dono: criadora) e põe a conta de leitura como admin que pode postar."""
    r = await criadora(CreateChannelRequest(title="CINEMATT Desenhos passagem (não apagar)",
                                            about="Uso interno do organizador. Não apagar.", broadcast=True))
    ch = r.chats[0]
    eu = await leitura.get_me()
    alvo = await criadora.get_input_entity(eu.username) if eu.username else None
    if alvo is None:
        raise SystemExit("A conta de leitura precisa ter @username para virar admin do canal de passagem")
    await criadora(EditAdminRequest(channel=ch, user_id=alvo, rank="organizador", admin_rights=ChatAdminRights(
        post_messages=True, edit_messages=True, delete_messages=True)))
    supa.config_set("passagem_id", ch.id)
    return ch.id
