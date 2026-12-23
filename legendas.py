"""Post do canal, legendas dos episódios e escolha da imagem — no mesmo padrão do botposts.py."""
import re
import time

import requests
from telethon.tl.types import (MessageEntityBlockquote, MessageEntityBold, MessageEntityCustomEmoji,
                               MessageEntityItalic, MessageEntityTextUrl)

import cfg

AUDIO_EMOJI_ID = 5465287090352693530      # mesmos emojis Premium do botposts
SYNOPSIS_EMOJI_ID = 5443038326535759644
SYNOPSIS_EXPAND_AT = 330
IMG = "https://image.tmdb.org/t/p/original"
_cache = {}


def tmdb(caminho, **params):
    chave = (caminho, tuple(sorted(params.items())))
    if chave in _cache:
        return _cache[chave]
    params["api_key"] = cfg.TMDB_API_KEY
    for tentativa in range(4):
        r = requests.get(f"https://api.themoviedb.org/3{caminho}", params=params, timeout=30)
        if r.status_code == 429:
            time.sleep(3)
            continue
        r.raise_for_status()
        _cache[chave] = r.json()
        return _cache[chave]
    r.raise_for_status()


def u16(s):
    return len(s.encode("utf-16-le")) // 2


def nome_colecao(nome):
    """'Meu Malvado Favorito - Coleção' → 'Meu Malvado Favorito' (nome do canal)."""
    nome = re.sub(r"\s*[-–:]?\s*(cole[cç][aã]o|collection)\s*$", "", nome or "", flags=re.I)
    return re.sub(r"^\s*(cole[cç][aã]o|collection)\s*[-–:]?\s*", "", nome, flags=re.I).strip()


def detalhes_colecao(cid):
    """Coleção de filmes num canal só (matt, 12/12): os filmes que estão no plano, do mais antigo ao mais novo.
    Foto e sinopse do primeiro lançado; título do post com todos os filmes + [nome da coleção em inglês]."""
    import supa
    plano = supa.select("episodio_plano", f"tmdb_tipo=eq.colecao&tmdb_id=eq.{cid}", colunas="temporada,episodio")
    ids = [f for _, f in sorted({(r["temporada"], r["episodio"]) for r in plano})]
    if not ids:
        raise RuntimeError(f"coleção {cid} sem filmes no plano")
    filmes = [detalhes("movie", i) for i in ids]
    pt = tmdb(f"/collection/{cid}", language="pt-BR")
    en = tmdb(f"/collection/{cid}", language="en-US")
    d = dict(filmes[0])
    d.update(tipo="colecao", id=cid, filmes=filmes, colecao_en=en.get("name") or pt.get("name") or "",
             pt=nome_colecao(pt.get("name")) or filmes[0]["pt"], temporadas=None, eps_por_temp={}, lancando=False)
    return d


def detalhes(tipo, tid):
    if tipo == "colecao":
        return detalhes_colecao(tid)
    d = tmdb(f"/{tipo}/{tid}", language="pt-BR", append_to_response="images",
             include_image_language="pt,en,ja,null")
    en = tmdb(f"/{tipo}/{tid}", language="en-US")
    pt = d.get("title" if tipo == "movie" else "name") or ""
    orig = d.get("original_title" if tipo == "movie" else "original_name") or pt
    ingles = en.get("title" if tipo == "movie" else "name") or orig or pt
    sinopse = (d.get("overview") or "").strip() or (en.get("overview") or "").strip() or "Sinopse não disponível."
    data = d.get("release_date" if tipo == "movie" else "first_air_date") or ""
    return {
        "tipo": tipo, "id": tid, "pt": pt, "orig": orig, "en": ingles, "ano": data[:4] or "????",
        "generos": [g["name"] for g in d.get("genres", [])][:2], "sinopse": sinopse,
        "temporadas": d.get("number_of_seasons") if tipo == "tv" else None,
        "eps_por_temp": {int(x["season_number"]): int(x.get("episode_count") or 0) for x in d.get("seasons", [])
                         if (x.get("season_number") or 0) > 0 and (x.get("episode_count") or 0) > 0},
        "imagem": escolher_imagem(d), "pais": (d.get("origin_country") or [None])[0],
        "idioma": d.get("original_language"),
        # em lançamento = saindo episódio AGORA: próximo episódio marcado no TMDB ou último há até 45 dias
        # ("em produção" sozinho pega série parada entre temporadas, como Vinland Saga) → pasta "semanais"
        "lancando": em_lancamento(d) if tipo == "tv" else False,
    }


def em_lancamento(d):
    import datetime
    if d.get("status") in ("Ended", "Canceled"):
        return False
    if d.get("next_episode_to_air"):
        return True
    try:
        ultimo = datetime.date.fromisoformat((d.get("last_episode_to_air") or {}).get("air_date") or "")
    except ValueError:
        return False
    return (datetime.date.today() - ultimo).days <= 45


def escolher_imagem(d):
    """Imagem do post/canal: fundo (paisagem) em pt, en, ja, sem idioma; dentro de cada um, mais votada e maior."""
    imgs = d.get("images") or {}
    ordem = {"pt": 0, "en": 1, "ja": 2, None: 3}
    for lista in (imgs.get("backdrops") or [], imgs.get("posters") or []):
        boas = [x for x in lista if x.get("file_path") and x.get("iso_639_1") in ordem]
        if boas:
            boas.sort(key=lambda x: (ordem[x.get("iso_639_1")], -(x.get("vote_count") or 0),
                                     -(x.get("vote_average") or 0), -(x.get("width") or 0) * (x.get("height") or 0)))
            return IMG + boas[0]["file_path"]
    for campo in ("backdrop_path", "poster_path"):
        if d.get(campo):
            return IMG + d[campo]
    return None


