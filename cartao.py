# -*- coding: utf-8 -*-
import logging
import os
import re
import tempfile
import uuid
from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, g, abort

import db
import lote_db
import empresa as empresa_mod
import alertas
import cartao_analise
import cartao_fatura as cf
import cartao_fatura_db
from auth import login_required, requer_organizacao
from parsers import caixa
import categorias_cartao

cartao_bp = Blueprint("cartao", __name__, url_prefix="/cartao")

_pendentes = {}


def _infer_year_and_iso(data_ddmm, vencimento_ddmmyyyy):
    try:
        d, m = data_ddmm.split("/")
        d, m = int(d), int(m)
    except Exception:
        return None
    try:
        venc_m, venc_y = vencimento_ddmmyyyy.split("/")[1:3]
        venc_m, venc_y = int(venc_m), int(venc_y)
    except Exception:
        venc_y, venc_m = datetime.now().year, datetime.now().month
    year = venc_y - 1 if m > venc_m else venc_y
    try:
        return f"{year:04d}-{m:02d}-{d:02d}"
    except Exception:
        return None


def _parse_data_date(s):
    iso = _parse_data_br(s) if s else None
    try:
        return date.fromisoformat(iso) if iso else None
    except ValueError:
        return None


def _ultima_data(transacoes, ref):
    """Sem data de referência: a data mais recente das compras da prévia."""
    datas = []
    for t in transacoes:
        iso = _infer_year_and_iso(t["data"], ref or "")
        if iso:
            datas.append(iso)
    try:
        return date.fromisoformat(max(datas)) if datas else None
    except ValueError:
        return None


def _cartao_sugerido(cartoes, final):
    """O cartão que provavelmente é o da fatura: o do mesmo final; senão o único cartão Caixa. Em dúvida, None (a pessoa escolhe)."""
    por_final = [c for c in cartoes if final and c.get("final_cartao") == final]
    if len(por_final) == 1:
        return por_final[0], f"o final ·{final} está cadastrado neste cartão"
    caixa = [c for c in cartoes if c.get("banco") == "caixa" or "caixa" in (c.get("nome") or "").lower()]
    if len(caixa) == 1:
        return caixa[0], "é o único cartão da Caixa cadastrado"
    if len(cartoes) == 1 and not cartoes[0].get("banco"):
        return cartoes[0], "é o único cartão cadastrado"
    return None, None


def _mes_da_data_br(data_ddmmyyyy):
    try:
        _, m, y = data_ddmmyyyy.split("/")
        return f"{int(y):04d}-{int(m):02d}"
    except Exception:
        return None


