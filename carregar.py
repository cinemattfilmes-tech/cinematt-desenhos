"""Roda no PC: manda para o Supabase (tabelas d_*) o plano dos desenhos SIMPLES (só leitura no Telegram: nenhuma).

Entra = status OK ou OK parcial na Fase 0 e
  - filme com vídeo de áudio conhecido, ou
  - série (qualquer nº de temporadas): por temporada e áudio, os episódios completos ou contínuos desde o ep. 1
    (o que estiver certo vai; buraco no meio corta dali pra frente). Precisa ter a T1.
Fila em ordem de votos no TMDB (mais votado primeiro).

  python robo/carregar.py            mostra o que iria (não grava)
  python robo/carregar.py --gravar   grava no Supabase (anime, episodio_plano, fila)
"""
import sqlite3
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import re  # noqa: E402
import identificar  # noqa: E402  (detalhes do TMDB com o cache da Fase 0)
import segmentar  # noqa: E402
import supa  # noqa: E402
import tmdb_util  # noqa: E402

# ---- travas dos desenhos (conferência de 13/12 achou: vídeo de outro filme dentro do certo, versão com atores no
# lugar da animação, áudio trocado, série com atores, episódio fora de ordem). O que não passa fica de fora.
RE_ANO = re.compile(r"(?<!\d)(19[2-9]\d|20[0-3]\d)(?!\d)")
RE_SXE = re.compile(r"\bS(\d{1,2})\s*E(\d{1,3})\b|(?<![\dx])(\d{1,2})x(\d{1,3})(?![\dx])", re.I)
_CON = None
EXCLUIR = {("tv", 32605)}   # O Show dos Looney Tunes: o matt já tem o canal dele
GENERICOS = {"o filme", "the movie", "filme", "colecao", "collection"}


def _n(t):
    return tmdb_util.norm((t or "").replace("_", " ").replace(".", " "))


def textos(e):
    video = f"{e['legenda'] or ''} {e['nome_arquivo'] or ''}"
    bloco = f"{e['bloco_titulo'] or ''} {e['cabecalho_texto'] or ''}"
    return video, bloco


def e_animacao(d):
    return any(g.get("id") == 16 for g in d.get("genres", []))


def titulo_no_texto(d, texto):
    t = _n(texto)
    for nome in (d.get("title"), d.get("name"), d.get("original_title"), d.get("original_name")):
        if not nome:
            continue
        partes = [nome] + re.split(r"\s*[:\-–]\s*", nome)
        if any(len(_n(x)) >= 4 and _n(x) not in GENERICOS and _n(x) in t for x in partes):
            return True
    return False


def homonimo_maior(d, votos):
    """Existe filme NÃO animado com o mesmo nome e ano (±1) e mais votos? Então o vídeo provavelmente é ele
    (ex.: Scare Package 2019, terror com atores, x animação obscura de mesmo nome)."""
    ano = int((d.get("release_date") or "0")[:4] or 0)
    meus = {_n(d.get("title")), _n(d.get("original_title"))} - {""}
    for nome in meus:
        for r in (tmdb_util.tmdb("/search/movie", query=nome, language="pt-BR") or {}).get("results", [])[:20]:
            if r.get("id") == d.get("id") or 16 in (r.get("genre_ids") or []):
                continue
            ano_r = int((r.get("release_date") or "0")[:4] or 0)
            if ({_n(r.get("title")), _n(r.get("original_title"))} & meus and abs(ano_r - ano) <= 1
                    and (r.get("vote_count") or 0) > votos):
                return True
    return False


def nome_ambiguo(c, e):
    """Vários filmes do catálogo com exatamente o nome do bloco (ex.: 'Tom & Jerry')."""
    n = tmdb_util.norm(e["bloco_titulo"] or "")
    return c.execute("SELECT COUNT(DISTINCT tmdb_id) FROM catalogo_nomes WHERE nome_norm=? AND tipo='movie'",
                     (n,)).fetchone()[0] > 1


