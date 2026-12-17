# -*- coding: utf-8 -*-
from datetime import date
from dateutil.relativedelta import relativedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, g

import db
import planejamento_anual
from mensal import _carregar as carregar_planejamento
from auth import login_required, requer_organizacao
import quadro_mes
import regras_negocio

plan_bp = Blueprint("plan", __name__, url_prefix="/planejamento")


def _meses_vizinhos(mes_referencia):
    ref = date.fromisoformat(mes_referencia + "-01")
    return (ref - relativedelta(months=1)).strftime("%Y-%m"), (ref + relativedelta(months=1)).strftime("%Y-%m")


@plan_bp.route("/")
@login_required
@requer_organizacao
def index():
    org_id = g.usuario_atual["organizacao_id"]
    mes_referencia = request.args.get("mes") or date.today().strftime("%Y-%m")
    mes_anterior, mes_seguinte = _meses_vizinhos(mes_referencia)

    categorias = db.listar_planejamento_mes(org_id, mes_referencia, tipo="despesa")
    categorias_receita = db.listar_planejamento_mes(org_id, mes_referencia, tipo="receita")
    historico = db.historico_por_categoria(org_id, mes_referencia)
    sugerindo = request.args.get("sugerir") == "historico" and bool(historico["meses"])
    for c in categorias:
        c["media_historica"] = historico["medias"].get(c["categoria_id"], 0)
        c["valor_limite"] = float(c["valor_limite"])
        if sugerindo and c["media_historica"] > 0:  # só preenche a tela: nada é gravado até tocar em Salvar
            c["valor_limite"] = quadro_mes.arredondar_limite(c["media_historica"])
    total_planejado = sum(float(c["valor_limite"]) for c in categorias)
    total_planejado_receita = sum(float(c["valor_limite"]) for c in categorias_receita)
    prefs = db.buscar_preferencias(org_id)

    return render_template(
        "planejamento.html", categorias=categorias, categorias_receita=categorias_receita,
        mes_referencia=mes_referencia, mes_anterior=mes_anterior, mes_seguinte=mes_seguinte,
        total_planejado=total_planejado, total_planejado_receita=total_planejado_receita,
        renda_mensal=prefs["renda_mensal"] if prefs else None,
        historico_meses=historico["meses"], sem_categoria_media=historico["sem_categoria"], sugerindo=sugerindo,
    )


@plan_bp.route("/visualizar")
@login_required
@requer_organizacao
def visualizar():
    org_id = g.usuario_atual["organizacao_id"]
    mes_referencia = request.args.get("mes") or date.today().strftime("%Y-%m")
    mes_anterior, mes_seguinte = _meses_vizinhos(mes_referencia)
    categorias = [c for c in db.listar_planejamento_mes(org_id, mes_referencia) if float(c["valor_limite"]) > 0]
    total_planejado = sum(float(c["valor_limite"]) for c in categorias)
    return render_template(
        "planejamento_visualizar.html", categorias=categorias, mes_referencia=mes_referencia,
        mes_anterior=mes_anterior, mes_seguinte=mes_seguinte, total_planejado=total_planejado,
    )


@plan_bp.route("/salvar", methods=["POST"])
@login_required
@requer_organizacao
def salvar():
    org_id = g.usuario_atual["organizacao_id"]
    mes_referencia = request.form.get("mes_referencia")
    for chave, valor in request.form.items():
        if chave.startswith("limite_"):
            categoria_id = int(chave.replace("limite_", ""))
            try:
                valor_limite = float((valor or "0").replace(".", "").replace(",", "."))
            except ValueError:
                continue
            db.salvar_planejamento_categoria(org_id, mes_referencia, categoria_id, valor_limite)
    flash("Planejamento salvo.", "ok")
    return redirect(url_for("plan.index", mes=mes_referencia))


@plan_bp.route("/copiar-mes-anterior", methods=["POST"])
@login_required
@requer_organizacao
def copiar_mes_anterior():
    org_id = g.usuario_atual["organizacao_id"]
    mes_referencia = request.form.get("mes_referencia")
    mes_anterior, _ = _meses_vizinhos(mes_referencia)
    n = db.copiar_planejamento(org_id, mes_anterior, mes_referencia)
    if n:
        flash(f"{n} categoria(s) copiada(s) de {mes_anterior}.", "ok")
    else:
        flash(f"Não havia planejamento em {mes_anterior} para copiar.", "erro")
    return redirect(url_for("plan.index", mes=mes_referencia))


