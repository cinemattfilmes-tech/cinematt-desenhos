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

import json  # noqa: E402
import re  # noqa: E402
import unicodedata  # noqa: E402
import identificar  # noqa: E402  (detalhes do TMDB com o cache da Fase 0)
import segmentar  # noqa: E402
import supa  # noqa: E402
import tmdb_util  # noqa: E402

# ---- travas dos desenhos (conferência de 13/12 achou: vídeo de outro filme dentro do certo, versão com atores no
# lugar da animação, áudio trocado, série com atores, episódio fora de ordem). O que não passa fica de fora.
RE_ANO = re.compile(r"(?<![\dx])(18[89]\d|19\d\d|20[0-3]\d)(?![\dxp])", re.I)   # não pega 1920x800 nem 1080p
RE_PORTUGAL = re.compile(r"portugal|pt-pt|\U0001F1F5\U0001F1F9|europeu", re.I)   # dublagem de Portugal não é a BR
RE_TRAILER = re.compile(r"\btrailer\b|\bteaser\b", re.I)
RE_CAM = re.compile(r"cam-?rip|hd-?cam|telesync|[._ \[(]cam[._ \])]|[._ \[(]ts[._ \])]", re.I)
RE_EP_LISTA = re.compile(r"^\s*\d{1,3}\s*[-–.]\s")   # "01 - Noite de Natal": episódio de série, não filme
# S01E05 grudado no nome ("ScavengersReignS01E05_1080p") também vale; "DD51x264" (áudio 5.1 + codec) não é 51x264
# (Planeta dos Abutres perdeu o dublado inteiro por isso, revisão 23/12)
RE_SXE = re.compile(r"(?<!\d)S(\d{1,2})\s*E(\d{1,3})(?!\d)|(?<![A-Za-z\dx])(\d{1,2})x(\d{1,3})(?![\dx])(?<!x26[45])", re.I)
_CON = None
EXCLUIR = {("tv", 96523),  # Careta e Mutreta: escrito dublado, toca inglês
           ("tv", 3026),  # Riquinho: a fonte só tem parte (faltam 01-A, 02-B, 03-A...)
           ("tv", 32605), ("tv", 83558), ("tv", 245842),
           ("tv", 31216), ("tv", 156608)}   # Um Drink no Inferno e Eureka (com atores)
#   # O Show dos Looney Tunes: o matt já tem o canal dele
GENERICOS = {"o filme", "the movie", "filme", "colecao", "collection"}


def _n(t):
    t = "".join(ch for ch in (t or "") if unicodedata.category(ch) != "Cf")   # tira caracteres invisíveis (Espad‪a‬)
    return tmdb_util.norm(t.replace("_", " ").replace(".", " "))


def textos(e):
    video = f"{e['legenda'] or ''} {e['nome_arquivo'] or ''}"
    bloco = f"{e['bloco_titulo'] or ''} {e['cabecalho_texto'] or ''}"
    return video, bloco


def e_animacao(d):
    return any(g.get("id") == 16 for g in d.get("genres", []))


PARADAS = {"o", "a", "os", "as", "e", "de", "do", "da", "dos", "das", "the", "of", "and", "um", "uma", "em", "no",
           "na", "s", "et", "le", "la", "les", "du", "des", "y", "el", "en", "to", "in"}
ROMANOS = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6"}


def palavras(t):
    """Palavras normalizadas: 'II' → '2', plural simples tirado ('ninjas' = 'ninja')."""
    out = []
    for w in _n(t).split():
        w = ROMANOS.get(w, w)
        out.append(w[:-1] if len(w) > 4 and w.endswith("s") and not w.isdigit() else w)
    return out


def variantes(d):
    """Nomes do filme: pt, original, inglês e títulos alternativos do TMDB (BR/PT/US/GB)."""
    nomes = {d.get("title"), d.get("original_title")}
    if d.get("id"):
        nomes.add((tmdb_util.tmdb(f"/movie/{d['id']}", language="en-US") or {}).get("title"))
        for x in (tmdb_util.tmdb(f"/movie/{d['id']}/alternative_titles") or {}).get("titles", []):
            if x.get("iso_3166_1") in ("BR", "PT", "US", "GB"):
                nomes.add(x.get("title"))
    return [n for n in nomes if n]


