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


def _itens_digitados(texto):
    """Uma linha por item. 'Arroz; 5; kg; Tio João' (o 2º campo é um número) traz quantidade, unidade e observação;
    sem número no 2º campo, o ';' separa itens, como antes ('Café; Pão' = dois itens)."""
    from compras_logica import valor_br
    saida = []
    for linha in [l for l in (texto or "").splitlines() if l.strip()][:200]:
        partes = [p.strip() for p in linha.split(";")]
        if len(partes) > 1 and valor_br(partes[1]) is not None:
            saida.append(_item_da_linha(linha))
        else:
            saida.extend(_item_da_linha(p) for p in partes if p)
    return saida[:200]


def _item_da_linha(linha):
    """'Arroz; 2; kg; Tio João' -> item. Só a descrição é obrigatória (quantidade 1 un, sem observação)."""
    partes = [p.strip() for p in str(linha or "").split(";")]
    return ldb.item_novo(_txt(partes[0], 160), partes[1] if len(partes) > 1 else None, partes[2] if len(partes) > 2 else "un",
                         _txt("; ".join(partes[3:]), 160) if len(partes) > 3 else None)  # a observação pode ter ';'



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
    extras = _itens_digitados(request.form.get("itens"))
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
    org_id = _org()
    its = ldb.itens(lista_id, org_id)
    eu = g.usuario_atual["id"]
    da_lista = [i for i in its if not i["fora_da_lista"]]
    acrescentados = [i for i in its if i["fora_da_lista"]]
    origem = ldb.buscar(l["lista_origem_id"], org_id) if l.get("lista_origem_id") else None
    destinos = {d["id"]: d for d in ldb.continuacoes(lista_id, org_id)}
    for i in its:
        if i.get("levado_para_lista_id") and i["levado_para_lista_id"] not in destinos:
            d = ldb.buscar(i["levado_para_lista_id"], org_id)
            if d:
                destinos[d["id"]] = d
    faltou = ldb.pendentes_para_levar(lista_id, org_id) if l["status"] == "finalizada" else []
    idas = ldb.idas(lista_id, org_id)
    ida_atual = next((x for x in idas if x["status"] == "em_compra"), None)
    import compras_db
    notas = {}
    for n in compras_db.cupons_da_lista(lista_id, org_id):
        notas.setdefault(n["ida_id"], []).append(n)
    return render_template("listas_ver.html", notas=notas, l=l, itens=its, da_lista=da_lista, acrescentados=acrescentados, origem=origem, destinos=destinos,
                           faltou=faltou, abertas=ldb.listas_abertas(org_id, lista_id) if faltou else [], idas=idas, ida_atual=ida_atual,
                           pode_encerrar=(l["criado_por"] == eu or _eh_admin()),
                           pegos_lista=sum(1 for i in da_lista if i["estado"] == "pego"),
                           sou_comprador=(l["comprador_id"] == eu), eh_admin=_eh_admin(),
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
        desc = _txt(request.form.get("itens"), 160)
        if request.form.get("quantidade") is not None or request.form.get("observacao") is not None:
            novos = [ldb.item_novo(desc, request.form.get("quantidade"), request.form.get("unidade"), _txt(request.form.get("observacao"), 160))] if desc else []
        else:
            novos = _itens_digitados(request.form.get("itens"))
        n = ldb.adicionar_itens(lista_id, _org(), novos)
        flash(f"{n} item(ns) adicionado(s)." if n else "Nada novo para adicionar.", "ok" if n else "erro")
    return redirect(url_for("listas.ver", lista_id=lista_id))


@listas_bp.route("/<int:lista_id>/levar", methods=["POST"])
@login_required
@requer_organizacao
def levar(lista_id):
    """O que não foi comprado vai para outra lista: nova (outro mercado) ou uma aberta."""
    destino = request.form.get("destino", "nova")
    did, n = ldb.levar_pendentes(lista_id, _org(), g.usuario_atual["id"], int(destino) if destino.isdigit() else None,
                                 _txt(request.form.get("mercado"), 120))
    if not did:
        flash("Não havia o que levar, ou a lista escolhida não está aberta.", "erro")
        return redirect(url_for("listas.ver", lista_id=lista_id))
    flash(f"{n} item(ns) levado(s). Quem for comprar assume esta lista.", "ok")
    return redirect(url_for("listas.ver", lista_id=did))


@listas_bp.route("/<int:lista_id>/itens/<int:item_id>/editar", methods=["POST"])
@login_required
@requer_organizacao
def editar(lista_id, item_id):
    if ldb.editar_item(item_id, lista_id, _org(), request.form.get("quantidade"), request.form.get("unidade"), _txt(request.form.get("observacao"), 160)):
        flash("Item atualizado.", "ok")
    else:
        flash("Só dá para mudar quantidade e observação enquanto a lista está aberta.", "erro")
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
    if ldb.assumir(lista_id, _org(), g.usuario_atual["id"], _txt(request.form.get("mercado"), 120)):
        auditoria.registrar("lista_assumida", f"lista:{lista_id}")
        flash("Você assumiu esta ida às compras.", "ok")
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
    r = ldb.finalizar(lista_id, _org(), g.usuario_atual["id"])
    if r:
        auditoria.registrar("lista_finalizada", f"lista:{lista_id}")
        flash("Ida finalizada. Tudo foi comprado e a lista foi concluída." if r == "finalizada"
              else "Ida finalizada. O que faltou continua na lista para a próxima ida, em outro mercado.", "ok")
    else:
        flash("Só quem assumiu a compra pode finalizar.", "erro")
    return redirect(url_for("listas.ver", lista_id=lista_id))


@listas_bp.route("/<int:lista_id>/encerrar", methods=["POST"])
@login_required
@requer_organizacao
def encerrar(lista_id):
    """Quem criou a lista (ou o administrador) encerra, mesmo com pendentes; depois eles podem ir para a próxima lista."""
    l = _lista_ou_volta(lista_id)
    if not l:
        abort(404)
    if l["criado_por"] != g.usuario_atual["id"] and not _eh_admin():
        abort(403)
    if ldb.encerrar(lista_id, _org()):
        auditoria.registrar("lista_encerrada", f"lista:{lista_id}")
        flash("Lista encerrada. O que faltou pode ir para a próxima lista.", "ok")
    else:
        flash("Só dá para encerrar quando não há ida em andamento.", "erro")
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
