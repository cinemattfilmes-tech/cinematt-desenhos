"""Conferência por canal (feita na sessão dos animes, para servir de modelo aos desenhos).

Só lê do Supabase, sem nenhum acesso ao Telegram. Para cada canal concluído, confere:
  1. envios em ordem: (temporada, episódio, dublado antes de legendado), na ordem de msg_destino;
  2. nenhum doc_id repetido;
  3. nada fora do plano e nada do plano faltando;
  4. a mensagem final (config final_<canal_id>) logo depois do último episódio.

Uso, de dentro da pasta do robô (que tem supa.py):
    python conferir_canais.py            -> tabelas dos animes (canal, envio, episodio_plano, config)
    python conferir_canais.py d_         -> tabelas dos desenhos (d_canal, d_envio, ...)
    python conferir_canais.py d_ 105248  -> um título só (tmdb_id)

Se o seu supa.py tiver config_get com tabela fixa, troque cfg_get abaixo pelo seu.
"""
import sys
from collections import Counter, defaultdict

import os
sys.path.insert(0, os.getcwd())          # usa o supa.py da pasta onde você rodar
import supa

P = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].isdigit() else ""
SO = next((int(a) for a in sys.argv[1:] if a.isdigit()), None)
ORDEM_AUDIO = {"dublado": 0, "legendado": 1}


def cfg_get(chave):
    r = supa.select(f"{P}config", f"chave=eq.{chave}", colunas="valor")
    return r[0]["valor"] if r else None


def chave(e):
    return (e["temporada"], e["episodio"], ORDEM_AUDIO.get(e["audio"], 9))


canais = supa.select(f"{P}canal", "canal_id=not.is.null", colunas="tmdb_tipo,tmdb_id,canal_id,titulo,estado")
if SO:
    canais = [c for c in canais if int(c["tmdb_id"]) == SO]
envios, plano = defaultdict(list), defaultdict(set)
for e in supa.select(f"{P}envio", colunas="tmdb_tipo,tmdb_id,temporada,audio,episodio,doc_id,msg_destino"):
    envios[(e["tmdb_tipo"], e["tmdb_id"])].append(e)
for e in supa.select(f"{P}episodio_plano", colunas="tmdb_tipo,tmdb_id,temporada,audio,episodio"):
    plano[(e["tmdb_tipo"], e["tmdb_id"])].add((e["temporada"], e["audio"], e["episodio"]))

ruins = 0
for c in canais:
    k = (c["tmdb_tipo"], c["tmdb_id"])
    env = sorted(envios[k], key=lambda e: e["msg_destino"])
    if not env:
        continue
    prob = []
    seq = [chave(e) for e in env]
    if seq != sorted(seq):
        i = next(i for i in range(1, len(seq)) if seq[i] < seq[i - 1])
        prob.append(f"fora de ordem na msg {env[i]['msg_destino']} ({seq[i - 1]} -> {seq[i]})")
    rep = [d for d, n in Counter(e["doc_id"] for e in env).items() if n > 1]
    if rep:
        prob.append(f"{len(rep)} arquivo(s) repetido(s)")
    tem = {(e["temporada"], e["audio"], e["episodio"]) for e in env}
    if plano[k]:
        if tem - plano[k]:
            prob.append(f"{len(tem - plano[k])} enviado(s) fora do plano")
        if c.get("estado") == "completo" and plano[k] - tem:
            prob.append(f"{len(plano[k] - tem)} do plano não enviado(s)")
    if c.get("estado") == "completo":
        final = cfg_get(f"final_{c['canal_id']}")
        if not final:
            prob.append("sem mensagem final")
        elif int(final) <= env[-1]["msg_destino"]:
            prob.append(f"mensagem final ({final}) antes do último episódio ({env[-1]['msg_destino']})")
    if prob:
        ruins += 1
        print(f"⚠️ {c['titulo']} ({k[0]} {k[1]}): " + "; ".join(prob))
print(f"Conferidos {len(canais)} canais: {ruins} com problema.")