def titulo_post(d):
    if d["tipo"] == "colecao":
        filmes = ", ".join(f"{f['pt']} ({f['ano']})" for f in d["filmes"])
        return filmes + (f" [{d['colecao_en']}]" if d.get("colecao_en") else "")
    base = d["pt"]
    if d.get("en") and d["en"].casefold() != d["pt"].casefold():
        base += f" [{d['en']}]"
    return f"{base} ({d['ano']})"


def linha_generos(d):
    g = ", ".join(d["generos"]) or "Gênero não informado"
    if d["tipo"] == "tv" and d.get("temporadas"):
        n = d["temporadas"]
        g += f"; {n} {'Temporada' if n == 1 else 'Temporadas'}"
    return g


def post_do_canal(d, audio):
    """Texto + entidades Telethon do 1º post (igual ao make_caption_and_entities do botposts)."""
    icone = "📺" if d["tipo"] == "tv" else "🎬"
    titulo, generos = titulo_post(d), linha_generos(d)
    fixo = f"{icone} {titulo}\n{generos}\n🎶 {audio}\n\n💬 Sinopse:\n"
    cabe = max(20, 1000 - u16(fixo))
    sinopse = d["sinopse"]
    while u16(sinopse) > cabe:
        sinopse = sinopse[:-1]
    if sinopse != d["sinopse"]:
        sinopse = sinopse.rstrip() + "…"
    texto = fixo + sinopse

    def off(s):
        return u16(texto[:texto.index(s)])
    ents = [MessageEntityBold(off(titulo), u16(titulo)), MessageEntityItalic(off(generos), u16(generos)),
            MessageEntityCustomEmoji(off("🎶"), u16("🎶"), AUDIO_EMOJI_ID),
            MessageEntityCustomEmoji(off("💬"), u16("💬"), SYNOPSIS_EMOJI_ID),
            MessageEntityBold(off("Sinopse:"), u16("Sinopse:")),
            MessageEntityBlockquote(u16(texto) - u16(sinopse), u16(sinopse), collapsed=len(sinopse) > SYNOPSIS_EXPAND_AT)]
    return texto, ents


def com_assistir(texto, entidades, link):
    """Post no 🌈 CINEMATT Desenhos: o 1º post + '▶️ ASSISTIR' com o convite (igual ao publish_to_cinematt)."""
    novo = texto.rstrip() + "\n\n▶️ ASSISTIR"
    ents = list(entidades or [])
    ents.append(MessageEntityTextUrl(u16(novo[:novo.rfind("ASSISTIR")]), u16("ASSISTIR"), link))
    return novo, ents


def bandeira(d):
    cod = (d.get("pais") or {"en": "US", "fr": "FR", "es": "ES", "it": "IT", "de": "DE"}.get(d.get("idioma") or "", "")).upper()
    if len(cod) == 2 and cod.isalpha():
        return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in cod)
    return "🌐"


def modo_fonte(tid):
    """Série publicada com a numeração da fonte (o TMDB conta os episódios de outro jeito; ver planos_da_fonte no carregar)."""
    import supa
    return any(x.get("status") == "fonte" for x in supa.select("anime", f"tmdb_tipo=eq.tv&tmdb_id=eq.{tid}", colunas="status"))


def sem_titulo(tid):
    """Temporadas em que a ordem da fonte é outra: a legenda não leva o título do TMDB (seria o de outro episódio)."""
    import supa
    for x in supa.select("anime", f"tmdb_tipo=eq.tv&tmdb_id=eq.{tid}", colunas="status"):
        if (x.get("status") or "").startswith("sem_titulo:"):
            return {int(t) for t in x["status"].split(":")[1].split(",")}
    return set()


def nomes_episodios(tid, temporada):
    """Nome de cada episódio (pt-BR, senão en-US); genéricos ('Episódio 3') ficam de fora, como no botposts."""
    if modo_fonte(tid) or int(temporada) in sem_titulo(tid):
        return {}                                    # o T1E3 da fonte não é o T1E3 do TMDB: sem título
    pt = tmdb(f"/tv/{tid}/season/{temporada}", language="pt-BR").get("episodes", [])
    en = {int(x.get("episode_number") or 0): x for x in tmdb(f"/tv/{tid}/season/{temporada}", language="en-US").get("episodes", [])}

    def util(nome, n):
        nome = (nome or "").strip()
        return bool(nome) and nome.casefold() not in {str(n), f"episódio {n}", f"episodio {n}", f"episode {n}"}
    saida = {}
    for ep in pt:
        n = int(ep.get("episode_number") or 0)
        nome = (ep.get("name") or "").strip()
        if not util(nome, n):
            nome = (en.get(n, {}).get("name") or "").strip()
        saida[n] = nome if util(nome, n) else None
    return saida


def legenda_episodio(d, temporada, episodio, audio, nome=None):
    linha_audio = "🇧🇷 Dublado" if audio == "dublado" else f"{bandeira(d)} Legendado"
    if d["tipo"] == "movie":
        return linha_audio
    if d["tipo"] == "colecao":                      # na coleção, cada vídeo diz qual filme é
        f = next((x for x in d["filmes"] if int(x["id"]) == int(episodio)), None)
        return f"🎬 {f['pt']} ({f['ano']})\n{linha_audio}" if f else linha_audio
    base = f"T{temporada} - Episódio {episodio}" + (f": {nome}" if nome else "")
    return f"{base}\n{linha_audio}"


def audio_do_post(trilhas):
    tem = {a for a in trilhas}
    if {"dublado", "legendado"} <= tem:
        return "Dublado e Legendado"
    return "Dublado" if "dublado" in tem else "Legendado"


def nome_canal(d):
    return f"{d['pt']} | CINEMATT"