def titulo_no_texto(d, texto, minimo=1):
    """O nome do filme está no texto: todas as palavras importantes de algum dos nomes (ou 80% se tem 5+). Se logo
    depois da última palavra do nome vem um número de continuação que o nome não tem ('Kung Fu Panda 4',
    'Frozen II', 'Pets ... Bichos 2'), é outro filme. minimo = nº mínimo de palavras importantes."""
    tw = palavras(texto)
    ts = set(tw)
    for nome in variantes(d):
        imp = [w for w in palavras(nome) if w not in PARADAS]
        if len(imp) < minimo or not imp:
            continue
        achou = sum(1 for w in imp if w in ts)
        if achou < (len(imp) if len(imp) < 5 else 0.8 * len(imp)):
            continue
        ult = imp[-1]
        # (se depois do número o nome recomeça, é numeração de arquivo: "Imperador 2_A_Nova_Onda...")
        continuacao = any(tw[i] == ult and i + 1 < len(tw) and tw[i + 1] in {"2", "3", "4", "5", "6", "7", "8", "9"}
                          and tw[i + 1] not in imp and imp[0] not in tw[i + 2:i + 5] for i in range(len(tw)))
        if continuacao:
            continue
        return True
    return False


def outro_filme_no_ano(d, ano_video):
    """Existe OUTRO filme com o mesmo nome lançado no ano escrito no vídeo? (Cinderela 2015, Mulan 2020...)"""
    meus = {_n(x) for x in variantes(d)}
    for nome in {d.get("title"), d.get("original_title")} - {None}:
        res = (tmdb_util.tmdb("/search/movie", query=nome, year=ano_video, language="pt-BR") or {}).get("results", [])
        for r in res[:10]:
            if r.get("id") == d.get("id"):
                continue
            deles = {_n(r.get("title")), _n(r.get("original_title"))} - {""}
            if any(m and (m == x or f" {m} " in f" {x} ") for m in meus for x in deles):
                return True
    return False


def homonimo_maior(d, votos):
    """Existe filme NÃO animado com o mesmo nome e ano (±1) e mais votos? Então o vídeo provavelmente é ele
    (ex.: Scare Package 2019, terror com atores, x animação obscura de mesmo nome)."""
    ano = int((d.get("release_date") or "0")[:4] or 0)
    meus = {_n(x) for x in variantes(d)} - {""}
    for nome in meus:
        for r in (tmdb_util.tmdb("/search/movie", query=nome, language="pt-BR") or {}).get("results", [])[:20]:
            if r.get("id") == d.get("id") or 16 in (r.get("genre_ids") or []):
                continue
            ano_r = int((r.get("release_date") or "0")[:4] or 0)
            if ({_n(r.get("title")), _n(r.get("original_title"))} & meus and abs(ano_r - ano) <= 1
                    and (r.get("vote_count") or 0) > votos):
                return True
    return False


def nome_ambiguo(c, e, votos=0):
    """Outro filme do catálogo com exatamente o nome do bloco e votos relevantes (>= 10% deste). Ex.: 'Tom & Jerry'.
    Um curta obscuro de mesmo nome não atrapalha (A Princesa e o Sapo)."""
    n = tmdb_util.norm(e["bloco_titulo"] or "")
    ids = [r[0] for r in c.execute("SELECT DISTINCT tmdb_id FROM catalogo_nomes WHERE nome_norm=? AND tipo='movie'", (n,))]
    if len(ids) <= 1:
        return False
    vs = sorted((c.execute("SELECT votos FROM catalogo WHERE tipo='movie' AND tmdb_id=?", (i,)).fetchone() or [0])[0] or 0
                for i in ids)
    return len(vs) > 1 and vs[-2] >= 0.1 * max(votos, vs[-1])


def filme_ok(e, d, votos):
    return motivo_filme(e, d, votos) is None


TECNICOS = set("""dublado dublada dub legendado legendada leg dual audio portugues ingles legenda legendas qualidade fhd hd
uhd 4k 1080p 720p 480p 2160p web dl webrip bluray brrip bdrip hdrip dvdrip x264 x265 h264 h265 hevc aac ac3 ddp5 dd5 mp4 mkv
m4v avi filme filmes lancamento resolucao idioma pixels pixel completo nacional download livre imagem cinema hdcam camrip
torrent upload remasterizado remaster versao classica dublagem animacao animado desenho br pt brasil oficial hdr dsnp amzn nf
yts mx am lt pahe in eu xyz com net org www canal grupo arquivo video parte sinopse genero ano duracao direcao bot""".split())