@cartao_bp.route("/importar", methods=["GET", "POST"])
@login_required
@requer_organizacao
def importar():
    if request.method == "GET":
        return render_template("cartao_importar.html")

    org_id = g.usuario_atual["organizacao_id"]
    if "pdf" not in request.files or not request.files["pdf"].filename:
        flash("Selecione um arquivo PDF.", "erro")
        return redirect(url_for("cartao.importar"))
    f = request.files["pdf"]
    if not f.filename.lower().endswith(".pdf"):
        flash("Envie um arquivo PDF.", "erro")
        return redirect(url_for("cartao.importar"))

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        f.save(tmp.name)
        tmp_path = tmp.name
    try:
        layout = caixa.detect_layout(tmp_path)
        if layout == "caixa":
            resultado = caixa.parse_invoice(tmp_path)
        elif layout == "caixa_previa":
            resultado = caixa.parse_previa(tmp_path)
        else:
            flash("Não reconheci o layout desta fatura (por enquanto só sei ler faturas Cartões CAIXA e a 'Próxima Fatura' do app).", "erro")
            return redirect(url_for("cartao.importar"))
    except Exception:
        logging.getLogger(__name__).exception("falha ao ler a fatura em PDF")  # a causa técnica fica no log; o usuário vê uma frase simples
        flash("Não consegui abrir este PDF. Confira se o arquivo é mesmo uma fatura em PDF (e não uma foto ou outro tipo de arquivo) e tente de novo.", "erro")
        return redirect(url_for("cartao.importar"))
    finally:
        os.unlink(tmp_path)

    previa = layout == "caixa_previa"
    final = resultado.get("cartao_final")
    cartoes = db.listar_cartoes(org_id)  # TODOS os cartões do espaço (inclusive os cadastrados à mão, sem banco marcado)
    sugerido, motivo_cartao = _cartao_sugerido(cartoes, final)

    # O mês da fatura é o mês do VENCIMENTO (quando o dinheiro sai). A prévia/parcial não traz vencimento: sugerimos e a pessoa confere.
    vencimento = resultado.get("vencimento")
    mes_fatura = _mes_da_data_br(vencimento) if vencimento else None
    venc_iso = _parse_data_br(vencimento) if vencimento else None
    origem_sugestao = "o PDF" if vencimento else None
    if not mes_fatura:
        data_ref = _parse_data_date(resultado.get("data_referencia")) or _ultima_data(resultado["transacoes"], vencimento or resultado.get("data_referencia"))
        ultima = db.ultima_fatura_do_cartao(org_id, sugerido["id"]) if sugerido else None
        mes_s, venc_s, origem_sugestao = cf.sugerir_mes_vencimento(
            data_ref, (sugerido or {}).get("dia_fechamento"), (sugerido or {}).get("dia_vencimento"),
            ultima["mes_referencia"] if ultima else None, ultima["vencimento"].day if ultima and ultima.get("vencimento") else None,
            bool(ultima and ultima.get("previa")))
        mes_fatura, venc_iso = mes_s, venc_s.isoformat() if venc_s else None
    ref_ano = vencimento or resultado.get("data_referencia")

    regras = db.listar_regras_fornecedor(org_id)
    grupos, numeros = {}, set()
    for t in resultado["transacoes"]:
        titular = t["titular"]  # "GERAL" = o que é da fatura e não de uma pessoa: encargos, ajustes, saldo anterior e pagamento
        grupo = grupos.setdefault(titular, {"titular": titular, "rotulo": "Encargos e ajustes da fatura" if titular == "GERAL" else titular,
                                            "transacoes": [], "soma": 0.0})
        if t.get("cartao"):
            numeros.add(t["cartao"])
        t["data_iso"] = _infer_year_and_iso(t["data"], ref_ano)
        regra = cartao_analise.regra_para(regras, t["descricao"])
        t["fornecedor"] = regra["nome"] if regra else None
        t["destino_empresa_id"] = regra.get("destino_empresa_id") if regra and regra.get("define_destino") else None
        t["categoria_sugerida"] = (regra["categoria_nome"] if regra else None) or categorias_cartao.sugerir_categoria(t["descricao"])
        grupo["transacoes"].append(t)
        grupo["soma"] += t["valor"] if t["sinal"] == "D" else -t["valor"]

    soma_total = sum(g_["soma"] for g_ in grupos.values())
    conferencia = {
        "valor_total_fatura": resultado.get("valor_total"), "soma_transacoes": round(soma_total, 2),
        "bate": resultado.get("valor_total") is not None and abs(resultado["valor_total"] - soma_total) < 0.02,
    }
    todas = [t for g_ in grupos.values() for t in g_["transacoes"]]
    datas = sorted(t["data_iso"] for t in todas if t.get("data_iso"))
    resumo = {"n": len(todas), "total": resultado.get("valor_total"), "soma": round(soma_total, 2),
              "periodo_ini": datas[0] if datas else None, "periodo_fim": datas[-1] if datas else None,
              "por_titular": [{"rotulo": g_["rotulo"], "n": len(g_["transacoes"]), "soma": round(g_["soma"], 2)} for g_ in grupos.values()]}
    avisos = []
    if sugerido and mes_fatura:
        ex = cartao_fatura_db.fatura_existente(org_id, sugerido["id"], mes_fatura)
        if ex:
            avisos.append(f"Já existe uma fatura de {cartao_analise.rotulo_mes(mes_fatura)} importada para este cartão ({ex['n']} lançamentos, {_brl(float(ex['valor_total'] or 0))}). "
                          "Ao confirmar, o app vai perguntar se você quer manter a existente ou substituí-la; nada será duplicado.")
        outro = cartao_fatura_db.fatura_parecida_em_outro_mes(org_id, sugerido["id"], mes_fatura, resultado.get("valor_total"), len(todas))
        if outro:
            avisos.append(f"Atenção: uma fatura com o mesmo total e a mesma quantidade de lançamentos já foi importada em {cartao_analise.rotulo_mes(outro['mes_referencia'])}. Confira o mês.")
    conciliar_n = sem_par_n = 0
    if sugerido and mes_fatura:
        conciliar_n, sem_par_n = cartao_fatura_db.simular_conciliacao(org_id, sugerido["id"], mes_fatura, todas)
    token = str(uuid.uuid4())
    _pendentes[token] = {
        "organizacao_id": org_id, "arquivo": f.filename, "previa": previa, "banco": "caixa", "final": final,
        "vencimento_iso": venc_iso, "valor_total": resultado.get("valor_total"), "valor_minimo": resultado.get("valor_minimo"),
        "limite_total": resultado.get("limite_total"), "limite_utilizado": resultado.get("limite_utilizado"),
        "limite_disponivel": resultado.get("limite_disponivel"), "grupos": grupos, "numeros": numeros,
    }
    return render_template("cartao_revisao.html", token=token, grupos=grupos, conferencia=conferencia, arquivo=f.filename,
                           previa=previa, final=final, cartoes=cartoes, sugerido_id=sugerido["id"] if sugerido else None, motivo_cartao=motivo_cartao,
                           mes_fatura=mes_fatura or "", vencimento_iso=venc_iso or "", data_referencia=resultado.get("data_referencia"),
                           origem_sugestao=origem_sugestao, resumo=resumo, avisos=avisos, conciliar_n=conciliar_n, sem_par_n=sem_par_n,
                           cartao_sem_final=bool(sugerido and not sugerido.get("final_cartao") and final), rotulo_mes=cartao_analise.rotulo_mes, brl=_brl,
                           destinos={e["id"]: e["nome"] for e in db.listar_empresas(org_id)} if db.modulo_empresa_ativo(org_id) else {})


