# -*- coding: utf-8 -*-
"""Lista de compras compartilhada: quem cria planeja, quem vai ao mercado assume a compra e marca item a item.
Preço nunca é exigido. Não cria nem altera lançamento. O cupom (etapa 2) se liga à lista depois."""
import re

from flask import Blueprint, render_template, request, redirect, url_for, flash, g, jsonify, abort

import auditoria
import listas_db as ldb
from auth import login_required, requer_organizacao

listas_bp = Blueprint("listas", __name__, url_prefix="/listas")
ESTADOS = ("pendente", "pego", "nao_encontrado")


def _org():
    return g.usuario_atual["organizacao_id"]


def _txt(t, n):
    return re.sub(r"\s+", " ", str(t or "")).strip()[:n]


def _linhas(texto):
    return [l for l in re.split(r"[\n;]+", texto or "") if l.strip()][:200]


def _eh_admin():
    return g.usuario_atual["papel"] == "admin_cliente"


def _lista_ou_volta(lista_id):
    return ldb.buscar(lista_id, _org())


@listas_bp.route("/")
@login_required
@requer_organizacao
def index():
    return render_template("listas.html", listas=ldb.listar(_org()))


@listas_bp.route("/nova", methods=["GET", "POST"])
@login_required
@requer_organizacao
def nova():
    org_id = _org()
    if request.method == "GET":
        ult, freq = ldb.sugestoes(org_id)
        return render_template("listas_nova.html", ultima=ult, frequentes=freq)
    nome = _txt(request.form.get("nome"), 80)
    if not nome:
        flash("Dê um nome à lista (ex.: Mercado da semana).", "erro")
        ult, freq = ldb.sugestoes(org_id)
        return render_template("listas_nova.html", ultima=ult, frequentes=freq), 400
    ult, freq = ldb.sugestoes(org_id)
    permitidos = set(ult) | set(freq)
    escolhidos = [d for d in request.form.getlist("sugerido") if d in permitidos]  # só o que veio das compras do próprio espaço
    extras = [_txt(l, 160) for l in _linhas(request.form.get("itens"))]
    lid = ldb.criar(org_id, g.usuario_atual["id"], nome, _txt(request.form.get("mercado"), 120), escolhidos + extras)
    flash("Lista criada.", "ok")
    return redirect(url_for("listas.ver", lista_id=lid))


@listas_bp.route("/<int:lista_id>")
@login_required
@requer_organizacao
def ver(lista_id):
    l = _lista_ou_volta(lista_id)
    if not l:
        flash("Lista não encontrada.", "erro")
        return redirect(url_for("listas.index"))
    its = ldb.itens(lista_id, _org())
    eu = g.usuario_atual["id"]
    return render_template("listas_ver.html", l=l, itens=its, sou_comprador=(l["comprador_id"] == eu), eh_admin=_eh_admin(),
                           pegos=sum(1 for i in its if i["estado"] == "pego"), nao=sum(1 for i in its if i["estado"] == "nao_encontrado"),
                           pendentes=sum(1 for i in its if i["estado"] == "pendente"), fora=sum(1 for i in its if i["fora_da_lista"]))


@listas_bp.route("/<int:lista_id>/itens", methods=["POST"])
@login_required
@requer_organizacao
def adicionar(lista_id):
    l = _lista_ou_volta(lista_id)
    if not l:
        abort(404)
    if l["status"] == "em_compra" and l["comprador_id"] != g.usuario_atual["id"]:
        flash("Só quem assumiu a compra adiciona itens enquanto ela está em andamento.", "erro")
    else:
        n = ldb.adicionar_itens(lista_id, _org(), [_txt(x, 160) for x in _linhas(request.form.get("itens"))])
        flash(f"{n} item(ns) adicionado(s)." if n else "Nada novo para adicionar.", "ok" if n else "erro")
    return redirect(url_for("listas.ver", lista_id=lista_id))


@listas_bp.route("/<int:lista_id>/itens/<int:item_id>/remover", methods=["POST"])
@login_required
@requer_organizacao
def remover(lista_id, item_id):
    ldb.remover_item(item_id, lista_id, _org())
    return redirect(url_for("listas.ver", lista_id=lista_id))


@listas_bp.route("/<int:lista_id>/assumir", methods=["POST"])
@login_required
@requer_organizacao
def assumir(lista_id):
    if ldb.assumir(lista_id, _org(), g.usuario_atual["id"]):
        auditoria.registrar("lista_assumida", f"lista:{lista_id}")
        flash("Você assumiu esta compra.", "ok")
    else:
        flash("Esta lista já foi assumida por outra pessoa ou não está aberta.", "erro")
    return redirect(url_for("listas.ver", lista_id=lista_id))


@listas_bp.route("/<int:lista_id>/soltar", methods=["POST"])
@login_required
@requer_organizacao
def soltar(lista_id):
    l = _lista_ou_volta(lista_id)
    if not l:
        abort(404)
    if l["comprador_id"] != g.usuario_atual["id"] and not _eh_admin():
        abort(403)
    if ldb.soltar(lista_id, _org()):
        flash("Compra liberada: qualquer pessoa pode assumir. As marcações foram mantidas.", "ok")
    return redirect(url_for("listas.ver", lista_id=lista_id))


@listas_bp.route("/<int:lista_id>/marcar/<int:item_id>", methods=["POST"])
@login_required
@requer_organizacao
def marcar(lista_id, item_id):
    """Um toque. Responde JSON para o celular e volta para a lista se vier de formulário comum."""
    estado = request.form.get("estado") or (request.get_json(silent=True) or {}).get("estado")
    quer_json = request.headers.get("X-Requested-With") == "fetch"
    if estado not in ESTADOS:
        return (jsonify(ok=False, erro="estado"), 400) if quer_json else redirect(url_for("listas.ver", lista_id=lista_id))
    feito = ldb.marcar(item_id, lista_id, _org(), g.usuario_atual["id"], estado)
    if quer_json:
        return (jsonify(ok=True, estado=estado), 200) if feito else (jsonify(ok=False, erro="sem_permissao"), 403)
    if not feito:
        flash("Só quem assumiu a compra pode marcar os itens.", "erro")
    return redirect(url_for("listas.ver", lista_id=lista_id) + f"#i{item_id}")


@listas_bp.route("/<int:lista_id>/finalizar", methods=["POST"])
@login_required
@requer_organizacao
def finalizar(lista_id):
    if ldb.finalizar(lista_id, _org(), g.usuario_atual["id"]):
        auditoria.registrar("lista_finalizada", f"lista:{lista_id}")
        flash("Compra finalizada. Ela fica guardada no histórico.", "ok")
    else:
        flash("Só quem assumiu a compra pode finalizar.", "erro")
    return redirect(url_for("listas.ver", lista_id=lista_id))


@listas_bp.route("/<int:lista_id>/cancelar", methods=["POST"])
@login_required
@requer_organizacao
def cancelar(lista_id):
    l = _lista_ou_volta(lista_id)
    if not l:
        abort(404)
    if l["criado_por"] != g.usuario_atual["id"] and l["comprador_id"] != g.usuario_atual["id"] and not _eh_admin():
        abort(403)
    ldb.cancelar(lista_id, _org())
    flash("Lista cancelada.", "ok")
    return redirect(url_for("listas.index"))
