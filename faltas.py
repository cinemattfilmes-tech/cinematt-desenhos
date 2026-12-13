"""Lista as séries (desenhos) que têm vídeos, mas faltam temporadas/episódios para algum áudio ficar completo.
Só lê (SQLite + TMDB em cache). Separa temporadas "extras" do TMDB (especiais, curtas, sem data, futuras).
Saída: desenhos/faltas.json e um resumo na tela.

  python robo/faltas.py
"""
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(AQUI))

import carregar  # noqa: E402
import identificar  # noqa: E402

RE_EXTRA = re.compile(r"especia|special|short|curta|minis[oó]d|extra|bonus|b[oô]nus|webis|\bova\b|filme|movie|"
                      r"pilot|piloto|compila|making", re.I)
HOJE = time.strftime("%Y-%m-%d")


def temporadas_reais(d):
    """{temporada: (episódios, nome, extra?)} só com temporada >= 1."""
    out = {}
    for s in d.get("seasons") or []:
        t = s.get("season_number") or 0
        if t < 1:
            continue
        n = s.get("episode_count") or 0
        nome = s.get("name") or ""
        data = s.get("air_date") or ""
        extra = (n == 0 or not data or data > HOJE or bool(RE_EXTRA.search(nome)))
        out[t] = (n, nome, extra)
    return out


def main():
    c = carregar._CON = sqlite3.connect(RAIZ / "fase0_desenhos.db", timeout=60)
    c.row_factory = sqlite3.Row
    saida = []
    for a in c.execute("SELECT * FROM anime_status WHERE tmdb_tipo='tv' AND status!='Pular' ORDER BY votos DESC"):
        tid = a["tmdb_id"]
        if ("tv", tid) in carregar.EXCLUIR:
            continue
        d = identificar.detalhes("tv", tid)
        if not carregar.e_animacao(d):
            continue
        linhas = c.execute("""SELECT v.*, bv.legenda, bv.nome_arquivo, b.titulo bloco_titulo, b.cabecalho_texto
            FROM versao v
            LEFT JOIN video_mapa m ON m.chat_id=v.chat_id AND m.msg_id=v.msg_id
            LEFT JOIN bloco_videos bv ON bv.bloco_id=m.bloco_id AND bv.msg_id=v.msg_id
            LEFT JOIN blocos b ON b.id=m.bloco_id
            WHERE v.tmdb_tipo='tv' AND v.tmdb_id=? AND v.audio IN ('dublado','legendado')
            GROUP BY v.temporada, v.audio, v.episodio""", (tid,)).fetchall()
        if not linhas:
            continue
        reais = temporadas_reais(d)
        temps = {t: n for t, (n, _, _) in reais.items()}
        alvo = carregar.alvo_temporadas(d, temps)
        tem, faltam = {}, {}
        for audio in ("dublado", "legendado"):
            ruins = carregar.episodios_ruins(linhas, temps, audio)
            bons = {(r["temporada"], r["episodio"]) for r in linhas if r["audio"] == audio
                    and (r["temporada"], r["episodio"]) not in ruins}
            if not bons:
                continue
            tem[audio] = {t: sum(1 for n in range(1, total + 1) if (t, n) in bons) for t, total in alvo.items()}
            faltam[audio] = {t: [n for n in range(1, total + 1) if (t, n) not in bons]
                             for t, total in alvo.items() if not reais.get(t, (0, "", False))[2]}
            faltam[audio] = {t: v for t, v in faltam[audio].items() if v}
        if not faltam or not any(faltam.values()) and tem:
            continue
        saida.append({"tid": tid, "nome": a["nome"], "original": d.get("original_name"), "votos": a["votos"] or 0,
                      "ano": (d.get("first_air_date") or "")[:4],
                      "temporadas": {t: {"eps": n, "nome": nome, "extra": ex} for t, (n, nome, ex) in reais.items()},
                      "alvo": alvo, "tem": tem, "faltam": faltam})
    (RAIZ / "faltas.json").write_text(json.dumps(saida, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(saida)} séries com falta")
    for s in saida[:60]:
        extras = [f"T{t} '{v['nome']}'" for t, v in s["temporadas"].items() if v["extra"]]
        res = "; ".join(f"{au[:3]}: " + ",".join(f"T{t}={s['tem'][au].get(t, 0)}/{s['alvo'][t]}" for t in s["alvo"])
                        for au in s["tem"])
        print(f"{s['votos']:>6} {s['nome'][:34]:34} | {res[:150]}" + (f" | extras: {extras}" if extras else ""))


if __name__ == "__main__":
    main()