def filme_ok(e, d, votos):
    """Vídeo de filme confere com o filme do TMDB: sem marca de episódio, áudio escrito igual ao da trilha,
    ano escrito = ano do filme (ou +1, lançamento no Brasil) e, se a legenda é descritiva (tem ano), o nome do filme
    nela. Sem ano em lugar nenhum: só filme conhecido (>= 50 votos), para não casar curta obscuro de mesmo nome."""
    video, bloco = textos(e)
    if RE_SXE.search(video):
        return False
    a = segmentar.audio_de(video)
    if a in ("dublado", "legendado") and a != e["audio"]:
        return False
    ano = int((d.get("release_date") or "0")[:4] or 0)
    anos = [int(x) for x in RE_ANO.findall(video)]
    if anos:
        return any(x in (ano, ano + 1) for x in anos) and titulo_no_texto(d, video)
    anos_b = [int(x) for x in RE_ANO.findall(bloco)]
    if anos_b:
        return any(x in (ano, ano + 1) for x in anos_b)
    return votos >= 50 and not nome_ambiguo(_CON, e)


def episodio_ok(e, t):
    """Episódio de série: se o vídeo diz SxxEyy / NxMM, tem que ser exatamente esta temporada e episódio."""
    video, _ = textos(e)
    a = segmentar.audio_de(video)
    if a in ("dublado", "legendado") and a != e["audio"]:
        return False
    m = RE_SXE.search(video)
    if m:
        s, n = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return (int(s), int(n)) == (t, e["episodio"])
    return True


def alvo_temporadas(d, temps):
    """Episódios esperados por temporada. Em lançamento: só até o último episódio que já saiu."""
    alvo = dict(temps)
    ult = d.get("last_episode_to_air") or {}
    if d.get("next_episode_to_air") and ult.get("season_number"):
        su, eu = int(ult["season_number"]), int(ult.get("episode_number") or 0)
        alvo = {t: (n if t < su else eu) for t, n in temps.items() if t <= su}
    return alvo


def completo(d, temps, eps):
    """Algum áudio tem todas as temporadas do TMDB. Em lançamento: até o último episódio que já saiu."""
    alvo = alvo_temporadas(d, temps)
    tem = {(e["temporada"], e["audio"], e["episodio"]) for e in eps}
    return any(all((t, a, n) in tem for t, total in alvo.items() for n in range(1, total + 1))
               for a in ("dublado", "legendado"))


