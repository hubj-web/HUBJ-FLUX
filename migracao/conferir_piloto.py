# -*- coding: utf-8 -*-
"""Conferência dos NÚMEROS de negócio, calculados pelo próprio código do app (as mesmas contas que a tela faz).

  Gerar o relatório de um banco (só leitura):
      set DATABASE_URL_CONFERIR=<string de conexão>        (o nome da variável é --url-env)
      python migracao\\conferir_piloto.py --orgs 1 --saida origem.json
  Comparar origem × destino (divergência = para; nada é ajustado):
      python migracao\\conferir_piloto.py --comparar origem.json destino.json
  O relatório só tem totais por mês/conta/cartão. Nenhuma descrição de lançamento sai dele, exceto os 'pendentes em Outros'
  (nome do estabelecimento e total), que o aceite pede.
"""
import argparse
import datetime
import json
import os
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ACEITE = [  # (rótulo, caminho no relatório, esperado) — do ticket de produção; só informativo, a regra de ouro é origem == destino
    ("total em contas", ("total_contas",), 147961.69),
    ("dezembro/2026 receitas", ("meses", "2026-12", "receitas"), 24637.09),
    ("dezembro/2026 despesas", ("meses", "2026-12", "despesas"), 5321.15),
    ("janeiro/2027 fatura: família", ("divisao", "2027-01", "familia"), 13145.25),
    ("janeiro/2027 fatura: HUB-J a reembolsar", ("divisao", "2027-01", "empresa"), 1583.74),
    ("janeiro/2027 fatura: total", ("divisao", "2027-01", "total"), 14728.99),
    ("painel: utilizado", ("cartoes_soma", "utilizado"), 30344.49),
    ("painel: disponível", ("cartoes_soma", "disponivel"), 16255.51),
    ("painel: futuras", ("cartoes_soma", "futuras"), 15615.50),
    ("fixos fev/2027", ("fixos", "2027-02"), 9490.10),
    ("fixos mar/2027", ("fixos", "2027-03"), 8770.10),
    ("fixos abr/2027", ("fixos", "2027-04"), 8770.10),
    ("teto fev/2027", ("tetos", "2027-02"), 2800.00),
    ("teto mar/2027", ("tetos", "2027-03"), 4000.00),
    ("teto abr/2027", ("tetos", "2027-04"), 4700.00),
]


def _r(v):
    return round(float(v or 0), 2)