def significativas(texto):
    """Palavras de 'nome' no texto do vídeo (tira @canais, links, termos técnicos, números e palavras curtas)."""
    t = re.sub(r"@\S+|https?://\S+|t\.me/\S+", " ", texto or "")
    return [w for w in palavras(t) if w not in PARADAS and w not in TECNICOS and not w.isdigit() and len(w) > 2
            and not re.search(r"baixar|series|filmes|torrent|mp4$|net$", w)]


def _desleet(t):
    """'Georg3_o Curios0' -> 'George o Curioso' (número no meio de palavra vira letra)."""
    tab = {"3": "e", "0": "o", "4": "a", "1": "i", "5": "s", "7": "t"}
    return re.sub(r"(?<=[A-Za-z])[013457]|[013457](?=[A-Za-z])", lambda m: tab[m.group(0)], t or "")


def parecido(d, texto):
    """Pelo menos 60% das palavras importantes de algum nome do filme aparecem (aceita 'Treinar o Seu Dragão')."""
    ts = set(palavras(texto))
    for nome in variantes(d):
        imp = [w for w in palavras(nome) if w not in PARADAS]
        if imp and (sum(1 for w in imp if w in ts) >= max(1, -(-len(imp) * 6 // 10)) or (len(imp[0]) >= 4 and imp[0] in ts)):
            return True
    return False


def motivo_filme(e, d, votos):
    """Vídeo de filme confere com o filme do TMDB (None = ok; senão o motivo). O ano é só pista (matt, 13/12: "o ano
    não é problema se o filme for o certo"): ano diferente só corta se existe OUTRO filme com esse nome naquele ano."""
    video, bloco = textos(e)
    m_lista = RE_EP_LISTA.search(e["legenda"] or "")
    # "01 - Noite de Natal" é episódio; "1 - Yu-Gi-Oh! O Filme..." é só a numeração do canal (o nome vem depois)
    if m_lista and (any(_n(x).startswith(m_lista.group(0).strip(" -–.").strip()) for x in variantes(d))
                    or titulo_no_texto(d, (e["legenda"] or "")[m_lista.end():], minimo=3)
                    or (titulo_no_texto(d, (e["legenda"] or "")[m_lista.end():], minimo=2)
                        and titulo_no_texto(d, e["bloco_titulo"] or ""))):
        m_lista = None
    if RE_SXE.search(video) or m_lista:
        return "marca de episódio"
    # o vídeo tem um nome escrito (legenda/arquivo) e não é o deste filme: é outro filme, mesmo que o bloco diga este
    # (Branca de Neve com vídeo de Star Wars IX). O bloco só vale quando o vídeo não tem nome nenhum.
    if len(significativas(video)) >= 2 and not parecido(d, video) and not parecido(d, _desleet(video)):
        return "vídeo com nome de outro filme"
    a = segmentar.audio_de(video)
    if a in ("dublado", "legendado") and a != e["audio"] and ouvido(e) != e["audio"]:
        return f"áudio escrito {a}"
    ano = int((d.get("release_date") or "0")[:4] or 0)
    anos = [int(x) for x in RE_ANO.findall(video)]
    # filme pouco conhecido (curta obscuro de mesmo nome que um filme com atores) exige mais certeza
    if anos:
        if not titulo_no_texto(d, video):
            return "legenda sem o nome do filme"
        if any(abs(x - ano) <= 1 for x in anos):
            if votos < 30 and ano not in anos and not titulo_no_texto(d, video, minimo=2):
                return "pouco conhecido, ano diferente e nome curto"
            return None
        if votos < 100 or not titulo_no_texto(d, video, minimo=2):
            return f"ano {anos} ≠ {ano} e filme pouco conhecido ou nome curto"
        outros = [x for x in set(anos) if outro_filme_no_ano(d, x)]
        return f"ano {outros} é de outro filme com esse nome" if outros else None
    anos_b = [int(x) for x in RE_ANO.findall(bloco)]
    if anos_b and not any(abs(x - ano) <= 1 for x in anos_b):
        if votos < 100 or not titulo_no_texto(d, f"{video} {e['bloco_titulo'] or ''}", minimo=2):
            return f"ano do bloco {anos_b} ≠ {ano} e filme pouco conhecido ou nome curto"
        outros = [x for x in set(anos_b) if outro_filme_no_ano(d, x)]
        if outros:
            return f"ano do bloco {outros} é de outro filme com esse nome"
        if not titulo_no_texto(d, f"{video} {e['bloco_titulo'] or ''}"):
            return "bloco com outro ano e sem o nome do filme"
        return None
    if votos < 10:
        return "sem ano e muito pouco conhecido"
    exato = {_n(x) for x in variantes(d)} & {_n(e["legenda"]), _n(e["bloco_titulo"])} - {""}
    if votos < 50 and not exato and not titulo_no_texto(d, f"{video} {e['bloco_titulo'] or ''}", minimo=3):
        return "sem ano e poucos votos"
    if nome_ambiguo(_CON, e, votos):
        return "sem ano e nome ambíguo"
    return None


def rotulo(e):
    video, _ = textos(e)
    m = RE_SXE.search(video)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2))) if m.group(1) else (int(m.group(3)), int(m.group(4)))


