"""Por que cada título montado na Fase 0 NÃO entrou na fila (só lê). Saída: resumo + detalhe por título.

  python robo/motivos.py > motivos.txt
"""
import sqlite3
from collections import Counter

import carregar
import identificar

c = carregar._CON = sqlite3.connect(carregar.RAIZ / "fase0_desenhos.db", timeout=60)
c.row_factory = sqlite3.Row
ps = carregar.planos()
c = carregar._CON
na_fila = {(p["tipo"], p["tid"]) for p in ps}
na_fila_filmes = set()                       # filmes que entraram como coleção contam pelo id do filme
for p in ps:
    if p["tipo"] == "colecao":
        na_fila_filmes |= {("movie", e["episodio"]) for e in p["eps"]}

cont, detalhe = Counter(), []
for a in c.execute("SELECT * FROM anime_status ORDER BY votos DESC"):
    tipo, tid = a["tmdb_tipo"], a["tmdb_id"]
    if (tipo, tid) in na_fila or (tipo, tid) in na_fila_filmes:
        cont["NA FILA"] += 1
        continue
    if (tipo, tid) in carregar.EXCLUIR:
        cont["excluído (matt já tem)"] += 1
        continue
    if a["status"] not in ("OK", "OK parcial") and not (a["status"] == "Revisão"
                                                       and (a["motivo"] or "").startswith("alguma trilha não começa")):
        m = f"status {a['status']}"
        cont[m] += 1
        detalhe.append((m, a["votos"], a["nome"], tipo, tid, (a["motivo"] or "")[:150]))
        continue
    linhas = c.execute("""SELECT v.*, bv.legenda, bv.nome_arquivo, b.titulo bloco_titulo, b.cabecalho_texto
        FROM versao v LEFT JOIN video_mapa m ON m.chat_id=v.chat_id AND m.msg_id=v.msg_id
        LEFT JOIN bloco_videos bv ON bv.bloco_id=m.bloco_id AND bv.msg_id=v.msg_id
        LEFT JOIN blocos b ON b.id=m.bloco_id
        WHERE v.tmdb_tipo=? AND v.tmdb_id=? AND v.audio IN ('dublado','legendado')
        GROUP BY v.temporada, v.audio, v.episodio""", (tipo, tid)).fetchall()
    if not linhas:
        cont["sem vídeo dub/leg"] += 1
        continue
    d = identificar.detalhes(tipo, tid)
    if not carregar.e_animacao(d):
        m = "TMDB sem gênero Animação"
        cont[m] += 1
        detalhe.append((m, a["votos"], a["nome"], tipo, tid, ""))
        continue
    if tipo == "movie":
        mots = [(r["audio"], carregar.motivo_filme(r, d, a["votos"] or 0), r) for r in linhas]
        if all(x[1] for x in mots):
            for audio, mot, r in mots:
                m = "filme: " + mot.split(" [")[0].split(" ≠")[0]
                cont[m] += 1
                v, b = carregar.textos(r)
                detalhe.append((m, a["votos"], a["nome"], tipo, tid,
                                f"[{audio}] {mot} | bloco '{(r['bloco_titulo'] or '')[:40]}' | {' '.join(v.split())[:140]}"))
        elif carregar.homonimo_maior(d, a["votos"] or 0):
            cont["filme: homônimo com atores mais votado"] += 1
            detalhe.append(("filme: homônimo com atores mais votado", a["votos"], a["nome"], tipo, tid, ""))
        else:
            cont["filme: ?"] += 1
        continue
    temps = {t: n for t, n in identificar.temporadas_tmdb(d).items() if t >= 1}
    alvo = carregar.alvo_temporadas(d, temps)
    falta = []
    for audio in ("dublado", "legendado"):
        tem = {(r["temporada"], r["episodio"]) for r in linhas if r["audio"] == audio}
        ruins = sorted(carregar.episodios_ruins(linhas, temps, audio))
        if not tem:
            continue
        faltam = [(t, n) for t, tot in sorted(alvo.items()) for n in range(1, tot + 1) if (t, n) not in tem]
        falta.append(f"{audio}: tem {len(tem)}/{sum(alvo.values())}"
                     + (f", faltam {len(faltam)} (1º T{faltam[0][0]}E{faltam[0][1]})" if faltam else "")
                     + (f", {len(ruins)} não conferem (1º T{ruins[0][0]}E{ruins[0][1]})" if ruins else ""))
    t1 = alvo.get(1, 0)
    t1_ok = any(sum(1 for r in linhas if r["audio"] == au and r["temporada"] == 1) >= t1 for au in ("dublado", "legendado"))
    m = "série: T1 incompleta" if not t1_ok else "série: nenhum áudio completo"
    cont[m] += 1
    detalhe.append((m, a["votos"], a["nome"], tipo, tid, f"TMDB {dict(alvo)} · " + " · ".join(falta)))

print("RESUMO")
for k, v in cont.most_common():
    print(f"  {v:>5}  {k}")
for m in sorted({x[0] for x in detalhe}):
    itens = [x for x in detalhe if x[0] == m]
    print(f"\n======== {m} ({len(itens)}) ========")
    for _, votos, nome, tipo, tid, info in sorted(itens, key=lambda x: -(x[1] or 0)):
        print(f"  {votos or 0:>6} · {nome} ({tipo} {tid}) · {info}")