@cartao_bp.route("/importar/confirmar", methods=["POST"])
@login_required
@requer_organizacao
def confirmar():
    org_id = g.usuario_atual["organizacao_id"]
    pend = _pendentes.get(request.form.get("token"))
    if not pend or pend["organizacao_id"] != org_id:
        flash("A prévia expirou - importe o PDF novamente.", "erro")
        return redirect(url_for("cartao.importar"))
    mes = (request.form.get("mes_fatura") or "").strip()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes):
        flash("Informe o mês da fatura (o mês do vencimento).", "erro")
        return redirect(url_for("cartao.importar"))

    escolhido = request.form.get("cartao_id")
    cartao_row = db.buscar_cartao(org_id, int(escolhido)) if (escolhido or "").isdigit() else None
    if not cartao_row and escolhido != "novo":
        flash("Escolha o cartão desta fatura (ou \"Novo cartão\").", "erro")
        return redirect(url_for("cartao.importar"))
    venc_iso = (request.form.get("vencimento") or "").strip() or pend["vencimento_iso"] or None

    # Fatura deste cartão e mês já importada? Nada é salvo sem a escolha explícita (manter ou substituir).
    existente = cartao_fatura_db.fatura_existente(org_id, cartao_row["id"], mes) if cartao_row else None
    acao = request.form.get("acao_existente")
    todas = [t for g_ in pend["grupos"].values() for t in g_["transacoes"]]
    if existente and acao not in ("manter", "substituir"):
        identica = abs(float(existente["valor_total"] or 0) - float(pend["valor_total"] or 0)) < 0.005 and existente["n"] == len(todas)
        return render_template("cartao_reimportar.html", token=request.form.get("token"), existente=existente, identica=identica, cartao=cartao_row, mes=mes,
                               rotulo=cartao_analise.rotulo_mes(mes), novo_total=pend["valor_total"], novo_n=len(todas), previa_nova=pend["previa"],
                               form=request.form, brl=_brl)
    if existente and acao == "manter":
        del _pendentes[request.form.get("token")]
        conciliadas, sem_par = cartao_fatura_db.conciliar_importacao(org_id, cartao_row["id"], existente["id"], mes)
        flash(f"Mantive a fatura de {cartao_analise.rotulo_mes(mes)} que já estava importada: nada foi alterado nem duplicado."
              + (f" {conciliadas} compra(s) lançada(s) à mão foram conciliadas." if conciliadas else ""), "ok")
        return redirect(url_for("cartao.painel", mes=mes))

    if not cartao_row:
        final = pend["final"]
        cartao_row = db.criar_cartao_conta(org_id, pend["banco"], final, f"Caixa ·{final}" if final else "Cartão Caixa")
    elif request.form.get("guardar_final") == "on" and pend["final"] and not cartao_row.get("final_cartao"):
        db.execute("UPDATE cartoes SET final_cartao = %s, banco = COALESCE(banco, %s) WHERE id = %s AND organizacao_id = %s", (pend["final"], pend["banco"], cartao_row["id"], org_id))
    fatura_id = db.salvar_fatura(cartao_row["id"], {
        "mes_referencia": mes, "vencimento": venc_iso, "valor_total": pend["valor_total"], "valor_minimo": pend["valor_minimo"],
        "limite_total": pend["limite_total"], "limite_utilizado": pend["limite_utilizado"], "limite_disponivel": pend["limite_disponivel"],
        "arquivo_origem": pend["arquivo"], "numero_cartao_origem": ", ".join(sorted(pend["numeros"])) or None, "previa": pend["previa"],
    }, g.usuario_atual["id"])

    categorias_cache, n = {}, 0
    sem_destino = set(request.form.getlist("sem_destino"))
    for titular, grupo in pend["grupos"].items():
        # pessoas vindas de fatura NÃO aparecem no seletor de lançamento (disponivel_lancamento=False)
        pessoa = db.encontrar_ou_criar_pessoa(org_id, titular, disponivel_lancamento=False) if titular != "GERAL" else None
        for i_t, t in enumerate(grupo["transacoes"]):
            if f"{titular}|{i_t}" in sem_destino:
                t["destino_empresa_id"] = None   # a pessoa tirou a sugestão lembrada na revisão
            nome_cat, categoria_id = t.get("categoria_sugerida"), None
            if nome_cat:
                if nome_cat not in categorias_cache:
                    achada = db.buscar_categoria_por_nome(org_id, nome_cat)
                    categorias_cache[nome_cat] = achada["id"] if achada else (db.garantir_categoria(org_id, nome_cat) if nome_cat == "Encargos financeiros" else None)
                categoria_id = categorias_cache[nome_cat]
            db.inserir_lancamento_cartao(fatura_id, {
                "data_iso": t["data_iso"], "descricao": t["descricao"], "cidade": t.get("cidade"), "valor": t["valor"], "sinal": t["sinal"],
                "parcela_atual": t.get("parcela_atual"), "parcela_total": t.get("parcela_total"), "parcelada": bool(t.get("parcelada")),
                "tipo": t.get("tipo"), "categoria_id": categoria_id, "fornecedor": t.get("fornecedor"), "pessoa_id": pessoa["id"] if pessoa else None,
                "destino_empresa_id": t.get("destino_empresa_id"),
            })
            n += 1
    del _pendentes[request.form.get("token")]
    conciliadas, sem_par = cartao_fatura_db.conciliar_importacao(org_id, cartao_row["id"], fatura_id, mes)
    rotulo = cartao_analise.rotulo_mes(mes)
    if pend["previa"]:
        flash(f"Prévia de {rotulo} importada ({n} lançamentos). Ela vale até você importar a fatura oficial desse mês, que a substitui.", "ok")
    else:
        flash(f"Fatura de {rotulo} importada: {cartao_row['nome']}, {n} lançamentos.", "ok")
    if conciliadas:
        flash(f"{conciliadas} compra(s) que você já tinha lançado à mão foram reconhecidas nesta fatura e NÃO foram contadas duas vezes.", "ok")
    if sem_par:
        flash(f"{sem_par} compra(s) lançada(s) à mão para esta fatura não apareceram nela. Confira no extrato (a fatura importada é a que vale nos totais).", "erro")
    alertas.registrar_acao(org_id, g.usuario_atual, "fatura de cartão importada",
                           f"{cartao_row['nome']} — {rotulo}" + (" (prévia)" if pend["previa"] else ""), url_for("cartao.painel"))
    return redirect(url_for("cartao.painel", mes=mes))