def episodios_ruins(linhas, temps, audio):
    """Episódios de um áudio que não conferem. A fonte pode dividir as temporadas diferente do TMDB (ThunderCats
    'S02E066', X-Men Evolution 'S01E14' = T2E1), então não exige SxxEyy igual: exige que a numeração escrita ANDE
    junto com a posição (mesma temporada escrita: +1 por episódio; temporada escrita nova: recomeça ou continua a
    contagem). Quebrou (Conde Von Pato T4: E05, E06, E07, E03...) → dali em diante não confere. Áudio escrito
    diferente também não confere."""
    ordem = sorted((r for r in linhas if r["audio"] == audio), key=lambda r: (r["temporada"], r["episodio"]))
    absoluto = lambda t, n: sum(v for k, v in temps.items() if 1 <= k < t) + n
    ruins, ant, ant_pos, quebrou = set(), None, None, False
    for pos, r in enumerate(ordem):
        chave = (r["temporada"], r["episodio"])
        a = segmentar.audio_de(textos(r)[0])
        if quebrou or (a in ("dublado", "legendado") and a != audio and ouvido(r) != audio):
            ruins.add(chave)
            continue
        lab = rotulo(r)
        if lab is None:
            continue
        s_, n_ = lab
        if lab == chave:                 # etiqueta igual ao episódio: certo, mesmo com buraco antes (Jovens Titãs S03E11)
            ok = True
        elif ant is None:
            ok = n_ in (r["episodio"], absoluto(*chave)) or (chave == (1, 1) and n_ == 1)
        else:
            k = pos - ant_pos
            ok = (s_ == ant[0] and n_ == ant[1] + k) or (s_ > ant[0] and (n_ <= k or n_ == ant[1] + k))
        if not ok:
            quebrou = True
            ruins.add(chave)
            continue
        ant, ant_pos = lab, pos
    return ruins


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


CONFERIR = set()     # (chat_id, msg_id) com áudio deduzido "dublado" sem nada escrito na fonte (o bot avisa o matt)


_OUVIDOS = None


def ouvido(r):
    """Áudio que o ouvir.py escutou nesse vídeo (ouvidos.json); None se não foi ouvido com clareza."""
    global _OUVIDOS
    if _OUVIDOS is None:
        arq = RAIZ / "ouvidos.json"
        _OUVIDOS = json.loads(arq.read_text(encoding="utf-8")) if arq.exists() else {}
    return _OUVIDOS.get(f"{r['chat_id']}|{r['msg_id']}")


def marcar_conferir(c):
    """matt (13/12): áudio não escrito vira dublado; ao publicar, o bot avisa para ele conferir (e editar se for leg)."""
    CONFERIR.clear()
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='audio_detectado'").fetchone():
        return
    CONFERIR.update((r[0], r[1]) for r in c.execute("""
        SELECT m.chat_id, m.msg_id FROM video_mapa m
        JOIN identificacao i ON i.bloco_id=m.bloco_id
        JOIN audio_detectado d ON d.tmdb_tipo=m.tmdb_tipo AND d.tmdb_id=m.tmdb_id AND d.fonte=m.fonte
        WHERE m.audio='dublado' AND (i.audio IS NULL OR i.audio NOT IN ('dublado','legendado'))
          AND d.detalhe LIKE '%padrão do matt%'"""))
    CONFERIR.difference_update([k for k in CONFERIR if ouvido({"chat_id": k[0], "msg_id": k[1]}) == "dublado"])   # já ouvi: é dublado


_BUSCA = None


