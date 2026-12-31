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
    return render_template("compras.html", cupons=cdb.listar_cupons(_org()), rascunhos=cdb.listar_rascunhos(_org()))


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
    if cupom["status"] == "rascunho":
        return redirect(url_for("compras.conferir", cupom_id=cupom_id))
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
        if not ca or not cb or a == b or "rascunho" in (ca["status"], cb["status"]):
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


# ---------- etapa 2: importar a nota (QR code, chave, XML, PDF) -> rascunho -> conferência -> confirmado ----------
import nota_fiscal as nf


def _lista_param():
    lid = request.values.get("lista", type=int)
    return cdb.lista_do_espaco(lid, _org()) if lid else None


def _ida_param(lista):
    """A ida escolhida, só se for dessa lista (senão None: o cupom fica na ida em andamento ou na última)."""
    return cdb.ida_da_lista(request.values.get("ida", type=int), lista["id"]) if lista else None


@compras_bp.route("/importar", methods=["GET", "POST"])
@login_required
@requer_organizacao
def importar():
    lista = _lista_param()
    ida = _ida_param(lista)
    if request.method == "GET":
        return render_template("compras_importar.html", lista=lista, ida=ida, form={})
    org_id = _org()
    texto = (request.form.get("nota") or "").strip()[:2000]
    arq = request.files.get("arquivo")
    try:
        if arq and arq.filename:
            bruto = arq.read(nf.MAX_ARQUIVO + 1)
            tipo = nf.tipo_arquivo(bruto, arq.filename)
            if tipo == "xml":
                nota = nf.ler_xml(bruto)
            elif tipo == "pdf":
                nota = nf.ler_pdf(bruto)
            else:
                raise nf.NotaInvalida("Envie o XML ou o PDF da nota. Para a foto do cupom, use o QR code.")
        elif texto.lower().startswith(("http://", "https://")):
            url, chave = nf.endereco_sefaz(texto)
            ja = cdb.cupom_pela_chave(org_id, chave)
            if ja:
                flash("Essa nota já está no espaço.", "ok")
                return redirect(url_for("compras.ver", cupom_id=ja["id"]))
            nota = nf.ler_html_sefaz(nf.baixar_pagina_sefaz(url), chave)
        elif texto:
            chave = nf.achar_chave(texto)
            if not chave:
                raise nf.NotaInvalida("Não encontrei uma chave de acesso válida (44 números). Confira os números ou leia o QR code.")
            # só com a chave a SEFAZ pede verificação humana: guarda a chave e os itens entram pela digitação, na conferência
            nota = {"estabelecimento": "Estabelecimento", "data": date.today(), "total": Decimal("0.00"), "chave": chave, "itens": [], "origem": "url"}
        else:
            raise nf.NotaInvalida("Leia o QR code, cole a chave ou o endereço da nota, ou envie o XML ou o PDF.")
    except nf.NotaInvalida as e:
        flash(str(e), "erro")
        return render_template("compras_importar.html", lista=lista, ida=ida, form=request.form), 400
    cid, ja = cdb.criar_rascunho(org_id, g.usuario_atual["id"], nota, lista["id"] if lista else None, ida["id"] if ida else None)
    if ja:
        flash("Essa nota já está no espaço.", "ok")
        return redirect(url_for("compras.ver", cupom_id=cid))
    flash(f"Nota lida com {len(nota['itens'])} itens. Confira antes de gravar." if nota["itens"] else "Chave guardada. Digite os itens e confira antes de gravar.", "ok")
    return redirect(url_for("compras.conferir", cupom_id=cid))