def planos():
    global _CON
    c = _CON = sqlite3.connect(RAIZ / "fase0_desenhos.db", timeout=60)
    c.row_factory = sqlite3.Row
    saida = []
    # "Revisão" só por trilha que não começa no ep 1 também entra: essa trilha é cortada (nada depois de buraco)
    for a in c.execute("SELECT * FROM anime_status WHERE status IN ('OK','OK parcial') OR (status='Revisão' "
                       "AND motivo LIKE 'alguma trilha não começa%') ORDER BY votos DESC"):
        tipo, tid = a["tmdb_tipo"], a["tmdb_id"]
        if (tipo, tid) in EXCLUIR:
            continue
        linhas = c.execute("""SELECT v.*, bv.legenda, bv.nome_arquivo, b.titulo bloco_titulo, b.cabecalho_texto
            FROM versao v
            LEFT JOIN video_mapa m ON m.chat_id=v.chat_id AND m.msg_id=v.msg_id
            LEFT JOIN bloco_videos bv ON bv.bloco_id=m.bloco_id AND bv.msg_id=v.msg_id
            LEFT JOIN blocos b ON b.id=m.bloco_id
            WHERE v.tmdb_tipo=? AND v.tmdb_id=? AND v.audio IN ('dublado','legendado')
            GROUP BY v.temporada, v.audio, v.episodio""", (tipo, tid)).fetchall()
        if not linhas:
            continue
        d = identificar.detalhes(tipo, tid)
        if not e_animacao(d):
            continue                                              # série/filme com atores: fora
        if tipo == "movie":
            trilhas = {}
            for r in linhas:
                if filme_ok(r, d, a["votos"] or 0):
                    trilhas.setdefault(r["audio"], r)
            eps = list(trilhas.values())
            if not eps or homonimo_maior(d, a["votos"] or 0):
                continue
        else:
            temps = {t: n for t, n in identificar.temporadas_tmdb(d).items() if t >= 1}
            eps = []
            parou = set()                                         # áudio que já teve temporada incompleta
            for t, total in sorted(temps.items()):
                for audio in ("dublado", "legendado"):
                    if audio in parou:
                        continue                                  # nada depois de um buraco (matt, 12/12)
                    por_ep = {r["episodio"]: r for r in linhas if r["audio"] == audio and r["temporada"] == t
                              and episodio_ok(r, t)}       # episódio que não confere vira buraco (corta dali)
                    k = 0
                    while k + 1 in por_ep and k < total:          # completa, ou contínua desde o ep. 1
                        k += 1
                    eps += [por_ep[n] for n in range(1, k + 1)]
                    if k < total:
                        parou.add(audio)
            # áudio só entra com a T1 inteira (em lançamento: até o último ep. que saiu) — matt: "não tem pq ter só 1
            # episódio legendado"
            alvo1 = alvo_temporadas(d, temps).get(1, 0)
            for audio in ("dublado", "legendado"):
                if sum(1 for e in eps if e["audio"] == audio and e["temporada"] == 1) < alvo1:
                    eps = [e for e in eps if e["audio"] != audio]
            if not eps or not any(e["temporada"] == 1 for e in eps):
                continue                                          # precisa começar na T1
            if not completo(d, temps, eps):
                continue          # série só com algum áudio completo (matt: "30 de 500 não é completo")
        saida.append({"tipo": tipo, "tid": tid, "nome": a["nome"], "votos": a["votos"] or 0,
                      "colecao": d.get("belongs_to_collection") if tipo == "movie" else None,
                      "data": d.get("release_date") or "",
                      "original": d.get("original_name") or d.get("original_title"),
                      "ano": (d.get("first_air_date") or d.get("release_date") or "")[:4], "eps": eps})
    return agrupar_colecoes(saida)


def agrupar_colecoes(ps):
    """Filmes da mesma coleção do TMDB ficam no MESMO canal (matt, 12/12: economiza canais).
    Vira um título tipo 'colecao' (id da coleção); cada filme entra com temporada = data de lançamento (AAAAMMDD,
    para a ordem) e episodio = id do filme no TMDB. Foto e sinopse saem do primeiro lançado (legendas.py)."""
    grupos, saida = {}, []
    for p in ps:
        if p["tipo"] == "movie" and p.get("colecao"):
            grupos.setdefault(p["colecao"]["id"], []).append(p)
        else:
            saida.append(p)
    for cid, filmes in grupos.items():
        if len(filmes) == 1:                  # só um filme da coleção: canal normal com o nome do filme
            saida.append(filmes[0])
            continue
        filmes.sort(key=lambda f: (f["data"] or "9999-12-31", f["tid"]))
        eps = []
        for f in filmes:
            ordem = int((f["data"] or "9999-12-31").replace("-", "")[:8])
            for e in f["eps"]:
                e = dict(e)
                e["temporada"], e["episodio"] = ordem, f["tid"]
                eps.append(e)
        col = filmes[0]["colecao"]
        saida.append({"tipo": "colecao", "tid": cid, "nome": col.get("name") or filmes[0]["nome"],
                      "votos": max(f["votos"] for f in filmes), "original": col.get("name"),
                      "ano": filmes[0]["ano"], "eps": eps, "filmes": [f["nome"] for f in filmes]})
    saida.sort(key=lambda p: -p["votos"])
    return saida