def de_outra(tid, x):
    """Vídeo da busca com o nome de outra série que contém o desta (Liga da Justiça SEM LIMITES dentro de Liga da Justiça)."""
    import juntar
    meu, outro = juntar.nome_de_outra(_CON, tid, (x.get("arquivo"), (x.get("texto") or "")[:200]))
    return bool(outro and (not meu or (f" {meu} " in f" {outro} " and meu != outro)))


def extras_da_busca(tid, linhas, ruins):
    """Episódios achados pela busca no Telegram inteiro (robo/busca_series.py → busca_series.json) para os buracos.
    Dublado aceita áudio não escrito ("?" → dublado, regra do matt; vai marcado para ele conferir); legendado só com
    "legendado" escrito. Entra só onde a fonte principal não tem o episódio (ou o dela não confere)."""
    global _BUSCA
    if _BUSCA is None:
        arq = RAIZ / "busca_series.json"
        _BUSCA = json.loads(arq.read_text(encoding="utf-8")) if arq.exists() else {}
    s = _BUSCA.get(str(tid)) or next((v for v in _BUSCA.values() if v.get("tid") == tid), None)
    if not s:
        return []
    tem = {(r["audio"], r["temporada"], r["episodio"]) for r in linhas
           if (r["temporada"], r["episodio"]) not in ruins.get(r["audio"], set())}
    usados = {r["doc_id"] for r in linhas}
    extras = []
    for audio in ("dublado", "legendado"):
        chaves = {(int(k.split("|")[1]), int(k.split("|")[2])) for k in s["achados"] if k.split("|")[0] in (audio, "?")}
        for t, n in sorted(chaves):
            if (audio, t, n) in tem:
                continue
            cands = [(c, False) for c in s["achados"].get(f"{audio}|{t}|{n}", [])]
            if audio == "dublado":
                cands += [(c, True) for c in s["achados"].get(f"?|{t}|{n}", [])]
            cands = [x for x in cands if x[0]["doc_id"] not in usados and not de_outra(tid, x[0])]
            if not cands:
                continue
            c, deduzido = max(cands, key=lambda x: (not x[1], x[0].get("h") or 0))
            usados.add(c["doc_id"])
            fonte = "busca: " + (f"@{c['username']} | " if c.get("username") else "") + (c.get("canal") or "")
            extras.append({"tmdb_tipo": "tv", "tmdb_id": tid, "temporada": t, "audio": audio, "episodio": n,
                           "fonte": fonte[:200], "chat_id": c["chat_id"], "msg_id": c["msg_id"], "doc_id": c["doc_id"],
                           "altura": c.get("h"), "legenda": c.get("texto") or "", "nome_arquivo": c.get("arquivo"),
                           "duracao": c.get("dur"), "bloco_titulo": None, "cabecalho_texto": None})
            if ouvido(c) in ("legendado", "original") and audio == "dublado":
                extras.pop()                       # escutado: não é dublado
                continue
            if deduzido and ouvido(c) != "dublado":
                CONFERIR.add((c["chat_id"], c["msg_id"]))
    return extras


