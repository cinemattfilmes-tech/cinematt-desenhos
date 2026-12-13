"""Conferência antes de publicar (só lê): para os N primeiros da fila e N sorteados, mostra o que vai sair.
Para cada título: TMDB (ano, gêneros, países: é animação?), e por trilha (temporada + áudio) a contagem contra
o TMDB e a legenda/arquivo original do 1º, do meio e do último episódio. Coleção: cada filme e os vídeos dele.

  python robo/conferir.py [n_primeiros] [n_sorteados] [semente]  > conferencia.txt
"""
import random
import sqlite3
import sys

import carregar
import identificar

n1 = int(sys.argv[1]) if len(sys.argv) > 1 else 40
n2 = int(sys.argv[2]) if len(sys.argv) > 2 else 40
random.seed(int(sys.argv[3]) if len(sys.argv) > 3 else 1)

c = sqlite3.connect(carregar.RAIZ / "fase0_desenhos.db", timeout=60)
c.row_factory = sqlite3.Row


def original(e):
    r = c.execute("""SELECT bv.legenda, bv.nome_arquivo, b.titulo FROM video_mapa m
        JOIN bloco_videos bv ON bv.bloco_id=m.bloco_id AND bv.msg_id=m.msg_id JOIN blocos b ON b.id=m.bloco_id
        WHERE m.chat_id=? AND m.msg_id=?""", (e["chat_id"], e["msg_id"])).fetchone()
    if not r:
        return "?"
    leg = " / ".join(l.strip() for l in (r["legenda"] or "").splitlines() if l.strip())[:110]
    return f"bloco '{(r['titulo'] or '')[:35]}' | {leg or r['nome_arquivo']}"


def cabecalho(tipo, tid):
    d = identificar.detalhes(tipo, tid)
    generos = ", ".join(g["name"] for g in d.get("genres", []))
    paises = ",".join(d.get("origin_country") or [p["iso_3166_1"] for p in d.get("production_countries", [])])
    ano = (d.get("first_air_date") or d.get("release_date") or "")[:4]
    alerta = "" if "Animação" in generos or "Animation" in generos else "   <<< SEM GÊNERO ANIMAÇÃO"
    return d, f"{tipo} {tid} · {ano} · {generos} · {paises}{alerta}"


def amostra(lista):
    return [lista[0], lista[len(lista) // 2], lista[-1]] if len(lista) > 2 else lista


def mostrar(i, p):
    print(f"\n### {i}. {p['nome']} — {p['votos']} votos")
    if p["tipo"] == "colecao":
        por_filme = {}
        for e in p["eps"]:
            por_filme.setdefault((e["temporada"], e["episodio"]), []).append(e)
        for (data, fid), eps in sorted(por_filme.items()):
            d, cab = cabecalho("movie", fid)
            print(f"  🎬 {d.get('title')} ({str(data)[:4]}) · {cab}")
            for e in eps:
                print(f"     {e['audio']}: {original(e)}")
        return
    d, cab = cabecalho(p["tipo"], p["tid"])
    print(f"  {cab}")
    if p["tipo"] == "movie":
        for e in p["eps"]:
            print(f"     {e['audio']}: {original(e)}")
        return
    temps = identificar.temporadas_tmdb(d)
    trilhas = {}
    for e in p["eps"]:
        trilhas.setdefault((e["temporada"], e["audio"]), []).append(e)
    for (t, a), eps in sorted(trilhas.items()):
        eps.sort(key=lambda e: e["episodio"])
        nums = [e["episodio"] for e in eps]
        ok = "ok" if nums == list(range(1, len(nums) + 1)) else "<<< FORA DE ORDEM/REPETIDO"
        print(f"  T{t} {a}: {len(eps)} de {temps.get(t)} ({ok})")
        for e in amostra(eps):
            print(f"     ep {e['episodio']:>3}: {original(e)}")


ps = carregar.planos()
print(f"{len(ps)} títulos no plano, {sum(len(p['eps']) for p in ps)} vídeos")
print(f"\n======== OS {n1} PRIMEIROS DA FILA ========")
for i, p in enumerate(ps[:n1], 1):
    mostrar(i, p)
print(f"\n======== {n2} SORTEADOS DO RESTO ========")
for i, p in enumerate(random.sample(ps[n1:], min(n2, len(ps) - n1)), 1):
    mostrar(i, p)
