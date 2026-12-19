# -*- coding: utf-8 -*-
"""Categorizar em lote (Ticket 5): várias compras do cartão e lançamentos do Extrato de uma vez, com prévia que vira trava.
Muda só categoria e “para quem” (Família ou empresa, ex.: HUB-J a reembolsar). Memória por estabelecimento só vale nas próximas
importações e só como sugestão."""
from flask import Blueprint, render_template, request, redirect, url_for, flash, g

import db
import lote_db as ld
from auth import login_required, requer_organizacao

lote_bp = Blueprint("lote", __name__)


def _brl(v):
    return "R$ " + f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _org():
    return g.usuario_atual["organizacao_id"]


def _empresas(org):
    return db.listar_empresas(org) if db.modulo_empresa_ativo(org) else []


def _lido():
    f = request.form
    origem = f.get("origem") if f.get("origem") in ld.ORIGENS else "cartao"
    return {"origem": origem, "mes": f.get("mes") or "", "filtro": f.get("filtro") or "todas", "q": (f.get("q") or "").strip(),
            "itens": f.getlist("item"), "cat": f.get("categoria_id") or "", "dest": f.get("destino") or "", "lembrar": f.get("lembrar") == "on"}


def _memoria(org, pl, lembrar):
    """Quais estabelecimentos viram sugestão para as próximas importações. Só há memória se a pessoa marcou e mudou categoria/destino."""
    if not lembrar:
        return []
    return sorted({ld.chave_estab(i["descricao"]) for i in pl["itens"]})


@lote_bp.route("/lote")
@login_required
@requer_organizacao
def lote():
    org = _org()
    origem = request.args.get("origem") if request.args.get("origem") in ld.ORIGENS else "cartao"
    todos_meses = ld.meses(org, origem)
    mes = request.args.get("mes") or (todos_meses[0] if todos_meses else "")
    filtro, q = request.args.get("filtro") or "todas", (request.args.get("q") or "").strip()
    linhas = ld.listar(org, origem, mes, filtro, q) if mes else []
    grupos = {}
    for r in linhas:
        g_ = grupos.setdefault(r["estab"], {"estab": r["estab"], "itens": [], "soma": 0.0})
        g_["itens"].append(r)
        g_["soma"] += float(r["valor_liq"])
    return render_template("lote.html", origem=origem, origens=ld.ORIGENS, meses=todos_meses, mes=mes, filtro=filtro, q=q,
                           grupos=list(grupos.values()), n=len(linhas), soma=sum(float(r["valor_liq"]) for r in linhas),
                           categorias=db.listar_categorias(org), empresas=_empresas(org), brl=_brl,
                           div=ld.divisao_fatura(org, mes) if origem == "cartao" and mes else None)


@lote_bp.route("/lote/previa", methods=["POST"])
@login_required
@requer_organizacao
def previa():
    org = _org()
    d = _lido()
    volta = url_for("lote.lote", origem=d["origem"], mes=d["mes"], filtro=d["filtro"], q=d["q"])
    pl = ld.plano(org, d["itens"], d["cat"], d["dest"])
    if pl.get("erro"):
        flash(pl["erro"], "erro")
        return redirect(volta)
    mem = _memoria(org, pl, d["lembrar"])
    pl["esperado"]["lembrar"] = mem
    nomes = {e["id"]: e["nome"] for e in db.listar_empresas(org, apenas_ativas=False)}
    return render_template("lote_previa.html", pl=pl, d=d, esperado=ld.trava(pl["esperado"]), e=pl["esperado"], mem=mem, nomes=nomes,
                           brl=_brl, volta=volta)


@lote_bp.route("/lote/confirmar", methods=["POST"])
@login_required
@requer_organizacao
def confirmar():
    org = _org()
    d = _lido()
    volta = url_for("lote.lote", origem=d["origem"], mes=d["mes"], filtro=d["filtro"], q=d["q"])
    pl = ld.plano(org, d["itens"], d["cat"], d["dest"])
    if pl.get("erro"):
        flash(pl["erro"], "erro")
        return redirect(volta)
    mem = _memoria(org, pl, d["lembrar"])
    pl["esperado"]["lembrar"] = mem
    visto = request.form.get("esperado") or ""
    if ld.trava(pl["esperado"]) != visto:
        import json
        try:
            antes = json.loads(visto)
        except ValueError:
            antes = {}
        return render_template("lote_divergencia.html", visto=antes, agora=pl["esperado"], brl=_brl, volta=volta), 409
    ok, msg = ld.aplicar(org, pl)
    if not ok:
        flash(msg, "erro")
        return redirect(volta)
    n_regras = _gravar_memoria(org, pl, mem)
    e = pl["esperado"]
    partes = [f"{e['muda']} linha(s) atualizada(s) de {e['n']} marcada(s)."]
    if e["dest"] != "manter" or e["emp_antes"] != e["emp_depois"]:
        partes.append(f"Família {_brl(e['fam_antes'])} → {_brl(e['fam_depois'])}; a reembolsar {_brl(e['emp_antes'])} → {_brl(e['emp_depois'])}.")
    partes.append("Valor, data e parcela não foram tocados.")
    if n_regras:
        partes.append(f"Lembrado para as próximas importações: {n_regras} estabelecimento(s).")
    flash(" ".join(partes), "ok")
    return redirect(volta)


def _gravar_memoria(org, pl, padroes):
    if not padroes:
        return 0
    existentes = {r["padrao"]: r for r in db.listar_regras_fornecedor(org)}
    nova_cat = pl["nova_cat"]["id"] if pl["nova_cat"] else None
    n = 0
    for p in padroes:
        ant = existentes.get(p)
        cat = nova_cat if nova_cat else (ant["categoria_id"] if ant else None)
        if pl["modo_dest"] == "manter":
            define, dest = (bool(ant["define_destino"]), ant["destino_empresa_id"]) if ant else (False, None)
        else:
            define, dest = True, pl["novo_dest"]
        db.criar_regra_fornecedor(org, p, (ant["nome"] if ant else p)[:60], cat, define, dest)
        n += 1
    return n