def planos():
    global _CON
    c = _CON = sqlite3.connect(RAIZ / "fase0_desenhos.db", timeout=60)
    c.row_factory = sqlite3.Row
    marcar_conferir(c)
    saida = []
    # "Revisão" só por trilha que não começa no ep 1 também entra: essa trilha é cortada (nada depois de buraco)
    for a in c.execute("SELECT * FROM anime_status WHERE status IN ('OK','OK parcial') OR (status='Revisão' "
                       "AND motivo LIKE 'alguma trilha não começa%') ORDER BY votos DESC"):
        tipo, tid = a["tmdb_tipo"], a["tmdb_id"]
        if (tipo, tid) in EXCLUIR:
            continue
        linhas = c.execute("""SELECT v.*, bv.legenda, bv.nome_arquivo, bv.duracao, b.titulo bloco_titulo, b.cabecalho_texto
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
            # TODOS os vídeos do filme (não só o que o juntar escolheu): se o escolhido for de outro filme (Zootopia
            # era "Better Man"), testa o próximo — matt, 13/12: "não perder coisas básicas como Toy Story dublado"
            escolhidos = {(r["chat_id"], r["msg_id"]) for r in linhas}
            linhas = c.execute("""SELECT m.tmdb_tipo, m.tmdb_id, 0 temporada, m.audio, 1 episodio, m.fonte, m.chat_id,
                m.msg_id, m.doc_id, m.altura, bv.legenda, bv.nome_arquivo, bv.duracao, b.titulo bloco_titulo,
                b.cabecalho_texto
                FROM video_mapa m
                JOIN bloco_videos bv ON bv.bloco_id=m.bloco_id AND bv.msg_id=m.msg_id
                JOIN blocos b ON b.id=m.bloco_id
                WHERE m.tmdb_tipo='movie' AND m.tmdb_id=? AND m.audio IN ('dublado','legendado')
                GROUP BY m.chat_id, m.msg_id""", (tid,)).fetchall()
            linhas.sort(key=lambda r: ((r["chat_id"], r["msg_id"]) not in escolhidos, -(r["altura"] or 0)))
            trilhas = {}
            # vídeo de verdade: nada de trailer, tutorial de 19 s (Toy Story 5) nem metade do filme; CAM (gravação de
            # cinema) só se não houver outro vídeo daquele áudio
            rt = (d.get("runtime") or 0) * 60
            linhas = [r for r in linhas if not ((0 < (r["duracao"] or 0) < 60) or (rt and 0 < (r["duracao"] or 0) < 0.5 * rt)
                                                or (rt and (r["duracao"] or 0) > 2 * rt + 1200)
                                                or (r["audio"] == "dublado" and RE_PORTUGAL.search(
                                                    f"{r['nome_arquivo'] or ''} {r['legenda'] or ''}"))
                                                or RE_TRAILER.search(f"{r['nome_arquivo'] or ''} {r['legenda'] or ''}"))]
            linhas.sort(key=lambda r: bool(RE_CAM.search(r["nome_arquivo"] or "")))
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
            ruins = {au: episodios_ruins(linhas, temps, au) for au in ("dublado", "legendado")}
            linhas = list(linhas) + extras_da_busca(tid, linhas, ruins)     # buracos preenchidos pela busca global
            for t, total in sorted(temps.items()):
                for audio in ("dublado", "legendado"):
                    if audio in parou:
                        continue                                  # nada depois de um buraco (matt, 12/12)
                    por_ep = {r["episodio"]: r for r in linhas if r["audio"] == audio and r["temporada"] == t
                              and (t, r["episodio"]) not in ruins[audio]}  # não confere = buraco (corta dali)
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
    saida += planos_da_fonte(c, {p["tid"] for p in saida if p["tipo"] == "tv"})
    return agrupar_colecoes(saida)


def contagem(durs, meio):
    """Episódios contando o duplo como dois (dos dois lados: o especial de 28 min de Bluey é comprido no TMDB também)."""
    return sum(round(x / meio) if x >= 1.7 * meio else 1 for x in durs)


def temporada_inteira(tid, t, total, eps):
    """A temporada da fonte cobre a do TMDB? Mesmo número de episódios (ou mais), ou os minutos batem (1 vídeo = 2 ou 3 do TMDB)."""
    if len(eps) >= total:
        return True
    mins = [x.get("runtime") or 0 for x in tmdb_util.tmdb(f"/tv/{tid}/season/{t}").get("episodes") or []]
    if not mins or mins.count(0) > 0.2 * len(mins):
        return False
    durs = sorted(e["duracao"] or 0 for e in eps)
    if not durs or not durs[0]:
        return False
    meio = durs[len(durs) // 2]
    tmdb_ep = 60 * sorted(mins)[len(mins) // 2]
    if meio < 1.5 * tmdb_ep:                          # 1 vídeo = 1 episódio: só falta se não houver episódio duplo no lugar
        return contagem(durs, meio) >= contagem([60 * m for m in mins], tmdb_ep)
    return 0.85 * 60 * sum(mins) <= sum(durs) <= 1.5 * 60 * sum(mins)


def serie_inteira(tid, temps, lista):
    """A soma da série toda bate, mesmo com as temporadas cortadas em outro lugar (Meninas Superpoderosas: 78 vídeos de 22 min)."""
    mins = [x.get("runtime") or 0 for t in temps for x in tmdb_util.tmdb(f"/tv/{tid}/season/{t}").get("episodes") or []]
    durs = sorted(e["duracao"] or 0 for e in lista)
    if not durs[0]:
        return False
    if not mins or mins.count(0) > 0.2 * len(mins):          # TMDB sem duração: 53 vídeos de 22 min = 163 desenhos (3 por vídeo)
        r = len(mins) / len(lista)
        return round(r) in (2, 3) and round(r) * 0.97 <= r <= round(r) * 1.03 and durs[len(durs) // 2] >= 18 * 60
    meio, tmdb_ep = durs[len(durs) // 2], 60 * sorted(mins)[len(mins) // 2]
    if meio < 1.5 * tmdb_ep:
        return contagem(durs, meio) >= contagem([60 * m for m in mins], tmdb_ep)
    return 0.93 * 60 * sum(mins) <= sum(durs) <= 1.25 * 60 * sum(mins)


def planos_da_fonte(c, tem):
    """23/12: série completa na fonte, mas dividida de outro jeito que o TMDB. Vai com a numeração da fonte (status "fonte": o
    publicador não põe o título do TMDB no episódio). Só um lançamento inteiro: todas as temporadas, sem buraco, áudio certo."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='lancamento'").fetchone():
        return []
    saida, recusa = [], []
    grupos = {}
    for r in c.execute("SELECT * FROM lancamento WHERE audio IN ('dublado','legendado')"):
        if r["tmdb_id"] not in tem and ("tv", r["tmdb_id"]) not in EXCLUIR:
            grupos.setdefault(r["tmdb_id"], {}).setdefault((r["familia"], r["audio"]), {}).setdefault(
                (r["temporada"], r["episodio"]), []).append(r)
    for tid, fams in grupos.items():
        d = identificar.detalhes("tv", tid)
        if not e_animacao(d):
            continue
        temps = {t: n for t, n in alvo_temporadas(d, identificar.temporadas_tmdb(d)).items() if t >= 1 and n}
        if not temps or d.get("next_episode_to_air"):
            continue                                              # em lançamento: a numeração tem de ser a do TMDB
        bons = []
        for (fam, audio), eps in fams.items():
            por_t = {}
            for (t, e), rs in eps.items():
                durs = [r["duracao"] for r in rs if r["duracao"]]
                if durs and max(durs) > 1.3 * min(durs):          # mesmo rótulo com vídeos diferentes: não dá para confiar
                    por_t = None
                    break
                por_t.setdefault(t, {})[e] = max(rs, key=lambda r: (r["streaming"] or 0, r["fonte"] == "hospicio",
                                                                    r["altura"] or 0, r["tamanho"] or 0))
            if not por_t or sorted(por_t) != list(range(1, len(por_t) + 1)):
                continue
            if any(sorted(es) != list(range(1, len(es) + 1)) for es in por_t.values()):
                continue
            lista = [por_t[t][e] for t in sorted(por_t) for e in sorted(por_t[t])]
            tam = [(r["duracao"], r["tamanho"]) for r in lista if r["tamanho"]]
            if len(set(tam)) < len(tam) or len({r["doc_id"] for r in lista}) < len(lista):
                continue                                          # o mesmo vídeo em dois episódios
            total = sum(temps.values())
            if len(por_t) == 1 and len(temps) > 1 and len(lista) == total:
                # numerada direto e com o mesmo total (She-Ra: 1..93 = 65+28): vai com as temporadas do TMDB
                lugar = [(t, n) for t in sorted(temps) for n in range(1, temps[t] + 1)]
                lista = [{**dict(r), "temporada": t, "episodio": n} for r, (t, n) in zip(lista, lugar)]
                por_t = {t: {r["episodio"]: r for r in lista if r["temporada"] == t} for t in temps}
            if len(lista) > (1.31 if fam.startswith("#corrida") else 1.5) * total:
                continue                                          # homônimo (Castle, 173 episódios com atores)
            if len(lista) != sum(temps.values()) and not all(
                    temporada_inteira(tid, t, n, list(por_t.get(t, {}).values())) for t, n in temps.items()) and not serie_inteira(tid, temps, lista):
                recusa.append((d.get("name"), audio, {t: len(x) for t, x in por_t.items()}, temps))
                continue
            bons.append((audio, len(lista), sum(r["altura"] or 0 for r in lista), lista))
        if not bons:
            continue
        eps = []
        for audio in ("dublado", "legendado"):
            op = [b for b in bons if b[0] == audio]
            if op and (not eps or max(op, key=lambda b: b[1:3])[1] == len(eps)):
                eps += max(op, key=lambda b: b[1:3])[3]
        saida.append({"tipo": "tv", "tid": tid, "nome": d.get("name"), "votos": d.get("vote_count") or 0, "colecao": None,
                      "data": "", "original": d.get("original_name"), "ano": (d.get("first_air_date") or "")[:4], "eps": eps,
                      "modo": "OK" if all({e["episodio"] for e in eps if e["temporada"] == t} == set(range(1, temps.get(t, 0) + 1))
                                          for t in {e["temporada"] for e in eps} | set(temps)) else "fonte", "temps": temps})
    print(f"Modo fonte: {len(saida)} séries: " + "; ".join(f"{p['nome']} {len(p['eps'])}" for p in sorted(saida, key=lambda p: -p["votos"])))
    print("Modo fonte recusadas (falta episódio):", sorted(recusa, key=str)[:60])
    return saida


