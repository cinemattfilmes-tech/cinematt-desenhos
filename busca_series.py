"""Roda no PC (só LÊ o Telegram, sessão TG_SESSION_LEITURA_DESENHOS_PC): procura no Telegram inteiro as temporadas
que faltam nas séries de desenho (lista de robo/faltas.py → desenhos/faltas.json).

1. busca global pelo nome da série (vídeos) → canais que têm a série;
2. dentro dos canais com mais acertos, busca de novo só naquele canal (pega a temporada inteira);
3. cada vídeo precisa ter: nome da série no texto, temporada e episódio legíveis, áudio escrito (no texto ou no
   nome do canal; "dual" fica fora), .mp4 e duração parecida com a do episódio no TMDB.
Só grava em desenhos/busca_series.json (nada no Supabase): a conferência e a gravação são outro passo.

  python robo/busca_series.py                 todas (por votos)
  python robo/busca_series.py 246 40075       só esses tmdb_id
"""
import asyncio
import json
import re
import sys
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(AQUI))

from telethon.errors import FloodWaitError  # noqa: E402
from telethon.tl.functions.messages import SearchGlobalRequest  # noqa: E402
from telethon.tl.types import InputMessagesFilterVideo, InputPeerEmpty  # noqa: E402

import config  # noqa: E402
import identificar  # noqa: E402
import segmentar  # noqa: E402
import tmdb_util  # noqa: E402

SAIDA = RAIZ / "busca_series.json"
LOG = RAIZ / "busca_series_log.txt"
PARADAS = {"the", "and", "uma", "dos", "das", "com", "de", "da", "do", "o", "a", "os", "as", "e", "um", "of"}
RE_SXE = re.compile(r"S(\d{1,2})\s*[._ -]?\s*E[Pp]?(\d{1,4})|\b(\d{1,2})x(\d{2,3})\b", re.I)
RE_TEMP = re.compile(r"(\d{1,2})\s*[ªaº°]?\s*temporada|temporada\s*(\d{1,2})|season\s*(\d{1,2})|\bT(\d{1,2})\b", re.I)
RE_EPN = re.compile(r"(?:ep(?:is[oó]dio)?|episode|cap[ií]tulo)\.?\s*[:\-]?\s*(\d{1,4})\b|^\s*(\d{1,3})\s*[-–.]\s", re.I)


