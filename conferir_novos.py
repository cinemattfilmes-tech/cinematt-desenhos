"""Confere uma amostra dos títulos que entrariam na fila e ainda NÃO estão nela (só lê)."""
import random
import sys

sys.argv = sys.argv[:1] + ["0", "0"]
import conferir  # noqa: E402  (carrega planos e as funções de exibição)
import supa  # noqa: E402

ja = {(f["tmdb_tipo"], f["tmdb_id"]) for f in supa.select("fila", colunas="tmdb_tipo,tmdb_id", limite=100000)}
novos = [p for p in conferir.ps if (p["tipo"], p["tid"]) not in ja]
print(f"\n======== {len(novos)} NOVOS; amostra de 50 ========")
random.seed(7)
for i, p in enumerate(random.sample(novos, min(50, len(novos))), 1):
    conferir.mostrar(i, p)