def gerar(args):
    url = os.environ.get(args.url_env)
    if not url:
        print(f"⛔ A variável {args.url_env} não está definida neste CMD.")
        return 2
    os.environ["DATABASE_URL"] = url
    for k, v in {"GOOGLE_CLIENT_ID": "x", "GOOGLE_CLIENT_SECRET": "x", "SESSION_SECRET_KEY": "conferencia", "SUPER_ADMIN_EMAIL": "x@x.com", "CRON_SECRET": "x"}.items():
        os.environ.setdefault(k, v)
    os.environ["AMBIENTE"] = "dev"
    sys.path.insert(0, RAIZ)
    import db
    import cartao_fatura_db as cfd
    import lote_db
    import planejamento_mensal as pm
    from cartao_analise import somar_meses
    from app import create_app

    app = create_app()
    orgs = [int(x) for x in args.orgs.split(",")]
    mes_base = args.mes_base or datetime.date.today().strftime("%Y-%m")
    out = {"orgs": orgs, "gerado_em_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "mes_base": mes_base,
           "total_contas": 0.0, "contas": {}, "meses": {}, "divisao": {}, "acerto": {}, "cartoes": {}, "cartoes_soma": {"utilizado": 0.0, "disponivel": 0.0, "futuras": 0.0},
           "fixos": {}, "tetos": {}, "pendentes_outros": {}, "contagens": {}}
    with app.app_context():
        # SOMENTE LEITURA: nada abaixo grava. (as telas do app também só leem)
        for org in orgs:
            nome = db.query_one("SELECT nome FROM organizacoes WHERE id = %s", (org,))["nome"]
            for c in db.listar_contas_bancarias(org, apenas_ativas=True):
                s = _r(db.saldo_atual_conta(c["id"], org))
                out["contas"][f"{org}:{c['nome']}"] = s
                out["total_contas"] = _r(out["total_contas"] + s)
            meses = {r["m"] for r in db.query_all("SELECT DISTINCT to_char(data, 'YYYY-MM') AS m FROM lancamentos WHERE organizacao_id = %s", (org,))}
            meses |= {r["m"] for r in db.query_all("SELECT DISTINCT f.mes_referencia AS m FROM faturas f JOIN cartoes c ON c.id = f.cartao_id WHERE c.organizacao_id = %s", (org,))}
            for m in sorted(x for x in meses if x):
                t = db.totais_mes(org, m)
                out["meses"][m] = {k: _r(t[k]) for k in ("receitas", "despesas", "saldo", "cartao")} if m not in out["meses"] else out["meses"][m]
                out["meses"][m]["gasto_familia_categorias"] = _r(sum(db.realizado_por_categoria_mes(org, m, True).values()))
                d = lote_db.divisao_fatura(org, m)
                if d["total"] or d["n_empresa"]:
                    out["divisao"][m] = {k: _r(d[k]) for k in ("familia", "empresa", "total")}
            for m, v in lote_db.a_reembolsar_por_mes(org).items():
                out["acerto"][m] = _r(v)
            out["acerto"]["itens"] = len(db.acerto_itens(org))
            for cid, det in cfd.limite_detalhe(org).items():
                lim = _r((db.query_one("SELECT limite_total FROM cartoes WHERE id = %s", (cid,)) or {}).get("limite_total"))
                out["cartoes"][f"{org}:{cid}"] = {"limite": lim, "utilizado": _r(det["utilizado"]), "disponivel": _r(lim - det["utilizado"]),
                                                  "total_abertas": _r(det["total_abertas"]), "total_futuras": _r(det["total_futuras"])}
            fixos = [g for g in db.listar_gastos_fixos(org) if g.get("ativo", True) and not g.get("em_folha")]
            for i in range(0, 14):
                m = somar_meses(mes_base, i)
                out["fixos"][m] = _r(out["fixos"].get(m, 0) + sum(float(g["valor"]) for g in fixos if pm.ocorre_no_mes(g, m)))
            for r in db.query_all("SELECT mes_referencia, SUM(valor_limite) AS v FROM planejamentos WHERE organizacao_id = %s GROUP BY 1", (org,)):
                out["tetos"][r["mes_referencia"]] = _r(out["tetos"].get(r["mes_referencia"], 0) + float(r["v"] or 0))
            for r in db.query_all("""SELECT lc.descricao, SUM(CASE WHEN lc.sinal = 'D' THEN lc.valor ELSE -lc.valor END) AS v FROM lancamentos_cartao lc
                                      JOIN faturas f ON f.id = lc.fatura_id JOIN cartoes c ON c.id = f.cartao_id JOIN categorias k ON k.id = lc.categoria_id
                                      WHERE c.organizacao_id = %s AND k.nome = 'Outros' AND lc.destino_empresa_id IS NULL GROUP BY 1 ORDER BY 1""", (org,)):
                out["pendentes_outros"][r["descricao"]] = _r(r["v"])
            for tab in ("lancamentos", "lancamentos_cartao_x", "gastos_fixos", "cartoes", "contas_bancarias", "categorias", "pessoas", "empresas", "regras_fornecedor", "planejamentos", "usuarios", "acessos"):
                if tab == "lancamentos_cartao_x":
                    n = db.query_one("SELECT count(*) AS n FROM lancamentos_cartao lc JOIN faturas f ON f.id = lc.fatura_id JOIN cartoes c ON c.id = f.cartao_id WHERE c.organizacao_id = %s", (org,))["n"]
                    tab = "lancamentos_cartao"
                else:
                    n = db.query_one(f"SELECT count(*) AS n FROM {tab} WHERE organizacao_id = %s", (org,))["n"]
                out["contagens"][f"{org}:{tab}"] = n
        for v in out["cartoes"].values():
            out["cartoes_soma"]["utilizado"] = _r(out["cartoes_soma"]["utilizado"] + v.get("utilizado", 0))
            out["cartoes_soma"]["disponivel"] = _r(out["cartoes_soma"]["disponivel"] + v.get("disponivel", 0))
            out["cartoes_soma"]["futuras"] = _r(out["cartoes_soma"]["futuras"] + v.get("total_futuras", 0))
    with open(args.saida, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"Relatório gravado em {args.saida}: contas {len(out['contas'])}, meses {len(out['meses'])}, cartões {len(out['cartoes'])}.")
    print(f"total em contas: R$ {out['total_contas']:,.2f}")
    return 0


def _achatar(d, pref=""):
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            out.update(_achatar(v, f"{pref}{k}/"))
    else:
        out[pref.rstrip("/")] = d
    return out


def _pega(d, caminho):
    for k in caminho:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def comparar(args):
    a, b = (json.load(open(p, encoding="utf-8")) for p in args.comparar)
    for r in (a, b):
        r.pop("gerado_em_utc", None)
    fa, fb = _achatar(a), _achatar(b)
    dif = [(k, fa.get(k), fb.get(k)) for k in sorted(set(fa) | set(fb)) if fa.get(k) != fb.get(k)]
    print(f"Números comparados: {len(set(fa) | set(fb))}.")
    if dif:
        print(f"⛔ {len(dif)} DIVERGÊNCIA(S) origem × destino (nada foi ajustado):")
        for k, x, y in dif:
            print(f"   {k}: origem {x}  x  destino {y}")
    else:
        print("✅ TODOS os números são idênticos: origem × destino.")
    print("\nAceite do ticket (informativo; vale o que a ORIGEM mostra hoje):")
    for rot, cam, esp in ACEITE:
        va, vb = _pega(a, cam), _pega(b, cam)
        ok = lambda v: "n/d" if v is None else ("✓" if abs(float(v) - esp) < 0.005 else f"≠ ({v})")
        print(f"   {rot:42} esperado {esp:>12,.2f}   origem {ok(va):>10}   destino {ok(vb):>10}")
    return 1 if dif else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--orgs", default="")
    ap.add_argument("--url-env", default="DATABASE_URL_CONFERIR")
    ap.add_argument("--saida", default="")
    ap.add_argument("--mes-base", default="")
    ap.add_argument("--comparar", nargs=2, metavar=("ORIGEM_JSON", "DESTINO_JSON"))
    a = ap.parse_args(argv)
    if a.comparar:
        return comparar(a)
    if not a.orgs or not a.saida:
        ap.error("informe --orgs e --saida (ou use --comparar)")
    return gerar(a)


if __name__ == "__main__":
    sys.exit(main())