def log(t):
    print(t, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(t + "\n")


def palavras(t):
    return [w for w in tmdb_util.norm((t or "").replace("_", " ").replace(".", " ")).split() if w not in PARADAS]


def nomes_da_serie(d):
    nomes = {d.get("name"), d.get("original_name")}
    en = tmdb_util.tmdb(f"/tv/{d['id']}", language="en-US") or {}
    nomes.add(en.get("name"))
    for x in (tmdb_util.tmdb(f"/tv/{d['id']}/alternative_titles") or {}).get("results", []):
        if x.get("iso_3166_1") in ("BR", "PT", "US", "GB"):
            nomes.add(x.get("title"))
    return [n for n in nomes if n and len(palavras(n)) >= 1]


def tem_nome(texto, nomes):
    ts = set(palavras(texto))
    for n in nomes:
        p = palavras(n)
        if p and all(w in ts for w in p):
            return True
    return False


def temp_ep(texto):
    m = RE_SXE.search(texto)
    if m:
        g = [x for x in m.groups() if x]
        return int(g[0]), int(g[1])
    mt, me = RE_TEMP.search(texto), RE_EPN.search(texto)
    if mt and me:
        return int(next(x for x in mt.groups() if x)), int(next(x for x in me.groups() if x))
    if me:
        return None, int(next(x for x in me.groups() if x))      # numeração corrida (convertida depois)
    return None, None


def absoluto_para_temp(n, contagem):
    """Episódio 61 corrido -> (temporada, episódio) pela contagem do TMDB (sem temporadas extras)."""
    for t in sorted(contagem):
        if n <= contagem[t]:
            return t, n
        n -= contagem[t]
    return None, None


def nome_arquivo(m):
    return next((a.file_name for a in m.document.attributes if getattr(a, "file_name", None)), "") or ""


def duracao_ok(m, minutos):
    dur = getattr(m.file, "duration", 0) or 0
    if not minutos:
        return dur >= 5 * 60
    return 0.6 * minutos * 60 <= dur <= 1.5 * minutos * 60


async def chamar(coro_fn):
    while True:
        try:
            return await coro_fn()
        except FloodWaitError as e:
            log(f"   (Telegram pediu pausa de {e.seconds}s)")
            await asyncio.sleep(e.seconds + 5)


async def busca_global(cli, q, paginas=4):
    msgs, chats = [], {}
    rate, peer, oid = 0, InputPeerEmpty(), 0
    for _ in range(paginas):
        r = await chamar(lambda: cli(SearchGlobalRequest(q=q, filter=InputMessagesFilterVideo(), min_date=None,
                                                         max_date=None, offset_rate=rate, offset_peer=peer,
                                                         offset_id=oid, limit=100)))
        for c in r.chats:
            chats[c.id] = c
        if not r.messages:
            break
        msgs += r.messages
        last = r.messages[-1]
        rate = getattr(r, "next_rate", None) or 0
        if not rate:
            break
        oid = last.id
        peer = await cli.get_input_entity(last.peer_id)
        await asyncio.sleep(6)
    return msgs, chats


async def uma_serie(cli, s):
    d = identificar.detalhes("tv", s["tid"])
    nomes = nomes_da_serie(d)
    minutos = (d.get("episode_run_time") or [0])[0] or ((d.get("last_episode_to_air") or {}).get("runtime") or 0)
    achados = {}          # "audio|t|ep" -> lista de candidatos ("?" = áudio não escrito: vai para a detecção)
    contagem = {int(t): v["eps"] for t, v in s["temporadas"].items() if not v["extra"] and v["eps"]}
    por_canal = {}
    consultas = sorted({n for n in nomes if n}, key=len)[:3]
    for q in consultas:
        msgs, chats = await busca_global(cli, q)
        for m in msgs:
            if not m.document or not tem_nome(f"{m.message or ''} {nome_arquivo(m)}", nomes):
                continue
            cid = getattr(m.peer_id, "channel_id", None) or getattr(m.peer_id, "chat_id", None)
            if cid:
                por_canal.setdefault(cid, [0, chats.get(cid)])[0] += 1
        await asyncio.sleep(6)
    top = sorted(por_canal.items(), key=lambda x: -x[1][0])[:8]
    for cid, (n, ch) in top:
        if ch is None:
            continue
        titulo_canal = getattr(ch, "title", "") or ""
        vistos, do_canal = set(), []
        for q in consultas:
            try:
                ms = await chamar(lambda: cli.get_messages(ch, search=q, filter=InputMessagesFilterVideo(), limit=1500))
            except Exception as e:  # noqa: BLE001
                log(f"   canal '{titulo_canal}' não abriu: {type(e).__name__}")
                break
            for m in ms:
                if m.id in vistos or not m.document:
                    continue
                vistos.add(m.id)
                arq = nome_arquivo(m)
                texto = f"{m.message or ''}\n{arq}"
                if m.document.mime_type != "video/mp4" or not tem_nome(texto, nomes) or not duracao_ok(m, minutos):
                    continue
                t, ep = temp_ep(m.message or "")          # o que está escrito no Telegram vem primeiro (matt)
                if not ep:
                    t, ep = temp_ep(arq)
                if not ep:
                    continue
                audio = (segmentar.audio_de(m.message or "") or segmentar.audio_de(arq)
                         or segmentar.audio_de(titulo_canal) or "?")
                if audio == "dual":
                    continue
                do_canal.append((m, t, ep, audio, arq))
            await asyncio.sleep(2)
        # numeração corrida: só quando o canal passa do total da T1 (senão pode ser a T2 numerada desde o 1)
        sem_t = [x for x in do_canal if x[1] is None]
        corrida = bool(sem_t) and max(x[2] for x in sem_t) > contagem.get(1, 10 ** 6)
        for m, t, ep, audio, arq in do_canal:
            if t is None:
                if not corrida:
                    continue
                t, ep = absoluto_para_temp(ep, contagem)
                if t is None:
                    continue
            if True:
                h = max((getattr(a, "h", 0) or 0) for a in m.document.attributes)
                achados.setdefault(f"{audio}|{t}|{ep}", []).append({
                    "chat_id": int(f"-100{ch.id}"), "username": getattr(ch, "username", None), "canal": titulo_canal,
                    "msg_id": m.id, "doc_id": m.document.id, "dur": getattr(m.file, "duration", 0), "h": h,
                    "texto": (m.message or "")[:300], "arquivo": arq})
    # quais temporadas que faltavam ficaram completas
    completou = {}
    for audio, faltas in s["faltam"].items():
        for t, eps in faltas.items():
            if all(f"{audio}|{t}|{n}" in achados for n in eps):
                completou.setdefault(audio, []).append(int(t))
            elif all(f"{audio}|{t}|{n}" in achados or f"?|{t}|{n}" in achados for n in eps):
                completou.setdefault(f"{audio}?", []).append(int(t))
    return {"tid": s["tid"], "nome": s["nome"], "nomes": nomes, "minutos": minutos,
            "canais": [(getattr(ch, "title", "?"), n) for _, (n, ch) in top], "achados": achados,
            "completou": completou}


async def main(ids):
    faltas = json.loads((RAIZ / "faltas.json").read_text(encoding="utf-8"))
    if ids:
        faltas = [s for s in faltas if s["tid"] in ids]
    res = json.loads(SAIDA.read_text(encoding="utf-8")) if SAIDA.exists() else {}
    cli = config.cliente("leitura")
    await cli.start()
    log(f"=== {time.strftime('%d/%m %H:%M')} — {len(faltas)} série(s)")
    for i, s in enumerate(faltas, 1):
        r = await uma_serie(cli, s)
        res[str(s["tid"])] = r
        SAIDA.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        faltava = {a: sorted(int(t) for t in f) for a, f in s["faltam"].items() if f}
        log(f"[{i}/{len(faltas)}] {s['nome']}: faltava {faltava} → completou {r['completou']} "
            f"({len(r['achados'])} episódios achados; canais: {r['canais'][:4]})")
    await cli.disconnect()


if __name__ == "__main__":
    asyncio.run(main({int(x) for x in sys.argv[1:]}))