def _parse_data_br(data_str):
    if not data_str:
        return None
    try:
        d, m, y = data_str.split("/")
        return f"{y}-{m}-{d}"
    except Exception:
        return None


@cartao_bp.route("/faturas/<int:fatura_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir_fatura(fatura_id):
    db.excluir_fatura(fatura_id, g.usuario_atual["organizacao_id"])
    flash("Fatura excluída.", "ok")
    return redirect(url_for("cartao.faturas"))


@cartao_bp.route("/faturas/mes/<mes>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir_mes(mes):
    if not re.fullmatch(r"\d{4}-\d{2}", mes):
        abort(404)
    db.excluir_faturas_mes(g.usuario_atual["organizacao_id"], mes)
    flash("Fatura inteira do mês excluída.", "ok")
    return redirect(url_for("cartao.faturas"))


def _com_percentual(itens, base):
    return [{**dict(i), "total": float(i["total"]), "pct": round(float(i["total"]) / base * 100) if base else 0}
            for i in itens]


@cartao_bp.route("/transacoes")
@login_required
@requer_organizacao
def transacoes():
    org_id = g.usuario_atual["organizacao_id"]
    filtros = {k: (request.args.get(a) or None) for k, a in (
        ("mes_referencia", "mes"), ("cartao_id", "cartao_id"), ("pessoa_id", "pessoa_id"),
        ("busca", "busca"), ("categoria_id", "categoria_id"), ("fornecedor", "fornecedor"), ("lente", "lente"))}
    lancs = db.listar_lancamentos_cartao(org_id, filtros)
    total = sum(float(l["valor"]) for l in lancs if l["sinal"] == "D") - \
        sum(float(l["valor"]) for l in lancs if l["sinal"] == "C")
    return render_template("cartao_transacoes.html", lancamentos=lancs, filtros=filtros, total=total,
                            cartoes=db.listar_cartoes(org_id), pessoas=db.listar_pessoas_todas(org_id),
                            categorias=db.listar_categorias(org_id),
                            meses=[r["mes_referencia"] for r in db.resumo_meses_cartao(org_id, "compra" if filtros.get("lente") == "compra" else "fatura")])



# ---------- Correções manuais ----------

def _numero(texto):
    texto = (texto or "").strip()
    try:
        return float(texto.replace(".", "").replace(",", ".")) if texto else None
    except ValueError:
        return None


def _inteiro(texto):
    try:
        return int(texto)
    except (TypeError, ValueError):
        return None


@cartao_bp.route("/compra/<int:lc_id>/editar", methods=["GET", "POST"])
@login_required
@requer_organizacao
def editar_compra(lc_id):
    org_id = g.usuario_atual["organizacao_id"]
    l = db.buscar_lancamento_cartao(lc_id, org_id)
    if not l:
        flash("Compra não encontrada.", "erro")
        return redirect(url_for("cartao.transacoes"))
    if request.method == "GET":
        return render_template("cartao_compra_editar.html", l=l, pessoas=db.listar_pessoas_todas(org_id),
                               categorias=db.listar_categorias(org_id, tipo="despesa"))

    valor = _numero(request.form.get("valor"))
    fornecedor = request.form.get("fornecedor", "").strip()
    data_iso = request.form.get("data_iso") or ""
    parcela_atual, parcela_total = _inteiro(request.form.get("parcela_atual")), _inteiro(request.form.get("parcela_total"))
    try:
        datetime.strptime(data_iso, "%Y-%m-%d")
        data_ok = True
    except ValueError:
        data_ok = False
    erro = None
    if valor is None or valor <= 0:
        erro = "Informe um valor válido."
    elif not fornecedor:
        erro = "Informe o fornecedor."
    elif not data_ok:
        erro = "Informe uma data válida."
    elif (parcela_atual is None) != (parcela_total is None):
        erro = "Preencha a parcela atual e o total de parcelas (ou deixe as duas em branco)."
    elif parcela_atual is not None and not (1 <= parcela_atual <= parcela_total <= 60):
        erro = "Parcela inválida: a atual deve ficar entre 1 e o total (máximo 60)."
    if erro:
        flash(erro, "erro")
        return redirect(url_for("cartao.editar_compra", lc_id=lc_id))

    categoria_id = request.form.get("categoria_id") or None
    modulo = db.modulo_empresa_ativo(org_id)
    destino = empresa_mod.destino_valido(request.form.get("destino_empresa_id"), db.empresas_ids(org_id)) if modulo else l.get("destino_empresa_id")
    db.atualizar_lancamento_cartao(lc_id, org_id, {
        "destino_empresa_id": destino,
        "fornecedor": fornecedor, "data_iso": data_iso, "valor": valor, "categoria_id": categoria_id,
        "pessoa_id": request.form.get("pessoa_id") or None, "parcela_atual": parcela_atual,
        "parcela_total": parcela_total, "nao_projetar": request.form.get("nao_projetar") == "on",
    })
    mensagem = "Compra atualizada."
    padrao = (l["descricao"] or "").strip().upper()
    if request.form.get("criar_regra") == "on" and padrao:
        db.criar_regra_fornecedor(org_id, padrao, fornecedor, categoria_id, modulo, destino)
        n = db.aplicar_regra_fornecedor(org_id, padrao, fornecedor, categoria_id, modulo, destino)
        mensagem = f"Compra atualizada. Regra criada e aplicada em {n} compra(s) que contêm \"{padrao}\"."
    flash(mensagem, "ok")
    return redirect(url_for("cartao.transacoes", mes=l["mes_referencia"]))


@cartao_bp.route("/compra/<int:lc_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir_compra(lc_id):
    org_id = g.usuario_atual["organizacao_id"]
    l = db.buscar_lancamento_cartao(lc_id, org_id)
    if l and db.excluir_lancamento_cartao(lc_id, org_id):
        flash("Compra excluída e total da fatura acertado.", "ok")
        return redirect(url_for("cartao.transacoes", mes=l["mes_referencia"]))
    flash("Compra não encontrada.", "erro")
    return redirect(url_for("cartao.transacoes"))


@cartao_bp.route("/compromissos", methods=["GET", "POST"])
@login_required
@requer_organizacao
def compromissos():
    org_id = g.usuario_atual["organizacao_id"]
    resumo = db.resumo_meses_cartao(org_id)
    ultimo = resumo[0]["mes_referencia"] if resumo else None
    if request.method == "POST":
        descricao = request.form.get("descricao", "").strip()
        valor, n = _numero(request.form.get("valor_parcela")), _inteiro(request.form.get("num_parcelas"))
        mes = request.form.get("mes_inicial") or ""
        erro = None
        if not descricao or valor is None or valor <= 0 or n is None or not (1 <= n <= 60):
            erro = "Preencha a descrição, o valor da parcela e o número de parcelas (1 a 60)."
        elif not re.fullmatch(r"\d{4}-\d{2}", mes):
            erro = "Escolha o mês da 1ª parcela."
        elif ultimo and mes <= ultimo:
            erro = (f"A 1ª parcela precisa ser depois da última fatura importada ({cartao_analise.rotulo_mes(ultimo)}). "
                    "Compras de meses já importados se corrigem na própria fatura.")
        if erro:
            flash(erro, "erro")
        else:
            db.criar_compromisso(org_id, descricao, valor, n, mes, request.form.get("pessoa_id") or None)
            flash("Compra parcelada cadastrada: ela já entra na projeção dos próximos meses.", "ok")
        return redirect(url_for("cartao.compromissos"))
    lista = [{**dict(k), "ativo": (not ultimo) or k["mes_inicial"] > ultimo} for k in db.listar_compromissos(org_id)]
    return render_template("cartao_compromissos.html", compromissos=lista, ultimo=ultimo,
                           mes_minimo=cartao_analise.somar_meses(ultimo, 1) if ultimo else None,
                           pessoas=db.listar_pessoas_todas(org_id))


@cartao_bp.route("/compromissos/<int:compromisso_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir_compromisso(compromisso_id):
    db.excluir_compromisso(compromisso_id, g.usuario_atual["organizacao_id"])
    flash("Compra parcelada removida da projeção.", "ok")
    return redirect(url_for("cartao.compromissos"))



@cartao_bp.route("/faturas")
@login_required
@requer_organizacao
def faturas():
    org_id = g.usuario_atual["organizacao_id"]
    meses = cartao_analise.agrupar_faturas_por_mes(db.listar_faturas_organizacao(org_id))
    titulares = {}
    for r in db.titulares_por_fatura(org_id):
        titulares.setdefault(r["fatura_id"], []).append({"nome": r["pessoa_nome"] or "Encargos e ajustes da fatura", "total": float(r["total"]), "n": r["n"]})
    return render_template("cartao_faturas.html", meses=meses, total_geral=sum(m["total"] for m in meses), titulares=titulares)


@cartao_bp.route("/painel")
@login_required
@requer_organizacao
def painel():
    org_id = g.usuario_atual["organizacao_id"]
    lente = "compra" if request.args.get("lente") == "compra" else "fatura"
    resumo = [{**dict(r), "total": float(r["total"] or 0)} for r in db.resumo_meses_cartao(org_id, lente)]
    if not resumo:
        return render_template("cartao_painel.html", resumo=[], lente=lente, cartoes_manuais=_cartoes_com_faturas(org_id), brl=_brl, rotulo_mes=cartao_analise.rotulo_mes)

    meses_lista = [r["mes_referencia"] for r in resumo]  # do mais novo para o mais antigo
    mes = request.args.get("mes")
    if mes not in meses_lista:
        mes = meses_lista[0]
    i = meses_lista.index(mes)
    atual = resumo[i]

    categorias_brutas = db.gastos_por_categoria_cartao(org_id, mes, lente)
    compras = sum(float(c["total"]) for c in categorias_brutas)
    maximo = max(r["total"] for r in resumo) or 1
    ultimo_fatura = meses_lista[0] if lente == "fatura" else (db.resumo_meses_cartao(org_id, "fatura") or [{"mes_referencia": meses_lista[0]}])[0]["mes_referencia"]
    proximos = cartao_analise.projetar_parcelas(db.compras_parceladas_cartao(org_id), ultimo_fatura, db.listar_compromissos(org_id))

    return render_template(
        "cartao_painel.html", resumo=resumo, mes=mes, atual=atual, lente=lente, cartoes_manuais=_cartoes_com_faturas(org_id), brl=_brl, rotulo_mes=cartao_analise.rotulo_mes,
        mes_anterior=meses_lista[i + 1] if i + 1 < len(meses_lista) else None,
        mes_seguinte=meses_lista[i - 1] if i > 0 else None,
        faturas_mes=db.faturas_do_mes(org_id, mes) if lente == "fatura" else [],
        titulares=[{**dict(t), "total": float(t["total"])} for t in db.titulares_do_mes(org_id, mes, lente)],
        categorias=_com_percentual(categorias_brutas, compras),
        fornecedores=_com_percentual(db.gastos_por_fornecedor_cartao(org_id, mes, 8, lente), compras),
        compras=compras, creditos=db.creditos_cartao_mes(org_id, mes, lente),
        proximos=proximos, total_comprometido=sum(m["total"] for m in proximos),
        destinos=[{**dict(d), "total": float(d["total"])} for d in db.destinos_do_mes(org_id, mes, lente)] if db.modulo_empresa_ativo(org_id) else [],
        total_importado=sum(r["total"] for r in resumo), maximo=maximo,
        barras={r["mes_referencia"]: round(r["total"] / maximo * 100) for r in resumo},
    )


# ---------- Faturas a pagar (compras lançadas à mão + importadas) ----------

def _brl(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _divisao_se_houver(org_id, cartao_id, mes):
    """Família + empresa a reembolsar = total, só quando alguma linha da fatura está marcada para uma empresa."""
    d = lote_db.divisao_fatura(org_id, mes, cartao_id)
    return d if d["n_empresa"] else None


def _cartoes_com_faturas(org_id):
    """Cada cartão ativo com: faturas que ainda importam, limite, utilizado, disponível e a fatura do mês."""
    lista = cartao_fatura_db.faturas(org_id)
    detalhe = cartao_fatura_db.limite_detalhe(org_id)
    mes0 = date.today().strftime("%Y-%m")
    cartoes = []
    for c in db.listar_cartoes(org_id):
        fs = [f for f in lista if f["cartao_id"] == c["id"]]
        det = detalhe.get(c["id"]) or {"abertas": [], "total_abertas": 0.0, "futuras": [], "total_futuras": 0.0, "utilizado": 0.0}
        usado = det["utilizado"]
        limite = float(c["limite_total"]) if c.get("limite_total") else None
        do_mes = next((f for f in fs if f["mes"] == mes0), None)
        em_aberto = next((f for f in fs if f["situacao"] in ("aberta", "parcial")), None)
        # no painel: a fatura do mês atual (se houver, mesmo paga) e, separada, a próxima em aberto de outra competência
        exibir = ([do_mes] if do_mes else []) + [f for f in fs if f["situacao"] in ("aberta", "parcial") and f["mes"] != mes0][:1]
        exibir = [{**dict(f), "divisao": _divisao_se_houver(org_id, c["id"], f["mes"])} for f in exibir]
        cartoes.append({**dict(c), "faturas": fs, "utilizado": usado, "limite": limite, "disponivel": round(limite - usado, 2) if limite is not None else None,
                        "sem_fechamento": not c.get("dia_fechamento") or not c.get("dia_vencimento"), "fatura_mes": do_mes, "proxima_a_pagar": em_aberto, "faturas_painel": exibir, "limite_det": det})
    return cartoes


@cartao_bp.route("/pagar")
@login_required
@requer_organizacao
def pagar_faturas():
    """Todas as faturas que ainda importam, por cartão: quanto é, quando vence, quanto já foi pago e quanto falta. É daqui que se paga."""
    cartoes = _cartoes_com_faturas(g.usuario_atual["organizacao_id"])
    return render_template("cartao_pagar.html", cartoes=cartoes, rotulo_mes=cartao_analise.rotulo_mes, brl=_brl)


@cartao_bp.route("/pagar/<int:cartao_id>/<mes>", methods=["GET", "POST"])
@login_required
@requer_organizacao
def pagar_fatura(cartao_id, mes):
    org_id = g.usuario_atual["organizacao_id"]
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", mes):
        flash("Fatura não encontrada.", "erro")
        return redirect(url_for("cartao.pagar_faturas"))
    f = cartao_fatura_db.fatura(org_id, cartao_id, mes)
    if not f:
        flash("Fatura não encontrada.", "erro")
        return redirect(url_for("cartao.pagar_faturas"))
    if request.method == "POST":
        try:
            valor = float((request.form.get("valor") or "").replace(".", "").replace(",", "."))
            data = date.fromisoformat(request.form.get("data") or "")
        except ValueError:
            flash("Informe o valor e a data do pagamento.", "erro")
            return redirect(url_for("cartao.pagar_fatura", cartao_id=cartao_id, mes=mes))
        ok, msg = cartao_fatura_db.pagar(org_id, cartao_id, mes, request.form.get("conta_bancaria_id"), valor, data, request.form.get("descricao"), g.usuario_atual["id"])
        if not ok:
            flash(msg, "erro")
            return redirect(url_for("cartao.pagar_fatura", cartao_id=cartao_id, mes=mes))
        novo = cartao_fatura_db.fatura(org_id, cartao_id, mes)
        flash(f"Pagamento de {_brl(valor)} registrado na fatura de {cartao_analise.rotulo_mes(mes)}. "
              + ("Fatura quitada. Isso não conta como nova despesa." if novo["situacao"] == "paga" else f"Ainda falta pagar {_brl(novo['falta'])}. Isso não conta como nova despesa."), "ok")
        alertas.registrar_acao(org_id, g.usuario_atual, "fatura de cartão paga", f"{f['cartao_nome']} — {cartao_analise.rotulo_mes(mes)} — {_brl(valor)}", url_for("cartao.pagar_faturas"))
        return redirect(url_for("cartao.pagar_faturas"))
    return render_template("cartao_pagar_form.html", f=f, mes_rotulo=cartao_analise.rotulo_mes(mes), contas=db.listar_contas_bancarias(org_id), hoje=date.today().isoformat(),
                           conta_sugerida=db.conta_sugerida(g.usuario_atual["id"], org_id), parcelas=cartao_fatura_db.parcelas_da_fatura(org_id, cartao_id, mes),
                           pagamentos=cartao_fatura_db.pagamentos_da_fatura(org_id, cartao_id, mes), brl=_brl)


@cartao_bp.route("/pagamentos/<int:pagamento_id>/excluir", methods=["POST"])
@login_required
@requer_organizacao
def excluir_pagamento_fatura(pagamento_id):
    org_id = g.usuario_atual["organizacao_id"]
    if cartao_fatura_db.excluir_pagamento(org_id, pagamento_id):
        flash("Pagamento excluído: o valor voltou para a conta e a fatura voltou a ficar em aberto.", "ok")
    else:
        flash("Pagamento não encontrado.", "erro")
    return redirect(url_for("cartao.pagar_faturas"))