@compras_bp.route("/<int:cupom_id>/conferir")
@login_required
@requer_organizacao
def conferir(cupom_id):
    org_id = _org()
    cupom = cdb.buscar_cupom(cupom_id, org_id)
    if not cupom or cupom["status"] != "rascunho":
        return redirect(url_for("compras.ver", cupom_id=cupom_id) if cupom else url_for("compras.index"))
    itens = cdb.itens_do_cupom(cupom_id, org_id)
    soma = sum((i["total"] for i in itens), Decimal(0))
    lista, aviso, ida = cdb.lista_do_espaco(cupom["lista_id"], org_id), None, cdb.ida_do_cupom(cupom)
    if lista:
        import listas_db
        base = cdb.itens_lista_na_ida(lista["id"], org_id, ida["id"]) if ida else listas_db.itens(lista["id"], org_id)
        aviso = cl.divergencias_lista(base, itens, cdb.mapa_grupos(org_id))
    return render_template("compras_conferir.html", cupom=cupom, itens=itens, soma=soma, lista=lista, aviso=aviso, ida=ida,
                           listas=_listas_para_ligar(org_id, cupom["lista_id"]))


def _listas_para_ligar(org_id, atual=None):
    """Listas que já foram às compras (alguma ida), mais a que já está ligada ao cupom."""
    import db
    return db.query_all(
        """SELECT l.id, l.nome FROM listas_compras l WHERE l.organizacao_id = %s AND l.status <> 'cancelada'
             AND (EXISTS (SELECT 1 FROM lista_idas i WHERE i.lista_id = l.id) OR l.id = %s)
           ORDER BY l.criado_em DESC LIMIT 20""", (org_id, atual or 0))


@compras_bp.route("/<int:cupom_id>/confirmar", methods=["POST"])
@login_required
@requer_organizacao
def confirmar(cupom_id):
    org_id = _org()
    cupom = cdb.buscar_cupom(cupom_id, org_id)
    if not cupom or cupom["status"] != "rascunho":
        flash("Esse cupom não está em conferência.", "erro")
        return redirect(url_for("compras.index"))
    est = limpar_texto(request.form.get("estabelecimento"), 120)
    data = _data(request.form.get("data"))
    linhas = []
    descs, qtds, uns, pus, tots, cods = (request.form.getlist(k) for k in ("descricao", "quantidade", "unidade", "preco_unitario", "total_item", "codigo"))
    remover = set(request.form.getlist("remover"))
    campo = lambda lst, n, padrao="": re.sub(r'[;"\t\r\n]', " ", lst[n] if n < len(lst) else padrao)
    for n, d in enumerate(descs[:cl.MAX_ITENS]):
        if str(n) in remover or not (d or "").strip():
            continue
        linhas.append("; ".join([campo(descs, n), campo(qtds, n), campo(uns, n, "un"), campo(pus, n), campo(tots, n), campo(cods, n)]))
    extra = (request.form.get("itens_novos") or "").strip()
    texto = "\n".join(linhas + ([extra] if extra else []))
    itens, erros = cl.ler_itens(texto) if texto else ([], [])
    if not est or not data or erros or not itens:
        for e in (erros or [])[:6]:
            flash(e, "erro")
        if not itens and not erros:
            flash("Inclua ao menos um item antes de gravar.", "erro")
        if not est or not data:
            flash("Informe o estabelecimento e a data.", "erro")
        return redirect(url_for("compras.conferir", cupom_id=cupom_id))
    total = cl.valor_br(request.form.get("total"))
    total = cl.q2(total) if total is not None and total >= 0 else cl.q2(sum((i["total"] for i in itens), Decimal(0)))
    lid = request.form.get("lista", type=int)
    lista = cdb.lista_do_espaco(lid, org_id) if lid else None
    if not cdb.confirmar_rascunho(cupom_id, org_id, est, data, total, itens, lista["id"] if lista else None):
        flash("Esse cupom não está em conferência.", "erro")
        return redirect(url_for("compras.index"))
    flash(f"Cupom gravado com {len(itens)} itens. Nenhum lançamento foi criado nem alterado.", "ok")
    return redirect(url_for("compras.ver", cupom_id=cupom_id))


@compras_bp.route("/<int:cupom_id>/descartar", methods=["POST"])
@login_required
@requer_organizacao
def descartar(cupom_id):
    if cdb.descartar_rascunho(cupom_id, _org()):
        flash("Rascunho descartado.", "ok")
    return redirect(url_for("compras.index"))