def agrupar_colecoes(ps):
    """Filmes da mesma coleção do TMDB ficam no MESMO canal (matt, 12/12: economiza canais).
    Vira um título tipo 'colecao' (id da coleção); cada filme entra com temporada = data de lançamento (AAAAMMDD,
    para a ordem) e episodio = id do filme no TMDB. Foto e sinopse saem do primeiro lançado (legendas.py)."""
    grupos, saida = {}, []
    # já publicado não muda de forma (23/12: Uma Aventura Lego tem canal próprio; virar coleção faria um 2º canal com ele)
    com_canal = {(c["tmdb_tipo"], c["tmdb_id"]) for c in supa.select("canal", "canal_id=not.is.null", colunas="tmdb_tipo,tmdb_id")}
    for p in ps:
        if p["tipo"] == "movie" and p.get("colecao") and ("movie", p["tid"]) not in com_canal:
            grupos.setdefault(p["colecao"]["id"], []).append(p)
        else:
            saida.append(p)
    for cid, filmes in grupos.items():
        if len(filmes) == 1 and ("colecao", cid) not in com_canal:                  # só um filme da coleção: canal normal com o nome do filme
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


SEM_TITULO = json.loads(Path(__file__).with_name("sem_titulo.json").read_text(encoding="utf-8")) \
    if Path(__file__).with_name("sem_titulo.json").exists() else {}


