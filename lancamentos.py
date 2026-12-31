# -*- coding: utf-8 -*-
import json
import re
import uuid
from datetime import date
from dateutil.relativedelta import relativedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, g, Response, abort

import cartao_fatura as cf
import db
import empresa as empresa_mod
import alertas
from auth import login_required, requer_organizacao
import regras_negocio
from cartao_analise import somar_meses, rotulo_mes

lanc_bp = Blueprint("lanc", __name__)


def _contexto_formulario(org_id, tipo=None):
    return {
        "categorias": db.listar_categorias(org_id, tipo=tipo),
        "formas_pagamento": db.listar_formas_pagamento(org_id, tipo=tipo),
        "cartoes": db.listar_cartoes(org_id),
        "pessoas": db.listar_pessoas(org_id),
        "contas": db.listar_contas_bancarias(org_id),
    }


def _conta_do_formulario(org_id, cartao_id):
    """Lê a conta do formulário. Devolve (conta_id, erro). Conta de outra organização é ignorada.
    Sem conta só passa se a pessoa confirmou (sem_conta_ok=1), ou se é compra no cartão (que só mexe na conta ao pagar a fatura),
    ou se a organização ainda não tem nenhuma conta cadastrada."""
    conta = db.conta_da_organizacao(request.form.get("conta_bancaria_id"), org_id)
    if conta or cartao_id or request.form.get("sem_conta_ok") == "1":
        return conta, None
    if not db.listar_contas_bancarias(org_id):
        return None, None
    return None, "Escolha em qual conta este valor entrou ou saiu. Se não quiser vincular a nenhuma conta, confirme que quer salvar sem conta."


