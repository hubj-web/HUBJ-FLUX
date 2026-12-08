# -*- coding: utf-8 -*-
"""Mentor de finanças: guia passo a passo desde o primeiro acesso + conversa com o Claude. Cada pessoa liga ou desliga o seu."""
import json
from datetime import date

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

import db
import ia
import mentor_db as mdb
import mentor_logica as ml
from auth import login_required, requer_organizacao
from config import Config

mentor_bp = Blueprint("mentor", __name__, url_prefix="/mentor")


def _mes():
    return date.today().strftime("%Y-%m")


def _trilha(org_id, papel):
    """A trilha só existe para quem administra e se o módulo está ligado; para os demais o Mentor só conversa."""
    if papel not in ("super_admin", "admin_cliente"):
        return None
    try:
        import modulos
        import trilha as trilha_mod
        if not modulos.modulo_ativo(org_id, "trilha"):
            return None
        return trilha_mod.estado(org_id)[0]
    except Exception:
        try:
            db.get_conn().rollback()
        except Exception:
            pass
        return None


def contexto_ia(org_id, papel):
    """TUDO que sai do app para a IA, numa conversa do Mentor. Sem CPF, e-mail, nome de pessoa, observação, agência ou número de conta."""
    import mensal
    ctx = {"trilha": ml.trilha_para_ia(_trilha(org_id, papel))}
    try:
        ctx["planejamento"] = mensal._contexto_ia(org_id, mensal._carregar(org_id, 6))
    except Exception:
        try:
            db.get_conn().rollback()
        except Exception:
            pass
        ctx["planejamento"] = None
    ctx["contas_bancarias"] = [ml.conta_para_ia(c, db.saldo_atual_conta(c["id"], org_id)) for c in db.listar_contas_bancarias(org_id)]
    ctx["lancamentos_ultimos_75_dias"] = [ml.lancamento_para_ia(l) for l in mdb.ultimos_lancamentos(org_id)]
    ctx["compras_do_cartao_ultimos_75_dias"] = [ml.compra_cartao_para_ia(c) for c in mdb.compras_cartao_recentes(org_id)]
    return ctx


def _sistema(org_id, papel):
    return ml.montar_sistema(json.dumps(contexto_ia(org_id, papel), ensure_ascii=False), date.today().isoformat())


def _bloqueio(uid):
    """None se pode chamar a IA; senão, o motivo."""
    if not ia.configurada():
        return "O chat do Mentor ainda não foi ativado no servidor (falta a chave da IA). O passo a passo continua funcionando."
    if ml.limite_atingido(mdb.uso_mes(uid, _mes()), Config.MENTOR_LIMITE_MES):
        return f"Você usou as {Config.MENTOR_LIMITE_MES} mensagens do Mentor deste mês. Elas voltam no começo do próximo mês."
    return None


@mentor_bp.route("/")
@login_required
@requer_organizacao
def index():
    u = g.usuario_atual
    prefs = mdb.preferencias(u["id"])
    if prefs["ativo"] and not prefs["boas_vindas_ok"]:
        mdb.dispensar_boas_vindas(u["id"])
    usadas = mdb.uso_mes(u["id"], _mes())
    return render_template("mentor.html", ativo=prefs["ativo"], trilha=_trilha(u["organizacao_id"], u["papel"]) if prefs["ativo"] else None,
                           mensagens=mdb.listar_mensagens(u["id"], u["organizacao_id"]) if prefs["ativo"] else [],
                           chat_pronto=ia.configurada(), pedidos=ml.PEDIDOS_RAPIDOS, prefill=request.args.get("q", ""),
                           restantes=max(0, Config.MENTOR_LIMITE_MES - usadas) if Config.MENTOR_LIMITE_MES else None, limite=Config.MENTOR_LIMITE_MES)


@mentor_bp.route("/ligar", methods=["POST"])
@login_required
@requer_organizacao
def ligar():
    mdb.definir_ativo(g.usuario_atual["id"], True)
    flash("Mentor ligado. Ele está no botão 🧭 no canto da tela.", "ok")
    return redirect(url_for("mentor.index"))


@mentor_bp.route("/desligar", methods=["POST"])
@login_required
@requer_organizacao
def desligar():
    mdb.definir_ativo(g.usuario_atual["id"], False)
    flash("Mentor desligado. Nada seu é enviado à IA. Para ligar de novo: Mais > Mentor de finanças.", "ok")
    return redirect(request.referrer if _mesma_origem(request.referrer) and "/mentor" not in (request.referrer or "") else url_for("mais.index"))


@mentor_bp.route("/dispensar", methods=["POST"])
@login_required
@requer_organizacao
def dispensar():
    mdb.dispensar_boas_vindas(g.usuario_atual["id"])
    return redirect(url_for("inicio.index"))


def _mesma_origem(url):
    from urllib.parse import urlparse
    return bool(url) and urlparse(url).netloc == request.host


@mentor_bp.route("/perguntar", methods=["POST"])
@login_required
@requer_organizacao
def perguntar():
    u = g.usuario_atual
    uid, org_id = u["id"], u["organizacao_id"]
    if not mdb.preferencias(uid)["ativo"]:
        flash("O Mentor está desligado. Ligue para conversar com ele.", "erro")
        return redirect(url_for("mentor.index"))
    pergunta = (request.form.get("pergunta") or "").strip()
    if len(pergunta) < 3:
        flash("Escreva a sua pergunta.", "erro")
        return redirect(url_for("mentor.index"))
    if len(pergunta) > 600:
        flash("Pergunta muito longa (máximo de 600 caracteres).", "erro")
        return redirect(url_for("mentor.index", q=pergunta[:600]))
    motivo = _bloqueio(uid)
    if motivo:
        flash(motivo, "erro")
        return redirect(url_for("mentor.index", q=pergunta))
    historico = ia.montar_historico(mdb.listar_mensagens(uid, org_id, 10), pergunta)
    try:
        texto = ia.chamar(_sistema(org_id, u["papel"]), historico, max_tokens=1000)
    except ia.ErroIA as e:
        flash(str(e), "erro")
        return redirect(url_for("mentor.index", q=pergunta))  # a pergunta volta para a caixa
    mdb.registrar_uso(uid, _mes())
    mdb.salvar_mensagem(uid, org_id, "pergunta", pergunta)
    mdb.salvar_mensagem(uid, org_id, "resposta", texto)
    return redirect(url_for("mentor.index") + "#fim")


@mentor_bp.route("/limpar", methods=["POST"])
@login_required
@requer_organizacao
def limpar():
    mdb.limpar_conversa(g.usuario_atual["id"], g.usuario_atual["organizacao_id"])
    flash("Conversa apagada.", "ok")
    return redirect(url_for("mentor.index"))


@mentor_bp.route("/contexto")
@login_required
@requer_organizacao
def contexto():
    """Transparência: mostra exatamente o que o Mentor recebe."""
    u = g.usuario_atual
    return render_template("mentor_contexto.html", instrucoes=ml.INSTRUCOES,
                           dados=json.dumps(contexto_ia(u["organizacao_id"], u["papel"]), ensure_ascii=False, indent=2))
