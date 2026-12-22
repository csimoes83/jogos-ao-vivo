#!/usr/bin/env python3
"""Descobre, todos os dias, os jogos novos do site e liga-os ao Flashscore, para o operador (live.py) os vigiar.

Como funciona:
  1. pede ao site os jogos dos próximos dias PELA DATA (seja qual for a jornada: apanha os jogos em atraso) e fica só com os
     das competições seguidas;
  2. os que já estão em matches.json e mudaram de dia ou de hora no site ficam com a hora nova (jogos adiados);
  3. os que ainda não estão são cruzados com o feed do Flashscore (mesma hora e equipas) e entram com o id do Flashscore.
Nunca cria jogos no site e nunca liga quando há dúvida (hora diferente, equipas que não batem ou mais de um candidato).
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live  # noqa: E402  (reutiliza o feed, o casamento por equipas e o cliente do site)

# competições principais do site (menu): Portugal, Espanha, Itália, Brasil, Europa e seleções
COMPETICOES = [26, 45, 43, 40, 1, 3, 27, 46, 44, 41, 2, 48,        # Portugal masculino e feminino
               33, 15, 37, 32, 16, 38,                              # Espanha
               34, 18, 39, 20, 21, 19,                              # Itália
               28, 35,                                              # Brasil
               57, 76, 30,                                          # Champions, Finalíssima, Masters Futsal Cup
               6, 74, 72, 4, 5, 70, 71, 58, 14]                     # Mundial, Europeu, Copa América
SO_UEFA = {2853}   # UEFA Futsal Champions League - Eliminatórias: operador nativo da UEFA (uefa/uefa_op.py)


def jogos_por_data(mcp, hoje, dias):
    """Todos os jogos do site entre ontem e daqui a `dias` dias, de todas as competições (o list_matches vem às páginas)."""
    out, page = [], 1
    while True:
        r = mcp.call("list_matches", {"date_from": str(hoje - dt.timedelta(days=1)), "date_to": str(hoje + dt.timedelta(days=dias)),
                                      "order": "asc", "per_page": 100, "page": page})
        out += r["matches"]
        if not r["matches"] or len(out) >= r["total"]:
            return out
        page += 1


def competicoes_seguidas(mcp, comps):
    """Das competições `comps` dos jogos, as que pertencem a COMPETICOES. Deixa de fora os escalões de formação, onde há equipas
    com o mesmo nome das seniores a jogar à mesma hora (ligá-las ao Flashscore punha o resultado no jogo errado)."""
    out = set()
    comps = sorted(comps)
    for i in range(0, len(comps), 50):
        elos = mcp.rows("edition_competition", {"competition_id": comps[i:i + 50]}, ["competition_id", "main_competition_season_id"])
        edicoes = sorted({e["main_competition_season_id"] for e in elos})
        if not edicoes:
            continue
        principal = {e["id"]: e["main_competition_id"] for e in mcp.rows("edition", {"id": edicoes}, ["id", "main_competition_id"])}
        out |= {e["competition_id"] for e in elos if principal.get(e["main_competition_season_id"]) in COMPETICOES}
    return out


def atualizar(doc, jogos, feed, agora, dias):
    """Mexe em doc["matches"]: acrescenta os jogos novos que ligam ao Flashscore e acerta a hora dos que foram remarcados.
    jogos: linhas do list_matches, já só das competições seguidas. Devolve (ids acrescentados, ids remarcados)."""
    conhecidos = {m["id"]: m for m in doc["matches"]}
    novos, mudados = [], []
    for r in jogos:
        ko = live.site_ko(r)
        if not (agora - dt.timedelta(hours=6) <= ko <= agora + dt.timedelta(days=dias + 1)):
            continue
        s = {"id": r["id"], "ko_utc": ko, "home": r["home"], "away": r["away"], "comp": r["competition_id"],
             "ko_lisboa": ko.astimezone(live.LISBON).strftime("%Y-%m-%dT%H:%M")}
        m = conhecidos.get(r["id"])
        if m is None and r["competition_id"] in SO_UEFA:   # Champions (eliminatórias): só entram à mão em matches.json com o campo «uefa»; o Flashscore nunca lhes mexe
            print(f"SALTADO  {r['id']}: competição {r['competition_id']} é seguida só pela UEFA (ver matches.json)")
        elif m is None:
            novos.append(s)
        elif m["ko"] != s["ko_lisboa"] and not m.get("uefa"):
            mudados.append(s)

    ligados, ambiguos = live.casar_feed_com_site(feed, novos + mudados)
    for s in mudados:
        m = conhecidos[s["id"]]
        fs = ligados.get(s["id"], m.get("fs"))
        print(f"REMARCADO  {s['id']} {s['home']}–{s['away']}: {m['ko']} -> {s['ko_lisboa']}"
              + (f" (Flashscore {m.get('fs')} -> {fs})" if fs != m.get("fs") else ""))
        m["ko"] = s["ko_lisboa"]
        if fs:
            m["fs"] = fs

    adicionados = []
    for s in sorted(novos, key=lambda x: x["ko_utc"]):
        nome = f"{s['id']} {s['home']}–{s['away']} ({s['ko_lisboa']})"
        if s["id"] in ligados:
            e = feed[ligados[s["id"]]]
            print(f"LIGADO  {nome}  <->  Flashscore: {e['home']} – {e['away']} [{e['torneio']}]")
            doc["matches"].append({"id": s["id"], "ko": s["ko_lisboa"], "home": s["home"], "away": s["away"],
                                   "comp": s["comp"], "fs": ligados[s["id"]]})
            adicionados.append(s["id"])
        else:
            print(f"SEM LIGAÇÃO  {nome}: o Flashscore não tem este jogo à mesma hora com estas equipas (fica por vigiar)")
    if ambiguos:
        print(f"::warning::{len(ambiguos)} jogo(s) do Flashscore com mais de um candidato no site: não liguei ({', '.join(ambiguos)})")
    return adicionados, [s["id"] for s in mudados]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dias", type=int, default=3, help="quantos dias à frente")
    ap.add_argument("--dry", action="store_true", help="só mostra, não grava matches.json")
    ap.add_argument("--selftest", action="store_true", help="testes sem rede")
    args = ap.parse_args()
    if args.selftest:
        return selftest()

    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "matches.json")
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    agora = live.NOW_FN()
    hoje = agora.astimezone(live.LISBON).date()

    token = os.environ.get("NFP_MCP_TOKEN", "").strip()
    if not token:
        print("::error::falta o segredo NFP_MCP_TOKEN")
        return 1
    mcp = live.Mcp(token, apply=False)

    # 1. jogos do site nos próximos dias, só das competições seguidas
    try:
        todos = jogos_por_data(mcp, hoje, args.dias)
        seguidas = competicoes_seguidas(mcp, {r["competition_id"] for r in todos})
    except live.McpError as e:
        print(f"::error::não consegui ler os jogos do site: {e}")
        return 1
    jogos = [r for r in todos if r["competition_id"] in seguidas]
    print(f"{len(todos)} jogos do site entre ontem e daqui a {args.dias} dias; {len(jogos)} de competições seguidas")

    # 2. feed do Flashscore dos mesmos dias
    feed = {}
    for d in range(-1, args.dias + 2):
        try:
            feed.update(live.parse_feed(live.http_get(live.FS_FEED.format(d=d), live.FS_HEADERS)))
        except RuntimeError as e:
            print(f"::warning::feed do Flashscore (dia {d}): {e}")

    # 3. acrescentar os novos e acertar a hora dos remarcados
    adicionados, remarcados = atualizar(doc, jogos, feed, agora, args.dias)
    if (adicionados or remarcados) and not args.dry:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write("\n")
    resumo = f"+{len(adicionados)}" + (f", {len(remarcados)} remarcado(s)" if remarcados else "")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"mudou={'true' if (adicionados or remarcados) and not args.dry else 'false'}\nresumo={resumo}\n")
    print(f"matches.json: {resumo}{' (ensaio: nada gravado)' if args.dry else ''}")
    return 0


def selftest():
    """Sem rede: jogos em atraso, formação de fora, remarcados, UEFA intocada e listas com mais de uma página."""
    falhas = []

    def check(nome, got, want):
        ok = got == want
        print(f"{'ok ' if ok else 'ERRO'} {nome}" + ("" if ok else f": {got!r} != {want!r}"))
        if not ok:
            falhas.append(nome)

    def linha(i, date, comp, home, away):
        return {"id": i, "date": date, "competition_id": comp, "home": home, "away": away}

    def fs(ko, home, away):
        return {"ko": dt.datetime.fromisoformat(ko).replace(tzinfo=live.LISBON).astimezone(dt.timezone.utc),
                "home": home, "away": away, "torneio": "T"}

    class Falso:
        linhas = ([linha(63448, "2026-12-22 19:45:00", 2758, "Noia Portus Apostoli", "FC Barcelona"),   # jornada 4, em atraso
                   linha(1, "2026-12-23 17:00:00", 1213, "SL Benfica", "SC Braga"),
                   linha(2, "2026-12-23 17:00:00", 1924, "SL Benfica", "SC Braga"),                     # sub-19 à mesma hora
                   linha(3, "2026-12-23 21:00:00", 1213, "Leões de Porto Salvo", "Sporting CP"),        # remarcado
                   linha(4, "2026-12-23 20:00:00", 2853, "Kairat Almaty", "Sporting CP")]               # só pela UEFA
                  + [linha(100 + i, "2026-12-24 10:00:00", 9999, "X", "Y") for i in range(150)])

        def call(self, name, a):
            assert name == "list_matches" and (a["date_from"], a["date_to"]) == ("2026-12-21", "2026-12-25"), a
            i = (a["page"] - 1) * a["per_page"]
            return {"total": len(self.linhas), "matches": self.linhas[i:i + a["per_page"]]}

        def rows(self, resource, where, columns=None, limit=100, offset=0):
            if resource == "edition_competition":
                elos = {2758: 604, 1213: 267, 1924: 509, 2853: 700}
                return [{"competition_id": c, "main_competition_season_id": elos[c]} for c in where["competition_id"] if c in elos]
            return [{"id": i, "main_competition_id": {604: 33, 267: 26, 509: 11, 700: 57}[i]} for i in where["id"]]

    mcp, agora = Falso(), dt.datetime(2026, 12, 22, 5, 17, tzinfo=dt.timezone.utc)
    todos = jogos_por_data(mcp, agora.date(), 3)
    check("lê todas as páginas", len(todos), 155)
    seguidas = competicoes_seguidas(mcp, {r["competition_id"] for r in todos})
    check("só as competições seguidas (sem sub-19)", seguidas, {2758, 1213, 2853})
    jogos = [r for r in todos if r["competition_id"] in seguidas]
    feed = {"aaa": fs("2026-12-22T19:45", "Noia", "Barcelona"), "bbb": fs("2026-12-23T17:00", "Benfica", "Braga"),
            "ccc": fs("2026-12-23T21:00", "Porto Salvo", "Sporting"), "ddd": fs("2026-12-23T20:00", "Kairat", "Sporting")}
    doc = {"matches": [{"id": 3, "ko": "2026-12-05T18:00", "home": "Leões de Porto Salvo", "away": "Sporting CP", "comp": 1213,
                        "fs": "velho", "sem_golos_fs": True}]}
    check("acrescenta o atrasado e o normal; acerta o remarcado", atualizar(doc, jogos, feed, agora, 3), ([63448, 1], [3]))
    check("entrada do jogo em atraso", doc["matches"][1], {"id": 63448, "ko": "2026-12-22T19:45", "home": "Noia Portus Apostoli",
                                                          "away": "FC Barcelona", "comp": 2758, "fs": "aaa"})
    check("remarcado: hora e ligação novas, resto igual", doc["matches"][0], {"id": 3, "ko": "2026-12-23T21:00", "home": "Leões de Porto Salvo",
                                                                            "away": "Sporting CP", "comp": 1213, "fs": "ccc", "sem_golos_fs": True})
    check("segunda passagem não muda nada", atualizar(doc, jogos, feed, agora, 3), ([], []))
    doc["matches"][0]["ko"] = "2026-12-05T18:00"
    atualizar(doc, jogos, {}, agora, 3)
    check("remarcado sem jogo no feed: guarda a ligação que tinha", (doc["matches"][0]["ko"], doc["matches"][0]["fs"]), ("2026-12-23T21:00", "ccc"))
    doc = {"matches": [{"id": 4, "ko": "2026-12-01T20:00", "uefa": 1}]}
    atualizar(doc, [j for j in jogos if j["id"] == 4], feed, agora, 3)
    check("jogos da UEFA ficam como estão", doc["matches"], [{"id": 4, "ko": "2026-12-01T20:00", "uefa": 1}])
    print("TUDO OK" if not falhas else f"{len(falhas)} FALHA(S)")
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
