# -*- coding: utf-8 -*-
"""Compras detalhadas: itens dos cupons, ligados a um gasto que já existe, e comparação de duas compras.
O cupom NUNCA cria nem altera lançamento, fatura, categoria ou total: é só o detalhe."""
from datetime import date, datetime
from decimal import Decimal

from flask import Blueprint, render_template, request, redirect, url_for, flash, g

import compras_db as cdb
import compras_logica as cl
from auth import login_required, requer_organizacao
import re

compras_bp = Blueprint("compras", __name__, url_prefix="/compras")
MAX_ARQUIVO = 512 * 1024


def limpar_texto(t, n):
    """Só limita e arruma espaços: é o dado da própria pessoa, não vai a nenhuma IA."""
    return re.sub(r"\s+", " ", str(t or "")).strip()[:n]


def _org():
    return g.usuario_atual["organizacao_id"]


def _data(txt):
    try:
        return datetime.strptime((txt or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


@compras_bp.route("/")
@login_required
@requer_organizacao
def index():
    return render_template("compras.html", cupons=cdb.listar_cupons(_org()))


@compras_bp.route("/novo", methods=["GET", "POST"])
@login_required
@requer_organizacao
def novo():
    if request.method == "GET":
        return render_template("compras_novo.html", hoje=date.today().isoformat(), form={})
    org_id = _org()
    est = limpar_texto(request.form.get("estabelecimento"), 120)
    data = _data(request.form.get("data"))
    texto = request.form.get("itens", "")
    arq = request.files.get("planilha")
    origem = "digitado"
    if arq and arq.filename:
        bruto = arq.read(MAX_ARQUIVO + 1)
        if len(bruto) > MAX_ARQUIVO:
            flash("Planilha grande demais (máximo 512 KB).", "erro")
            return render_template("compras_novo.html", hoje=date.today().isoformat(), form=request.form), 400
        try:
            texto = bruto.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = bruto.decode("latin-1")
        origem = "planilha"
    if not est or not data:
        flash("Informe o mercado e a data.", "erro")
        return render_template("compras_novo.html", hoje=date.today().isoformat(), form=request.form), 400
    itens, erros = cl.ler_itens(texto)
    if erros:
        for e in erros[:6]:
            flash(e, "erro")
        return render_template("compras_novo.html", hoje=date.today().isoformat(), form=request.form), 400
    soma = sum((i["total"] for i in itens), Decimal(0))
    total = cl.valor_br(request.form.get("total"))
    total = cl.q2(total) if total is not None and total >= 0 else cl.q2(soma)
    cid = cdb.criar_cupom(org_id, g.usuario_atual["id"], est, data, total, origem, itens)
    flash(f"Cupom salvo com {len(itens)} itens.", "ok")
    return redirect(url_for("compras.ver", cupom_id=cid))


@compras_bp.route("/<int:cupom_id>")
@login_required
@requer_organizacao
def ver(cupom_id):
    org_id = _org()
    cupom = cdb.buscar_cupom(cupom_id, org_id)
    if not cupom:
        flash("Cupom não encontrado.", "erro")
        return redirect(url_for("compras.index"))
    itens = cdb.itens_do_cupom(cupom_id, org_id)
    soma = sum((i["total"] for i in itens), Decimal(0))
    tipo, gasto = cdb.gasto_vinculado(cupom, org_id)
    lanc, cart = ([], []) if gasto else cdb.sugestoes_vinculo(cupom, org_id)
    for i in itens:
        base, rot = cl.medida(i)
        i["preco_base"], i["rotulo"] = (i["total"] / base if base else None), rot
    return render_template("compras_cupom.html", cupom=cupom, itens=itens, soma=soma, tipo=tipo, gasto=gasto, sug_lanc=lanc, sug_cartao=cart,
                           dif_itens=cupom["total"] - soma, dif_gasto=(cupom["total"] - gasto["valor"]) if gasto else None)


@compras_bp.route("/<int:cupom_id>/vincular", methods=["POST"])
@login_required
@requer_organizacao
def vincular(cupom_id):
    org_id = _org()
    if not cdb.buscar_cupom(cupom_id, org_id):
        flash("Cupom não encontrado.", "erro")
        return redirect(url_for("compras.index"))
    alvo = (request.form.get("alvo") or "").split(":")
    if len(alvo) != 2 or not alvo[1].isdigit():
        flash("Escolha o gasto.", "erro")
    else:
        ok, motivo = cdb.vincular(cupom_id, org_id, alvo[0], int(alvo[1]))
        flash("Cupom ligado ao gasto." if ok else motivo, "ok" if ok else "erro")
    return redirect(url_for("compras.ver", cupom_id=cupom_id))


@compras_bp.route("/<int:cupom_id>/desvincular", methods=["POST"])
@login_required
@requer_organizacao
def desvincular(cupom_id):
    cdb.desvincular(cupom_id, _org())
    flash("Vínculo removido. O gasto não foi alterado.", "ok")
    return redirect(url_for("compras.ver", cupom_id=cupom_id))


@compras_bp.route("/<int:cupom_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir(cupom_id):
    cdb.excluir_cupom(cupom_id, _org())
    flash("Cupom excluído. O gasto não foi alterado.", "ok")
    return redirect(url_for("compras.index"))


@compras_bp.route("/comparar")
@login_required
@requer_organizacao
def comparar():
    org_id = _org()
    cupons = cdb.listar_cupons(org_id)
    a, b = request.args.get("a", type=int), request.args.get("b", type=int)
    res = None
    if a and b:
        ca, cb = cdb.buscar_cupom(a, org_id), cdb.buscar_cupom(b, org_id)
        if not ca or not cb or a == b:
            flash("Escolha duas compras diferentes.", "erro")
        else:
            grupos = cdb.mapa_grupos(org_id)
            pares, so_a, so_b = cl.comparar(cdb.itens_do_cupom(a, org_id), cdb.itens_do_cupom(b, org_id), grupos)
            res = {"a": ca, "b": cb, "pares": pares, "so_a": so_a, "so_b": so_b, "grupos": grupos,
                   "dif_total": cb["total"] - ca["total"]}
    return render_template("compras_comparar.html", cupons=cupons, a=a, b=b, res=res)


@compras_bp.route("/grupo", methods=["POST"])
@login_required
@requer_organizacao
def grupo():
    """Lembra que um item é de um tipo de produto (ex.: 'Arroz'), para as próximas comparações. Texto vazio desfaz."""
    org_id = _org()
    ch = cl.chave_item(request.form.get("item"))
    nome = limpar_texto(request.form.get("grupo"), 80)
    if ch:
        cdb.salvar_grupo(org_id, ch, nome)
        flash("Pareamento salvo." if nome else "Pareamento desfeito.", "ok")
    a, b = request.form.get("a", type=int), request.form.get("b", type=int)
    return redirect(url_for("compras.comparar", a=a, b=b) if a and b else url_for("compras.comparar"))