def modo(p):
    """"fonte" = numeração da fonte; "sem_titulo:1,2" = nessas temporadas a fonte tem outra ordem que o TMDB, então a legenda
    vai sem o título do episódio (lista feita por revisao_2312/titulos_ep.py); "OK" = normal."""
    if p.get("modo") == "fonte":
        return "fonte"
    ts = SEM_TITULO.get(str(p["tid"])) if p["tipo"] == "tv" else None
    return "sem_titulo:" + ",".join(map(str, ts)) if ts else "OK"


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
                           "ano": p["ano"], "votos": p["votos"], "status": modo(p)} for p in ps], "tmdb_tipo,tmdb_id")
    supa.upsert("episodio_plano", [{"tmdb_tipo": p["tipo"], "tmdb_id": p["tid"], "temporada": e["temporada"],
                                    "audio": e["audio"], "episodio": e["episodio"], "fonte": e["fonte"],
                                    "chat_id": e["chat_id"], "msg_id": e["msg_id"], "doc_id": e["doc_id"],
                                    "legenda_original": (e["legenda"] or "")[:1000],
                                    "audio_conferir": (e["chat_id"], e["msg_id"]) in CONFERIR}
                                   for p in ps for e in p["eps"]], "tmdb_tipo,tmdb_id,temporada,audio,episodio")
    ja = {(f["tmdb_tipo"], f["tmdb_id"]) for f in supa.select("fila", colunas="tmdb_tipo,tmdb_id", limite=100000)}
    novos = [{"tmdb_tipo": p["tipo"], "tmdb_id": p["tid"], "prioridade": p["votos"]} for p in ps if (p["tipo"], p["tid"]) not in ja]
    if novos:
        supa.upsert("fila", novos, "tmdb_tipo,tmdb_id")
    print(f"Gravado. Fila: {len(novos)} novos.")
    limpar(ps)


def limpar(ps):
    """Tira do Supabase o que saiu do plano (correções da Fase 0). (O que vem da busca também sai do planos(), então entra na conta.)
    Episódio já enviado que saiu do plano é apagado do canal pelo publicador (reconciliar)."""
    plano = {(p["tipo"], p["tid"], e["temporada"], e["audio"], e["episodio"]) for p in ps for e in p["eps"]}
    titulos = {(p["tipo"], p["tid"]) for p in ps}
    sobra, tirar = set(), []
    for r in supa.select("episodio_plano", colunas="tmdb_tipo,tmdb_id,temporada,audio,episodio,fonte"):
        k = (r["tmdb_tipo"], r["tmdb_id"])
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
