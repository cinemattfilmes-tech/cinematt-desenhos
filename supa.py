"""Acesso mínimo ao Supabase pela API REST (PostgREST). Os desenhos usam as tabelas d_* (separadas dos animes)."""
import json
import time

import requests

import cfg


def _h(extra=None):
    if not cfg.SUPABASE_KEY:
        raise SystemExit("Falta SUPABASE_SECRET_KEY (chave secreta do projeto cinematt-animes, tabelas d_*)")
    h = {"apikey": cfg.SUPABASE_KEY, "Authorization": f"Bearer {cfg.SUPABASE_KEY}",
         "Content-Type": "application/json"}
    h.update(extra or {})
    return h


def T(tabela):
    return "d_" + {"anime": "titulo"}.get(tabela, tabela)


def _req(metodo, caminho, **kw):
    url = f"{cfg.SUPABASE_URL}/rest/v1/{caminho}"
    for tentativa in range(5):
        try:
            r = requests.request(metodo, url, timeout=30, **kw)
        except requests.RequestException:
            time.sleep(2 * (tentativa + 1))
            continue
        if r.status_code >= 500:
            time.sleep(2 * (tentativa + 1))
            continue
        if not r.ok:
            raise RuntimeError(f"Supabase {metodo} {caminho}: {r.status_code} {r.text[:300]}")
        return r.json() if r.text else None
    raise RuntimeError(f"Supabase fora do ar ({metodo} {caminho})")


def select(tabela, filtros="", ordem=None, limite=None, colunas="*"):
    """Lê em páginas de 1000 (o Supabase corta em 1000 linhas por resposta, sem avisar)."""
    q = f"{T(tabela)}?select={colunas}" + (f"&{filtros}" if filtros else "")
    if ordem:
        q += f"&order={ordem}"
    saida, pagina = [], 1000
    while True:
        falta = None if limite is None else limite - len(saida)
        if falta is not None and falta <= 0:
            break
        n = pagina if falta is None else min(pagina, falta)
        parte = _req("GET", q + f"&limit={n}&offset={len(saida)}", headers=_h()) or []
        saida += parte
        if len(parte) < n:
            break
    return saida


def upsert(tabela, linhas, conflito):
    if isinstance(linhas, dict):
        linhas = [linhas]
    for i in range(0, len(linhas), 500):
        _req("POST", f"{T(tabela)}?on_conflict={conflito}", data=json.dumps(linhas[i:i + 500], default=str),
             headers=_h({"Prefer": "resolution=merge-duplicates,return=minimal"}))


def update(tabela, filtros, valores):
    _req("PATCH", f"{T(tabela)}?{filtros}", data=json.dumps(valores, default=str),
         headers=_h({"Prefer": "return=minimal"}))


def delete(tabela, filtros):
    _req("DELETE", f"{T(tabela)}?{filtros}", headers=_h({"Prefer": "return=minimal"}))


def config_get(chave, padrao=None):
    r = select("config", f"chave=eq.{chave}")
    return r[0]["valor"] if r else padrao


def config_set(chave, valor):
    upsert("config", {"chave": chave, "valor": None if valor is None else str(valor),
                      "atualizado_em": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, "chave")


def evento(nivel, texto):
    try:
        _req("POST", T("evento"), data=json.dumps({"nivel": nivel, "texto": texto[:2000]}),
             headers=_h({"Prefer": "return=minimal"}))
    except Exception:
        pass
    print(f"[{nivel}] {texto}", flush=True)


def contar(tabela, filtros=""):
    url = f"{cfg.SUPABASE_URL}/rest/v1/{T(tabela)}?select=*" + (f"&{filtros}" if filtros else "")
    r = requests.head(url, headers=_h({"Prefer": "count=exact"}), timeout=30)
    faixa = r.headers.get("Content-Range", "*/0")
    return int(faixa.split("/")[-1] or 0)


def inserir(tabela, linha):
    _req("POST", T(tabela), data=json.dumps(linha, default=str), headers=_h({"Prefer": "return=minimal"}))