@plan_bp.route("/renda", methods=["POST"])
@login_required
@requer_organizacao
def salvar_renda():
    org_id = g.usuario_atual["organizacao_id"]
    mes_referencia = request.form.get("mes_referencia")
    try:
        renda = float((request.form.get("renda_mensal") or "0").replace(".", "").replace(",", "."))
    except ValueError:
        flash("Renda inválida.", "erro")
        return redirect(url_for("plan.index", mes=mes_referencia))
    db.salvar_renda_mensal(org_id, renda)
    flash("Renda mensal salva.", "ok")
    return redirect(url_for("plan.index", mes=mes_referencia))


@plan_bp.route("/sugestao-automatica", methods=["POST"])
@login_required
@requer_organizacao
def sugestao_automatica():
    org_id = g.usuario_atual["organizacao_id"]
    mes_referencia = request.form.get("mes_referencia")
    prefs = db.buscar_preferencias(org_id)
    if not prefs or not prefs["renda_mensal"]:
        flash("Informe a renda mensal antes de usar a sugestão automática.", "erro")
        return redirect(url_for("plan.index", mes=mes_referencia))

    sugestoes = regras_negocio.sugerir_limites_por_renda(float(prefs["renda_mensal"]))
    categorias = db.listar_categorias(org_id)
    aplicadas = 0
    for cat in categorias:
        if cat["nome"] in sugestoes:
            db.salvar_planejamento_categoria(org_id, mes_referencia, cat["id"], sugestoes[cat["nome"]])
            aplicadas += 1
    flash(f"Sugestão automática aplicada em {aplicadas} categoria(s), com base na renda informada.", "ok")
    return redirect(url_for("plan.index", mes=mes_referencia))


# ---------- Planejamento anual ----------

def _ano_da_url():
    try:
        ano = int(request.args.get("ano") or request.form.get("ano") or date.today().year)
    except ValueError:
        ano = date.today().year
    return ano if 2000 <= ano <= 2100 else date.today().year


@plan_bp.route("/anual")
@login_required
@requer_organizacao
def anual():
    org_id = g.usuario_atual["organizacao_id"]
    ano = _ano_da_url()
    meses = planejamento_anual.meses_do_ano(ano)
    visao = carregar_planejamento(org_id, 12, inicio=meses[0])["meses"]
    variavel = db.variavel_planejado_por_mes(org_id, meses[0], meses[-1])
    realizado = {}
    for mes in meses:
        t = db.totais_mes(org_id, mes)
        realizado[mes] = {"receitas": t["receitas"], "despesas": t["despesas"], "tem": bool(t["receitas"] or t["despesas"] or t["mov_entradas"] or t["mov_saidas"])}
    dados = planejamento_anual.montar(ano, visao, variavel, realizado)
    return render_template("planejamento_anual.html", d=dados, ano=ano, ano_anterior=ano - 1, ano_seguinte=ano + 1, hoje_mes=date.today().strftime("%Y-%m"),
                           meses=meses, tem_renda_padrao=bool((db.buscar_preferencias(org_id) or {}).get("renda_mensal")))


def _lote(receita):
    org_id = g.usuario_atual["organizacao_id"]
    ano = _ano_da_url()
    meses = planejamento_anual.meses_do_ano(ano)
    origem = request.form.get("mes_origem")
    if origem not in meses:
        flash("Escolha o mês de origem, dentro do ano.", "erro")
        return redirect(url_for("plan.anual", ano=ano))
    feitos, pulados = db.copiar_planejamento_para_meses(org_id, origem, meses, receita, so_vazios=request.form.get("so_vazios") == "on")
    quem = "a renda planejada" if receita else "os limites de gastos"
    if not feitos and not pulados:
        flash(("Este mês não tem renda planejada por categoria (ele usa a renda mensal padrão, que já vale para todos os meses). "
               "Cadastre a renda na tela Planejamento do mês e tente de novo." if receita else "Este mês não tem limites de gastos definidos para copiar."), "erro")
    else:
        flash(f"Copiei {quem} de {origem} para {feitos} mês(es)." + (f" {pulados} mês(es) que já tinham valor foram mantidos." if pulados else "")
              + (" Os limites de gastos não foram alterados." if receita else " A renda não foi alterada."), "ok")
    return redirect(url_for("plan.anual", ano=ano))


@plan_bp.route("/anual/aplicar-renda", methods=["POST"])
@login_required
@requer_organizacao
def anual_aplicar_renda():
    return _lote(True)


@plan_bp.route("/anual/copiar-limites", methods=["POST"])
@login_required
@requer_organizacao
def anual_copiar_limites():
    return _lote(False)