def _fmt_moeda(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


@lanc_bp.route("/lancamentos/novo", methods=["GET", "POST"])
@login_required
@requer_organizacao
def novo():
    org_id = g.usuario_atual["organizacao_id"]

    if request.method == "GET":
        tipo_inicial = request.args.get("tipo", "despesa")
        ctx = _contexto_formulario(org_id, tipo=tipo_inicial)
        return render_template("lancamento_form.html", tipo_inicial=tipo_inicial, hoje=date.today().isoformat(),
                               conta_sugerida=db.conta_sugerida(g.usuario_atual["id"], org_id), **ctx)

    tipo = request.form.get("tipo")
    valor_str = (request.form.get("valor") or "").replace(".", "").replace(",", ".")
    descricao = request.form.get("descricao", "").strip()
    categoria_id = request.form.get("categoria_id") or None
    subcategoria_id = request.form.get("subcategoria_id") or None
    forma_pagamento_id = request.form.get("forma_pagamento_id") or None
    cartao_id = request.form.get("cartao_id") or None
    pessoa_id = request.form.get("pessoa_id") or None
    cartao_row = db.cartao_da_organizacao(cartao_id, org_id) if cartao_id else None
    if cartao_id and not cartao_row:
        flash("Cartão não encontrado.", "erro")
        return redirect(url_for("lanc.novo", tipo=request.form.get("tipo") or "despesa"))
    cartao_id = cartao_row["id"] if cartao_row else None
    conta_bancaria_id, erro_conta = _conta_do_formulario(org_id, cartao_id)
    if cartao_row and request.form.get("tipo") == "despesa":
        conta_bancaria_id = None  # compra no cartão não mexe na conta: só o pagamento da fatura mexe
    destino_empresa_id = empresa_mod.destino_valido(request.form.get("destino_empresa_id"), db.empresas_ids(org_id))
    observacao = request.form.get("observacao", "").strip()
    data_str = request.form.get("data") or date.today().isoformat()
    parcelado = request.form.get("parcelado") == "on"
    num_parcelas = int(request.form.get("num_parcelas") or 1) if parcelado else 1

    # Validação: todos obrigatórios, exceto anexo e observação.
    faltando = []
    if not valor_str:
        faltando.append("Valor")
    if not descricao:
        faltando.append("Descrição")
    if not categoria_id:
        faltando.append("Categoria")
    if not forma_pagamento_id:
        faltando.append("Forma de pagamento")
    if not data_str:
        faltando.append("Data")
    if faltando:
        flash("Preencha os campos obrigatórios: " + ", ".join(faltando) + ".", "erro")
        return redirect(url_for("lanc.novo", tipo=tipo))
    if erro_conta:
        flash(erro_conta, "erro")
        return redirect(url_for("lanc.novo", tipo=tipo))
    if conta_bancaria_id and request.form.get("definir_padrao") == "1":
        db.definir_conta_padrao(g.usuario_atual["id"], org_id, conta_bancaria_id)

    modo_juros = request.form.get("modo_juros")  # 'taxa' ou 'valor_parcela'
    com_juros = parcelado and request.form.get("com_juros") == "on"
    taxa_juros_mensal = None
    valor_parcela_informado = None
    if com_juros:
        if modo_juros == "valor_parcela":
            try:
                valor_parcela_informado = float((request.form.get("valor_parcela_informado") or "0").replace(".", "").replace(",", "."))
            except ValueError:
                valor_parcela_informado = 0
            if valor_parcela_informado <= 0:
                com_juros = False
        else:
            try:
                taxa_juros_mensal = float((request.form.get("taxa_juros_mensal") or "0").replace(",", "."))
            except ValueError:
                taxa_juros_mensal = 0
            if taxa_juros_mensal <= 0:
                com_juros = False

    try:
        valor_total = float(valor_str)
        data_lanc = date.fromisoformat(data_str)
    except (ValueError, TypeError):
        flash("Valor ou data inválidos.", "erro")
        return redirect(url_for("lanc.novo", tipo=tipo))

    if tipo not in ("receita", "despesa") or valor_total <= 0:
        flash("Preencha tipo e valor corretamente.", "erro")
        return redirect(url_for("lanc.novo", tipo=tipo))

    if descricao:
        sugestao = db.sugerir_categoria_por_descricao(org_id, descricao)
        if sugestao and not categoria_id:
            categoria_id = sugestao

    arquivo_anexo = request.files.get("anexo")
    tem_anexo = arquivo_anexo and arquivo_anexo.filename
    conteudo_anexo = None
    if tem_anexo:
        conteudo_anexo = arquivo_anexo.read()
        if len(conteudo_anexo) > 8 * 1024 * 1024:
            flash("O arquivo anexado passou de 8 MB - tente uma foto com menos resolução.", "erro")
            return redirect(url_for("lanc.novo", tipo=tipo))

    base = {
        "tipo": tipo, "descricao": descricao, "categoria_id": categoria_id,
        "subcategoria_id": subcategoria_id, "forma_pagamento_id": forma_pagamento_id,
        "cartao_id": cartao_id, "pessoa_id": pessoa_id, "observacao": observacao,
        "conta_bancaria_id": conta_bancaria_id, "destino_empresa_id": destino_empresa_id,
    }

    primeira_fatura = cf.mes_da_fatura(data_lanc, cartao_row["dia_fechamento"], cartao_row["dia_vencimento"]) if (cartao_row and tipo == "despesa") else None
    if parcelado and num_parcelas > 1:
        grupo_id = str(uuid.uuid4())
        if com_juros and modo_juros == "valor_parcela":
            valor_parcela = valor_parcela_informado
            diferenca_centavos = 0
            taxa_exibir = None
        elif com_juros:
            valor_parcela = regras_negocio.calcular_parcela_com_juros(valor_total, num_parcelas, taxa_juros_mensal)
            diferenca_centavos = 0
            taxa_exibir = taxa_juros_mensal
        else:
            valor_parcela = round(valor_total / num_parcelas, 2)
            diferenca_centavos = round(valor_total - (valor_parcela * num_parcelas), 2)
            taxa_exibir = None

        for i_parcela in range(num_parcelas):
            valor_desta = valor_parcela + (diferenca_centavos if i_parcela == 0 else 0)
            lanc = db.criar_lancamento(org_id, {
                **base, "data": data_lanc + relativedelta(months=i_parcela), "valor": valor_desta,
                "grupo_parcelamento_id": grupo_id, "parcela_atual": i_parcela + 1, "parcela_total": num_parcelas,
                "taxa_juros_mensal": taxa_exibir, "fatura_mes": somar_meses(primeira_fatura, i_parcela) if primeira_fatura else None,
            }, g.usuario_atual["id"])
            if tem_anexo and i_parcela == 0:
                db.salvar_anexo(lanc["id"], arquivo_anexo.filename, arquivo_anexo.mimetype, conteudo_anexo)

        if com_juros:
            flash(f"Lançamento parcelado em {num_parcelas}x de {_fmt_moeda(valor_parcela)} "
                  f"(total {_fmt_moeda(valor_parcela * num_parcelas)}).", "ok")
        else:
            flash(f"Lançamento parcelado em {num_parcelas}x (1ª parcela {_fmt_moeda(valor_parcela + diferenca_centavos)}, "
                  f"demais {_fmt_moeda(valor_parcela)}) criado.", "ok")
    else:
        lanc = db.criar_lancamento(org_id, {
            **base, "data": data_lanc, "valor": valor_total, "fatura_mes": primeira_fatura,
            "grupo_parcelamento_id": None, "parcela_atual": None, "parcela_total": None, "taxa_juros_mensal": None,
        }, g.usuario_atual["id"])
        if tem_anexo:
            db.salvar_anexo(lanc["id"], arquivo_anexo.filename, arquivo_anexo.mimetype, conteudo_anexo)
        flash("Lançamento criado com sucesso.", "ok")

    if primeira_fatura:
        aviso = f"No cartão {cartao_row['nome']}: {'a 1ª parcela cai' if (parcelado and num_parcelas > 1) else 'a compra cai'} na fatura de {rotulo_mes(primeira_fatura)}."
        if not cartao_row["dia_fechamento"] or not cartao_row["dia_vencimento"]:
            aviso += " Cadastre o fechamento e o vencimento do cartão (Configurações > Cartões) para a fatura sair certa."
        flash(aviso, "ok")
    _rotulo = "despesa" if tipo == "despesa" else "receita"
    _extra = f" em {num_parcelas}x" if (parcelado and num_parcelas > 1) else ""
    alertas.registrar_acao(
        org_id, g.usuario_atual, f"nova {_rotulo}",
        f"{descricao} — {_fmt_moeda(valor_total)}{_extra}", url_for("lanc.extrato"), pessoa_id)

    return redirect(url_for("lanc.novo", tipo=tipo))


@lanc_bp.route("/lancamentos/anexo/<int:anexo_id>")
@login_required
@requer_organizacao
def ver_anexo(anexo_id):
    org_id = g.usuario_atual["organizacao_id"]
    anexo = db.buscar_anexo(anexo_id, org_id)
    if not anexo:
        abort(404)
    return Response(
        bytes(anexo["conteudo"]), mimetype=anexo["mimetype"] or "application/octet-stream",
        headers={"Content-Disposition": f"inline; filename=\"{anexo['nome_arquivo']}\""},
    )


# ---------- Transferência entre contas ----------

def _ler_transferencia(org_id):
    """(origem, destino, valor, data, descricao, erro). Valor no formato brasileiro; contas só da própria organização."""
    f = request.form
    origem, destino = db.conta_da_organizacao(f.get("conta_origem_id"), org_id), db.conta_da_organizacao(f.get("conta_destino_id"), org_id)
    try:
        valor = round(float((f.get("valor") or "").replace(".", "").replace(",", ".")), 2)
    except ValueError:
        valor = None
    try:
        data = date.fromisoformat(f.get("data") or "")
    except ValueError:
        data = None
    descricao = (f.get("descricao") or "").strip()[:200] or None
    erro = None
    if not origem or not destino:
        erro = "Escolha a conta de origem e a de destino."
    elif origem == destino:
        erro = "A origem e o destino precisam ser contas diferentes."
    elif valor is None or valor <= 0:
        erro = "Informe um valor maior que zero."
    elif data is None:
        erro = "Informe a data."
    return origem, destino, valor, data, descricao, erro


@lanc_bp.route("/lancamentos/transferir", methods=["GET", "POST"])
@login_required
@requer_organizacao
def transferir():
    org_id = g.usuario_atual["organizacao_id"]
    contas = db.listar_contas_bancarias(org_id)
    if request.method == "POST":
        origem, destino, valor, data, descricao, erro = _ler_transferencia(org_id)
        if erro:
            flash(erro, "erro")
            return redirect(url_for("lanc.transferir"))
        db.criar_transferencia_conta(org_id, origem, destino, valor, data, descricao, g.usuario_atual["id"])
        nomes = {c["id"]: c["nome"] for c in contas}
        flash(f"Transferência de {_fmt_moeda(valor)} de {nomes[origem]} para {nomes[destino]} registrada. Ela não conta como receita nem como gasto.", "ok")
        alertas.registrar_acao(org_id, g.usuario_atual, "transferência entre contas", f"{nomes[origem]} → {nomes[destino]} — {_fmt_moeda(valor)}", url_for("lanc.extrato"))
        return redirect(url_for("lanc.extrato"))
    return render_template("transferir.html", contas=contas, t=None, hoje=date.today().isoformat(), pre_origem=db.conta_sugerida(g.usuario_atual["id"], org_id))


@lanc_bp.route("/lancamentos/transferir/<int:tid>/editar", methods=["GET", "POST"])
@login_required
@requer_organizacao
def editar_transferencia(tid):
    org_id = g.usuario_atual["organizacao_id"]
    t = db.buscar_transferencia_conta(tid, org_id)
    if not t:
        flash("Transferência não encontrada.", "erro")
        return redirect(url_for("lanc.extrato"))
    if request.method == "POST":
        origem, destino, valor, data, descricao, erro = _ler_transferencia(org_id)
        if erro:
            flash(erro, "erro")
            return redirect(url_for("lanc.editar_transferencia", tid=tid))
        db.atualizar_transferencia_conta(tid, org_id, origem, destino, valor, data, descricao)
        flash("Transferência atualizada: os saldos das duas contas já refletem a mudança.", "ok")
        return redirect(url_for("lanc.extrato"))
    return render_template("transferir.html", contas=db.listar_contas_bancarias(org_id), t=t, hoje=date.today().isoformat(), pre_origem=None)


@lanc_bp.route("/lancamentos/transferir/<int:tid>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir_transferencia(tid):
    org_id = g.usuario_atual["organizacao_id"]
    if db.excluir_transferencia_conta(tid, org_id):
        flash("Transferência excluída: os saldos das duas contas voltaram ao que eram antes dela.", "ok")
    else:
        flash("Transferência não encontrada.", "erro")
    return redirect(url_for("lanc.extrato"))


# ---------- Extrato ----------

@lanc_bp.route("/extrato")
@login_required
@requer_organizacao
def extrato():
    org_id = g.usuario_atual["organizacao_id"]
    filtros = {
        "data_inicio": request.args.get("data_inicio") or None,
        "data_fim": request.args.get("data_fim") or None,
        "tipo": request.args.get("tipo") or None,
        "categoria_id": request.args.get("categoria_id") or None,
        "forma_pagamento_id": request.args.get("forma_pagamento_id") or None,
        "cartao_id": request.args.get("cartao_id") or None,
        "pessoa_id": request.args.get("pessoa_id") or None,
        "busca": request.args.get("busca") or None,
        "sem_conta": request.args.get("sem_conta") == "1",
        "conta_bancaria_id": request.args.get("conta_bancaria_id") or None,
    }
    # Por padrão o extrato mostra UM mês (o atual), para os totais baterem com os "Gastos do mês". "todos=1" mostra tudo.
    todos = request.args.get("todos") == "1" or bool(filtros.get("sem_conta"))  # achar o que falta conta exige olhar todos os períodos
    mes_sel = request.args.get("mes") if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", request.args.get("mes") or "") else None
    periodo = None
    if not todos and not filtros["data_inicio"] and not filtros["data_fim"]:
        mes_sel = mes_sel or date.today().strftime("%Y-%m")
        ini = date(int(mes_sel[:4]), int(mes_sel[5:7]), 1)
        fim = ini + relativedelta(months=1) - relativedelta(days=1)
        filtros["data_inicio"], filtros["data_fim"] = ini.isoformat(), fim.isoformat()
        periodo = {"mes": mes_sel, "rotulo": rotulo_mes(mes_sel), "anterior": somar_meses(mes_sel, -1), "seguinte": somar_meses(mes_sel, 1)}
    lancamentos = db.listar_lancamentos(org_id, filtros)
    # transferências aparecem no extrato, distintas, mas NÃO entram nos totais de receita/despesa. Somem quando o filtro é de gasto/receita.
    so_lancamentos = any(filtros.get(k) for k in ("tipo", "categoria_id", "forma_pagamento_id", "cartao_id", "pessoa_id", "sem_conta"))
    transferencias = [] if so_lancamentos else db.listar_transferencias_contas(org_id, filtros)
    pagamentos_fatura = [] if so_lancamentos else db.listar_pagamentos_fatura_extrato(org_id, filtros)
    total_receitas = sum(float(l["valor"]) for l in lancamentos if l["tipo"] == "receita")
    total_despesas = sum(float(l["valor"]) for l in lancamentos if l["tipo"] == "despesa")
    anexos_por_lancamento = db.anexo_id_por_lancamento([l["id"] for l in lancamentos])
    cupons_por_lancamento = {r["lancamento_id"]: r["id"] for r in db.query_all("SELECT id, lancamento_id FROM cupons WHERE organizacao_id = %s AND lancamento_id = ANY(%s)", (org_id, [l["id"] for l in lancamentos]))}
    ctx = _contexto_formulario(org_id)
    linhas = sorted([{**dict(l), "eh_transferencia": False} for l in lancamentos] + [{**dict(t), "eh_transferencia": True} for t in transferencias]
                    + [{**dict(p), "eh_transferencia": False, "eh_pagamento_fatura": True} for p in pagamentos_fatura],
                    key=lambda x: (x["data"], x["id"]), reverse=True)
    desfazer = None
    if request.args.get("desfazer", "").isdigit():
        desfazer = db.query_one("SELECT id, jsonb_array_length(dados) AS n FROM lancamentos_lixeira WHERE id = %s AND organizacao_id = %s AND restaurado_em IS NULL AND excluido_em > now() - interval '24 hours'",
                                (int(request.args["desfazer"]), org_id))
    return render_template("extrato.html", lancamentos=linhas, filtros=filtros, total_sem_conta=db.contar_sem_conta(org_id), periodo=periodo, todos=todos, desfazer=desfazer,
                            anexos_por_lancamento=anexos_por_lancamento, cupons_por_lancamento=cupons_por_lancamento,
                            total_receitas=total_receitas, total_despesas=total_despesas,
                            saldo_filtrado=total_receitas - total_despesas, **ctx)


@lanc_bp.route("/extrato/<int:lid>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir(lid):
    _org = g.usuario_atual["organizacao_id"]
    _l = db.buscar_lancamento(lid, _org)
    if _l and _l.get("transferencia_id"):
        flash("Este lançamento faz parte de uma transferência entre a família e a empresa. Para desfazê-la, use ↔ Família × Empresa no menu Mais.", "erro")
        return redirect(url_for("lanc.extrato"))
    db.excluir_lancamento(lid, _org)
    flash("Lançamento excluído.", "ok")
    if _l:
        alertas.registrar_acao(_org, g.usuario_atual, "lançamento excluído",
                               f"{_l['descricao'] or 'Sem descrição'} — {_fmt_moeda(float(_l['valor']))}",
                               url_for("lanc.extrato"), _l["pessoa_id"])
    return redirect(url_for("lanc.extrato"))


@lanc_bp.route("/extrato/<int:lid>/duplicar", methods=["POST"])
@login_required
@requer_organizacao
def duplicar(lid):
    org_id = g.usuario_atual["organizacao_id"]
    original = db.buscar_lancamento(lid, org_id)
    if not original:
        flash("Lançamento não encontrado.", "erro")
        return redirect(url_for("lanc.extrato"))
    if original.get("transferencia_id"):
        flash("Este lançamento faz parte de uma transferência entre a família e a empresa. Para desfazê-la, use ↔ Família × Empresa no menu Mais.", "erro")
        return redirect(url_for("lanc.extrato"))
    db.criar_lancamento(org_id, {
        "data": date.today(), "tipo": original["tipo"], "valor": float(original["valor"]),
        "descricao": original["descricao"], "categoria_id": original["categoria_id"],
        "subcategoria_id": original["subcategoria_id"], "forma_pagamento_id": original["forma_pagamento_id"],
        "cartao_id": original["cartao_id"], "pessoa_id": original["pessoa_id"],
        "grupo_parcelamento_id": None, "parcela_atual": None, "parcela_total": None,
        "observacao": original["observacao"], "taxa_juros_mensal": None, "conta_bancaria_id": original.get("conta_bancaria_id"),
    }, g.usuario_atual["id"])
    flash("Lançamento duplicado com a data de hoje.", "ok")
    alertas.registrar_acao(org_id, g.usuario_atual, "lançamento duplicado",
                           f"{original['descricao'] or 'Sem descrição'} — {_fmt_moeda(float(original['valor']))}",
                           url_for("lanc.extrato"), original["pessoa_id"])
    return redirect(url_for("lanc.extrato"))


@lanc_bp.route("/extrato/<int:lid>/editar", methods=["GET", "POST"])
@login_required
@requer_organizacao
def editar(lid):
    org_id = g.usuario_atual["organizacao_id"]
    lancamento = db.buscar_lancamento(lid, org_id)
    if not lancamento:
        flash("Lançamento não encontrado.", "erro")
        return redirect(url_for("lanc.extrato"))
    if lancamento.get("transferencia_id"):
        flash("Este lançamento faz parte de uma transferência entre a família e a empresa. Para desfazê-la, use ↔ Família × Empresa no menu Mais.", "erro")
        return redirect(url_for("lanc.extrato"))

    if request.method == "GET":
        ctx = _contexto_formulario(org_id, tipo=lancamento["tipo"])
        return render_template("lancamento_editar.html", lancamento=lancamento, **ctx)

    valor_str = (request.form.get("valor") or "").replace(".", "").replace(",", ".")
    descricao = request.form.get("descricao", "").strip()
    categoria_id = request.form.get("categoria_id") or None
    forma_pagamento_id = request.form.get("forma_pagamento_id") or None
    data_str = request.form.get("data")

    if not valor_str or not descricao or not categoria_id or not forma_pagamento_id or not data_str:
        flash("Preencha todos os campos obrigatórios.", "erro")
        return redirect(url_for("lanc.editar", lid=lid))

    try:
        valor = float(valor_str)
    except ValueError:
        flash("Valor inválido.", "erro")
        return redirect(url_for("lanc.editar", lid=lid))

    cartao_ed = request.form.get("cartao_id") or None
    cartao_row_ed = db.cartao_da_organizacao(cartao_ed, org_id) if cartao_ed else None
    if cartao_ed and not cartao_row_ed:
        flash("Cartão não encontrado.", "erro")
        return redirect(url_for("lanc.editar", lid=lid))
    cartao_ed = cartao_row_ed["id"] if cartao_row_ed else None
    conta_ed, erro_conta = _conta_do_formulario(org_id, cartao_ed)
    if erro_conta:
        flash(erro_conta, "erro")
        return redirect(url_for("lanc.editar", lid=lid))
    dados_edicao = {
        "data": data_str, "tipo": request.form.get("tipo"), "valor": valor, "descricao": descricao,
        "categoria_id": categoria_id, "subcategoria_id": request.form.get("subcategoria_id") or None,
        "forma_pagamento_id": forma_pagamento_id, "cartao_id": request.form.get("cartao_id") or None,
        "pessoa_id": request.form.get("pessoa_id") or None, "observacao": request.form.get("observacao", "").strip(),
        "conta_bancaria_id": conta_ed,
    }
    dados_edicao["cartao_id"] = cartao_ed
    # fatura do cartão: lançamentos ANTIGOS (sem fatura_mes) que continuam no mesmo cartão não são reinterpretados;
    # os novos recalculam quando a data ou o cartão mudam.
    if cartao_row_ed and request.form.get("tipo") == "despesa":
        mudou = lancamento.get("cartao_id") != cartao_ed or str(lancamento["data"]) != data_str
        if lancamento.get("fatura_mes") or lancamento.get("cartao_id") != cartao_ed:
            dados_edicao["conta_bancaria_id"] = None
            if mudou or not lancamento.get("fatura_mes"):
                try:
                    dados_edicao["fatura_mes"] = cf.mes_da_fatura(date.fromisoformat(data_str), cartao_row_ed["dia_fechamento"], cartao_row_ed["dia_vencimento"])
                except ValueError:
                    pass
    else:
        dados_edicao["fatura_mes"] = None
    if db.modulo_empresa_ativo(org_id):  # sem o módulo, o destino que já existe não é mexido
        dados_edicao["destino_empresa_id"] = empresa_mod.destino_valido(request.form.get("destino_empresa_id"), db.empresas_ids(org_id))
    db.atualizar_lancamento(lid, org_id, dados_edicao)
    flash("Lançamento atualizado.", "ok")
    alertas.registrar_acao(org_id, g.usuario_atual, "lançamento editado",
                           f"{descricao} — {_fmt_moeda(valor)}", url_for("lanc.extrato"),
                           request.form.get("pessoa_id") or None)
    return redirect(url_for("lanc.extrato"))


# ---------- Série de parcelas: editar/excluir todas de uma vez (ou só uma, pelas telas de sempre) ----------

def _serie(org_id, lid):
    """(lançamento clicado, todas as parcelas da série) ou (None, [])."""
    lanc = db.buscar_lancamento(lid, org_id)
    if not lanc or not lanc.get("grupo_parcelamento_id"):
        return lanc, []
    return lanc, db.query_all("SELECT * FROM lancamentos WHERE organizacao_id = %s AND grupo_parcelamento_id = %s ORDER BY parcela_atual, id", (org_id, lanc["grupo_parcelamento_id"]))


@lanc_bp.route("/extrato/<int:lid>/serie/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir_serie(lid):
    org_id = g.usuario_atual["organizacao_id"]
    lanc, serie = _serie(org_id, lid)
    if not serie:
        flash("Este lançamento não faz parte de uma série de parcelas.", "erro")
        return redirect(url_for("lanc.extrato"))
    if any(p.get("transferencia_id") for p in serie):
        flash("Esta série faz parte de uma transferência entre a família e a empresa e não pode ser excluída aqui.", "erro")
        return redirect(url_for("lanc.extrato"))
    xid = db.execute("INSERT INTO lancamentos_lixeira (organizacao_id, dados, excluido_por) VALUES (%s, %s::jsonb, %s) RETURNING id",
                     (org_id, json.dumps([dict(p) for p in serie], default=str), g.usuario_atual["id"]))["id"]
    db.execute("DELETE FROM lancamentos WHERE organizacao_id = %s AND grupo_parcelamento_id = %s", (org_id, lanc["grupo_parcelamento_id"]))
    alertas.registrar_acao(org_id, g.usuario_atual, "série de parcelas excluída", f"{lanc['descricao'] or 'Sem descrição'} — {len(serie)} parcelas", url_for("lanc.extrato"))
    flash(f"Série excluída ({len(serie)} parcelas). Você pode desfazer nas próximas 24 horas.", "ok")
    return redirect(url_for("lanc.extrato", desfazer=xid, todos=1))


@lanc_bp.route("/lancamentos/lixeira/<int:xid>/desfazer", methods=["POST"])
@login_required
@requer_organizacao
def desfazer_exclusao(xid):
    org_id = g.usuario_atual["organizacao_id"]
    item = db.query_one("SELECT * FROM lancamentos_lixeira WHERE id = %s AND organizacao_id = %s AND restaurado_em IS NULL AND excluido_em > now() - interval '24 hours'", (xid, org_id))
    if not item:
        flash("Não dá mais para desfazer: já foi restaurado ou passaram 24 horas.", "erro")
        return redirect(url_for("lanc.extrato"))
    colunas_ok = {r["column_name"] for r in db.query_all("SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'lancamentos'")}
    conn = db.get_conn()
    try:
        with conn.cursor() as cur:
            for linha in item["dados"]:
                campos = {k: v for k, v in linha.items() if k != "id" and k in colunas_ok}
                campos["organizacao_id"] = org_id
                cur.execute(f"INSERT INTO lancamentos ({', '.join(campos)}) VALUES ({', '.join(f'%({k})s' for k in campos)})", campos)
            cur.execute("UPDATE lancamentos_lixeira SET restaurado_em = now() WHERE id = %s", (xid,))
        conn.commit()  # tudo ou nada: ou volta a série inteira, ou nada
    except Exception:
        conn.rollback()
        flash("Não foi possível restaurar: alguma categoria, conta ou cartão da série não existe mais.", "erro")
        return redirect(url_for("lanc.extrato"))
    flash(f"Série restaurada ({len(item['dados'])} parcelas).", "ok")
    return redirect(url_for("lanc.extrato", todos=1))


@lanc_bp.route("/extrato/<int:lid>/serie/editar", methods=["GET", "POST"])
@login_required
@requer_organizacao
def editar_serie(lid):
    org_id = g.usuario_atual["organizacao_id"]
    lanc, serie = _serie(org_id, lid)
    if not serie:
        flash("Este lançamento não faz parte de uma série de parcelas.", "erro")
        return redirect(url_for("lanc.extrato"))
    if request.method == "POST":
        descricao = request.form.get("descricao", "").strip()
        try:
            valor = round(float((request.form.get("valor_parcela") or "").replace(".", "").replace(",", ".")), 2)
        except ValueError:
            valor = 0
        if not descricao or valor <= 0 or not request.form.get("categoria_id") or not request.form.get("forma_pagamento_id"):
            flash("Preencha descrição, valor da parcela, categoria e forma de pagamento.", "erro")
            return redirect(url_for("lanc.editar_serie", lid=lid))
        db.execute("""UPDATE lancamentos SET descricao = %s, valor = %s, categoria_id = %s, forma_pagamento_id = %s, pessoa_id = %s, observacao = %s
                      WHERE organizacao_id = %s AND grupo_parcelamento_id = %s""",
                   (descricao, valor, request.form.get("categoria_id"), request.form.get("forma_pagamento_id"), request.form.get("pessoa_id") or None,
                    request.form.get("observacao", "").strip(), org_id, lanc["grupo_parcelamento_id"]))
        flash(f"Série atualizada: {len(serie)} parcelas de {_fmt_moeda(valor)}.", "ok")
        return redirect(url_for("lanc.extrato", todos=1))
    ctx = _contexto_formulario(org_id, tipo=lanc["tipo"])
    return render_template("lancamento_serie_editar.html", lancamento=lanc, serie=serie, **ctx)


# ---------- Lançamentos recorrentes ----------

@lanc_bp.route("/lancamentos/recorrentes", methods=["GET", "POST"])
@login_required
@requer_organizacao
def recorrentes():
    org_id = g.usuario_atual["organizacao_id"]
    if request.method == "POST":
        valor_str = (request.form.get("valor") or "").replace(".", "").replace(",", ".")
        try:
            valor = float(valor_str)
        except ValueError:
            flash("Valor inválido.", "erro")
            return redirect(url_for("lanc.recorrentes"))
        db.criar_template_recorrente(org_id, {
            "nome": request.form.get("nome", "").strip(), "valor": valor,
            "categoria_id": request.form.get("categoria_id") or None,
            "forma_pagamento_id": request.form.get("forma_pagamento_id") or None,
            "frequencia": request.form.get("frequencia", "mensal"),
            "conta_bancaria_id": db.conta_da_organizacao(request.form.get("conta_bancaria_id"), org_id),
        })
        flash("Modelo recorrente criado.", "ok")
        return redirect(url_for("lanc.recorrentes"))

    templates = db.listar_templates_recorrentes(org_id)
    ctx = _contexto_formulario(org_id)
    return render_template("recorrentes.html", templates=templates, conta_sugerida=db.conta_sugerida(g.usuario_atual["id"], org_id), **ctx)


@lanc_bp.route("/lancamentos/recorrentes/<int:tid>/lancar", methods=["POST"])
@login_required
@requer_organizacao
def lancar_recorrente(tid):
    org_id = g.usuario_atual["organizacao_id"]
    tpl = db.buscar_template_recorrente(tid, org_id)
    if not tpl:
        flash("Modelo não encontrado.", "erro")
        return redirect(url_for("lanc.recorrentes"))
    db.criar_lancamento(org_id, {
        "data": date.today(), "tipo": "despesa", "valor": float(tpl["valor"]),
        "descricao": tpl["nome"], "categoria_id": tpl["categoria_id"], "subcategoria_id": None,
        "forma_pagamento_id": tpl["forma_pagamento_id"], "cartao_id": None, "pessoa_id": None,
        "conta_bancaria_id": db.conta_da_organizacao(tpl.get("conta_bancaria_id"), org_id) or db.conta_padrao(g.usuario_atual["id"], org_id),
        "grupo_parcelamento_id": None, "parcela_atual": None, "parcela_total": None, "taxa_juros_mensal": None,
        "observacao": f"Lançado a partir do modelo recorrente \"{tpl['nome']}\"",
    }, g.usuario_atual["id"])
    if tpl.get("conta_bancaria_id") or db.conta_padrao(g.usuario_atual["id"], org_id):
        flash(f"\"{tpl['nome']}\" lançado hoje.", "ok")
    else:
        flash(f"\"{tpl['nome']}\" lançado hoje, mas SEM CONTA: ele não mexe no saldo de nenhuma conta. Escolha a conta do modelo ou edite o lançamento no extrato.", "erro")
    alertas.registrar_acao(org_id, g.usuario_atual, "despesa recorrente lançada",
                           f"{tpl['nome']} — {_fmt_moeda(float(tpl['valor']))}", url_for("lanc.extrato"))
    return redirect(url_for("lanc.recorrentes"))


@lanc_bp.route("/lancamentos/recorrentes/<int:tid>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir_recorrente(tid):
    db.excluir_template_recorrente(tid, g.usuario_atual["organizacao_id"])
    flash("Modelo recorrente removido.", "ok")
    return redirect(url_for("lanc.recorrentes"))