def main(gravar):
    ps = planos()
    n_eps = sum(len(p["eps"]) for p in ps)
    print(f"{len(ps)} desenhos/filmes simples, {n_eps} envios no total")
    for p in ps[:25]:
        trilhas = sorted({e["audio"] for e in p["eps"]})
        print(f"  {p['votos']:>6} votos · {p['nome']} ({p['tipo']}, {p['ano']}) · {len(p['eps'])} vídeos · {'+'.join(trilhas)}")
    if not gravar:
        print("(nada gravado; use --gravar)")
        return
    supa.upsert("anime", [{"tmdb_tipo": p["tipo"], "tmdb_id": p["tid"], "nome": p["nome"], "nome_original": p["original"],
                           "ano": p["ano"], "votos": p["votos"], "status": "OK"} for p in ps], "tmdb_tipo,tmdb_id")
    supa.upsert("episodio_plano", [{"tmdb_tipo": p["tipo"], "tmdb_id": p["tid"], "temporada": e["temporada"],
                                    "audio": e["audio"], "episodio": e["episodio"], "fonte": e["fonte"],
                                    "chat_id": e["chat_id"], "msg_id": e["msg_id"], "doc_id": e["doc_id"],
                                    "legenda_original": (e["legenda"] or "")[:1000]}
                                   for p in ps for e in p["eps"]], "tmdb_tipo,tmdb_id,temporada,audio,episodio")
    ja = {(f["tmdb_tipo"], f["tmdb_id"]) for f in supa.select("fila", colunas="tmdb_tipo,tmdb_id", limite=100000)}
    novos = [{"tmdb_tipo": p["tipo"], "tmdb_id": p["tid"], "prioridade": p["votos"]} for p in ps if (p["tipo"], p["tid"]) not in ja]
    if novos:
        supa.upsert("fila", novos, "tmdb_tipo,tmdb_id")
    print(f"Gravado. Fila: {len(novos)} novos.")
    limpar(ps)


def limpar(ps):
    """Tira do Supabase o que saiu do plano (correções da Fase 0). Mantém o que veio da busca de dublados.
    Episódio já enviado que saiu do plano é apagado do canal pelo publicador (reconciliar)."""
    plano = {(p["tipo"], p["tid"], e["temporada"], e["audio"], e["episodio"]) for p in ps for e in p["eps"]}
    titulos = {(p["tipo"], p["tid"]) for p in ps}
    sobra, tirar = set(), []
    for r in supa.select("episodio_plano", colunas="tmdb_tipo,tmdb_id,temporada,audio,episodio,fonte"):
        k = (r["tmdb_tipo"], r["tmdb_id"])
        if (r["fonte"] or "").startswith("busca"):
            sobra.add(k)
            continue
        if (*k, r["temporada"], r["audio"], r["episodio"]) in plano:
            sobra.add(k)
        else:
            tirar.append(r)
    # título que saiu inteiro: apaga de uma vez (linha por linha levava horas)
    inteiros = {(r["tmdb_tipo"], r["tmdb_id"]) for r in tirar} - sobra
    for t, i in inteiros:
        supa.delete("episodio_plano", f"tmdb_tipo=eq.{t}&tmdb_id=eq.{i}")
    for r in tirar:
        if (r["tmdb_tipo"], r["tmdb_id"]) in inteiros:
            continue
        supa.delete("episodio_plano", f"tmdb_tipo=eq.{r['tmdb_tipo']}&tmdb_id=eq.{r['tmdb_id']}&temporada=eq.{r['temporada']}"
                                      f"&audio=eq.{r['audio']}&episodio=eq.{r['episodio']}")
    fora = [f for f in supa.select("fila", colunas="tmdb_tipo,tmdb_id,estado")
            if (f["tmdb_tipo"], f["tmdb_id"]) not in titulos | sobra and f["estado"] == "esperando"]
    for f in fora:
        supa.delete("fila", f"tmdb_tipo=eq.{f['tmdb_tipo']}&tmdb_id=eq.{f['tmdb_id']}")
    print(f"Limpeza: {len(tirar)} episódios saíram do plano; {len(fora)} títulos saíram da fila.")


if __name__ == "__main__":
    main("--gravar" in sys.argv)
